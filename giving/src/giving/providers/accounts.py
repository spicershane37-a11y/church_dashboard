# SPDX-License-Identifier: AGPL-3.0-or-later
"""``ProviderAccountsApi``: adding, probing, activating and disabling a church's processor
accounts. The only writer of ``provider_accounts`` (except the catch-up columns, P07's).

Callers (P01's settings screen, I1's command line) have already had ``decide`` allow
``MANAGE_PROCESSOR`` and write their own audit entry for it. ``conn`` is always the church's
``tenant_tx``.

**Which church?** The contract's methods take the transaction but not the church's id. A
church's transaction can read exactly one ``tenants`` row, its own (decision D31), so the
id is read from there and anything else is refused; every statement also names the church
(``tenant_id = %s``), so none relies on row security alone (review P04-17).

The rules, each also enforced by the database where it can be:

* only a restricted key of the account's mode is stored (``keys.check_api_key``), sealed
  with the church's key; the webhook secret likewise, at once or later, once, while the
  account is pending (``set_webhook_secret``: Stripe issues it only after the endpoint,
  whose address holds the account's id, is registered; contract-gaps 14); neither is logged
  or returned;
* an account becomes ``active`` only when the probe proves it safe on every money route and
  able to take gifts **and** its mode matches the account's (the ``provider_accounts``
  CHECKs); the probe's network calls are made with no transaction open (R5): ``probe`` opens
  the key in a short transaction of its own and commits, and ``activate_probed`` locks and
  re-checks the row in the caller's transaction afterwards (review P04-16);
* activating disables the church's previous active account in the same transaction (one
  active account per church, a unique index);
* an active church keeps an active account (a deferred trigger, checked at commit);
* ``reprobe`` checks an active account again; if its key can now do more, the account and
  the church go back to ``pending`` and the officers are alerted (review P04-6).
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Final

from giving.audit.macs import sealing_database_entries
from giving.contracts.authz import Principal
from giving.contracts.email import AlertCode, EnqueueEmail, Recipient, RecipientKind, TemplateKind
from giving.contracts.provider import (
    AccountStatus,
    BoundProvider,
    Capabilities,
    PaymentProvider,
    ProbedAccount,
    ProviderFactory,
)
from giving.contracts.states import (
    ProcessorName,
    ProviderAccountStatus,
    ProviderMode,
    TenantStatus,
)
from giving.contracts.tenancy import TenancyApi
from giving.contracts.vault import KeyVault, SealFunction, SealPurpose, place
from giving.core.clock import local_date
from giving.core.errors import ConfigError, Conflict, InvalidInput, NotFound
from giving.core.ids import ProviderAccountId, TenantId, new_uuid
from giving.db.pool import Conn, Pool
from giving.db.tx import tenant_tx
from giving.integrity import manifest, recipients
from giving.integrity.changes import seal_applied, seal_proposal
from giving.integrity.rows import recipients_json
from giving.providers.activation import record_activation
from giving.providers.fake import FakeProvider
from giving.providers.keys import check_api_key, check_webhook_secret
from giving.providers.stripe_provider import StripeProvider, probed_account_ref

_ACTIVE = ProviderAccountStatus.ACTIVE.value
_PENDING = ProviderAccountStatus.PENDING.value
_DISABLED = ProviderAccountStatus.DISABLED.value
_SELECT = "select status, mode from provider_accounts where tenant_id = %s and id = %s"
_SELECT_LOCKED = _SELECT + " for update"
_PROOF: Final = object()
"""Set only on a ``ProbedAccount`` this module made (``activate_probed`` checks it)."""


def church_of(conn: Conn) -> TenantId:
    """The church whose ``tenant_tx`` ``conn`` is: the one ``tenants`` row it can see."""
    rows = conn.execute("select id from tenants").fetchall()
    if len(rows) != 1:
        raise InvalidInput("processor accounts are managed inside one church's transaction")
    return TenantId(rows[0][0])


def account_ref_of(provider: PaymentProvider) -> str | None:
    """The processor's own id for the account the provider reached, as its last probe found
    it (contract-gaps 72); ``None`` if it cannot say."""
    if isinstance(provider, StripeProvider):
        return probed_account_ref(provider)
    if isinstance(provider, FakeProvider):
        return provider.account_ref
    return None


class ProviderAccounts:
    """``contracts.provider.ProviderAccountsApi``. ``tenancy`` and ``enqueue_email`` are
    needed by ``reprobe`` only (to set the church pending and alert its officers)."""

    def __init__(
        self,
        *,
        vault: KeyVault,
        seal: SealFunction,
        factory: ProviderFactory,
        tenancy: TenancyApi | None = None,
        enqueue_email: EnqueueEmail | None = None,
    ) -> None:
        self._vault = vault
        self._seal = seal
        self._factory = factory
        self._tenancy = tenancy
        self._enqueue_email = enqueue_email

    def add_account(
        self,
        conn: Conn,
        *,
        processor: ProcessorName,
        mode: ProviderMode,
        api_key: str,
        webhook_secret: str | None = None,
        at: datetime,
    ) -> ProviderAccountId:
        check_api_key(api_key, mode)
        if webhook_secret is not None:
            check_webhook_secret(webhook_secret)
        # The fake processor in a mode other than test cannot reach here any more: the only
        # other mode, live, is refused by check_api_key (ADR 0041), and the database's
        # provider_accounts_fake_is_test_only still refuses it.
        tenant_id = church_of(conn)
        account_id = ProviderAccountId(new_uuid())
        key_sealed = self._seal_text(
            conn, tenant_id, account_id, api_key, SealPurpose.PROVIDER_API_KEY
        )
        secret_sealed = (
            None
            if webhook_secret is None
            else self._seal_text(
                conn,
                tenant_id,
                account_id,
                webhook_secret,
                SealPurpose.PROVIDER_WEBHOOK_SIGNING_KEY,
            )
        )
        conn.execute(
            "insert into provider_accounts (id, tenant_id, processor, mode, key_sealed,"
            " webhook_secret_sealed, credential_version, capabilities, status, created_at,"
            " updated_at) values (%s, %s, %s, %s, %s, %s, 1, '{}', %s, %s, %s)",
            (
                account_id,
                tenant_id,
                processor.value,
                mode.value,
                key_sealed,
                secret_sealed,
                _PENDING,
                at,
                at,
            ),
        )
        return account_id

    def set_webhook_secret(
        self, conn: Conn, account_id: ProviderAccountId, secret: str, *, at: datetime
    ) -> None:
        """Once, while the account is pending (``Conflict`` otherwise)."""
        check_webhook_secret(secret)
        tenant_id = church_of(conn)
        row = conn.execute(
            "select status, webhook_secret_sealed is not null from provider_accounts"
            " where tenant_id = %s and id = %s for update",
            (tenant_id, account_id),
        ).fetchone()
        if row is None:
            raise NotFound("no such processor account")
        if row[0] != _PENDING or row[1]:
            raise Conflict("a webhook secret is set once, while the account is pending")
        sealed = self._seal_text(
            conn, tenant_id, account_id, secret, SealPurpose.PROVIDER_WEBHOOK_SIGNING_KEY
        )
        conn.execute(
            "update provider_accounts set webhook_secret_sealed = %s, updated_at = %s"
            " where tenant_id = %s and id = %s",
            (sealed, at, tenant_id, account_id),
        )

    def probe(
        self, pool: Pool, tenant_id: TenantId, account_id: ProviderAccountId
    ) -> ProbedAccount:
        """Only a ``pending`` account with its webhook secret is probed: an active one is
        replaced by adding and activating a new one, a disabled one stays disabled, and one
        without a secret could not hear from the processor (``Conflict`` for each, before any
        key is opened). The key is opened (and its opening audited) in a transaction of its
        own, committed before the probe's network calls, which run with none open (R5)."""
        with tenant_tx(pool, tenant_id) as conn:
            self._require_status(conn, tenant_id, account_id, _PENDING, lock=False)
            has_secret = conn.execute(
                "select webhook_secret_sealed is not null from provider_accounts"
                " where tenant_id = %s and id = %s",
                (tenant_id, account_id),
            ).fetchone()
            if has_secret != (True,):
                raise Conflict("set the account's webhook signing secret before activating it")
            bound = self._factory.provider_for_account(tenant_id, conn, account_id)
        capabilities, account_ref = _probe(bound)
        return ProbedAccount(tenant_id, account_id, capabilities, account_ref, _PROOF)

    def activate_probed(
        self,
        conn: Conn,
        probed: ProbedAccount,
        *,
        at: datetime,
        by: Principal | None = None,
    ) -> Capabilities:
        """Store what ``probe`` found and, if the key is usable, make the account active
        **only where that may be done at once** (hardening fix A item 1): the church's first
        account ever, or a new key for the processor account the church already uses (the
        probe found the same account id). Any other usable account stays ``pending``: where
        the money goes then changes only through ``tenancy.changes`` (a second officer and a
        wait, every officer and the contact address told). The database refuses any other
        way to make an account active (migration 0009). ``by`` is the officer who asked
        (``None``: the program itself), named in the change's record. The row is locked and
        its status checked again: it may have changed while the probe ran with no
        transaction open."""
        if probed.proof is not _PROOF:
            raise InvalidInput("only a probe made by the providers package can activate")
        tenant_id = church_of(conn)
        if probed.tenant_id != tenant_id:
            raise InvalidInput("the probe was made for another church")
        account_id, capabilities = probed.account_id, probed.capabilities
        mode = self._require_status(conn, tenant_id, account_id, _PENDING, lock=True)
        self._store(conn, tenant_id, account_id, capabilities, probed.account_ref, at)
        if _usable(capabilities, mode):
            at_once = immediate_mode(conn, account_id)
            if at_once is not None:
                user = None if by is None else by.user_id
                kind = "system" if by is None else by.kind.value
                actor = "giving" if by is None else by.actor_id
                with sealing_database_entries(conn, tenant_id, vault=self._vault, at=at):
                    ((change_id,),) = conn.execute(
                        _PROPOSE, ("processor_account", at_once, user, kind, actor, account_id, at)
                    ).fetchall()
                    conn.execute(_APPLY, (change_id, at))
                # The change took effect at once: its steps' MACs (fix-integrity item 2). Who
                # was told is bound as the officers and contact address stand (they are
                # told now, after it).
                seal_proposal(
                    conn, tenant_id, change_id, session=None if by is None else by.session_id,
                    recipients=_told_now(conn, tenant_id, self._vault), vault=self._vault, at=at,
                )  # fmt: skip
                seal_applied(conn, tenant_id, change_id, vault=self._vault, at=at)
                record_activation(conn, tenant_id, account_id, change_id, vault=self._vault, at=at)
        return capabilities

    def reprobe(
        self, pool: Pool, tenant_id: TenantId, account_id: ProviderAccountId, *, at: datetime
    ) -> Capabilities:
        """Probe an ``active`` account again. If it is no longer usable it goes back to
        ``pending``, an active church goes ``pending`` with it (it has no active account
        left), and the officers are alerted (``AlertCode.PROVIDER_KEY_UNSAFE``). Three steps,
        as ``probe``: open the key and commit, probe with no transaction open, then record."""
        tenancy, enqueue_email = self._tenancy, self._enqueue_email
        if tenancy is None or enqueue_email is None:
            raise ConfigError("reprobe needs the tenancy and email packages")
        with tenant_tx(pool, tenant_id) as conn:
            self._require_status(conn, tenant_id, account_id, _ACTIVE, lock=False)
            bound = self._factory.provider_for_account(tenant_id, conn, account_id)
        capabilities, account_ref = _probe(bound)
        with tenant_tx(pool, tenant_id) as conn:
            mode = self._require_status(conn, tenant_id, account_id, _ACTIVE, lock=True)
            if _usable(capabilities, mode):
                self._store(conn, tenant_id, account_id, capabilities, account_ref, at)
                return capabilities
            self._set_status(conn, tenant_id, account_id, _PENDING, at)  # before: unsafe
            self._store(conn, tenant_id, account_id, capabilities, account_ref, at)
            _stop_and_alert(conn, tenancy, enqueue_email, self._vault, tenant_id, account_id, at)
        return capabilities

    def account_statuses(self, conn: Conn) -> list[AccountStatus]:
        rows = conn.execute(
            "select id, processor, mode, status, webhook_secret_sealed is not null"
            " from provider_accounts where tenant_id = app_tenant_id() order by created_at, id"
        ).fetchall()
        return [
            AccountStatus(ProviderAccountId(r[0]), str(r[1]), str(r[2]), str(r[3]), bool(r[4]))
            for r in rows
        ]

    def disable_account(self, conn: Conn, account_id: ProviderAccountId, *, at: datetime) -> None:
        """Disabling twice is not an error. If the church is active and this was its active
        account, the database refuses at commit unless another was activated meanwhile."""
        tenant_id = church_of(conn)
        status, _mode = self._status_and_mode(conn, tenant_id, account_id, lock=True)
        if status != _DISABLED:
            self._set_status(conn, tenant_id, account_id, _DISABLED, at)

    # --- internals -------------------------------------------------------------------------

    def _seal_text(
        self,
        conn: Conn,
        tenant_id: TenantId,
        account_id: ProviderAccountId,
        text: str,
        purpose: SealPurpose,
    ) -> bytes:
        """A credential sealed to its own account's row and column: a key copied to another
        account's row does not open there (fix-integrity item 1)."""
        sealed = self._seal(
            text.encode("ascii"), tenant_id=tenant_id, purpose=purpose, vault=self._vault,
            conn=conn, bind=place(purpose, account_id),
        )  # fmt: skip
        return sealed.encode()

    def _require_status(
        self,
        conn: Conn,
        tenant_id: TenantId,
        account_id: ProviderAccountId,
        wanted: str,
        *,
        lock: bool,
    ) -> ProviderMode:
        status, mode = self._status_and_mode(conn, tenant_id, account_id, lock=lock)
        if status != wanted:
            raise Conflict(f"only a {wanted} account can be probed here, not {status}")
        return mode

    @staticmethod
    def _store(
        conn: Conn,
        tenant_id: TenantId,
        account_id: ProviderAccountId,
        capabilities: Capabilities,
        account_ref: str | None,
        at: datetime,
    ) -> None:
        conn.execute(
            "update provider_accounts set capabilities = %s, capabilities_probed_at = %s,"
            " account_ref = coalesce(%s, account_ref), updated_at = %s"
            " where tenant_id = %s and id = %s",
            (json.dumps(capabilities.to_json()), at, account_ref, at, tenant_id, account_id),
        )

    def _set_status(
        self,
        conn: Conn,
        tenant_id: TenantId,
        account_id: ProviderAccountId,
        status: str,
        at: datetime,
    ) -> None:
        # Which account gifts go to is part of the church's manifest (CONFIRM-3 Y1).
        manifest.touch(conn, tenant_id, "account", vault=self._vault, at=at)
        conn.execute(
            "update provider_accounts set status = %s, updated_at = %s"
            " where tenant_id = %s and id = %s",
            (status, at, tenant_id, account_id),
        )

    @staticmethod
    def _status_and_mode(
        conn: Conn, tenant_id: TenantId, account_id: ProviderAccountId, *, lock: bool
    ) -> tuple[str, ProviderMode]:
        row = conn.execute(_SELECT_LOCKED if lock else _SELECT, (tenant_id, account_id)).fetchone()
        if row is None:
            raise NotFound("no such processor account")
        return str(row[0]), ProviderMode(row[1])


def _stop_and_alert(
    conn: Conn,
    tenancy: TenancyApi,
    enqueue_email: EnqueueEmail,
    vault: KeyVault,
    tenant_id: TenantId,
    account_id: ProviderAccountId,
    at: datetime,
) -> None:
    """A key found unsafe: an active church goes ``pending`` (it has no active account
    left) and its officers are told (``AlertCode.PROVIDER_KEY_UNSAFE``)."""
    if tenancy.get_tenant(conn).status is TenantStatus.ACTIVE:
        tenancy.set_status(conn, tenant_id, TenantStatus.PENDING, at=at)
    zone = tenancy.get_settings(conn).time_zone
    enqueue_email(
        conn,
        kind=TemplateKind.OFFICER_ALERT,
        recipient=Recipient(RecipientKind.OFFICERS),
        params={
            "alert": AlertCode.PROVIDER_KEY_UNSAFE.value,
            "subject_id": str(account_id),
            "day": local_date(at, zone).isoformat(),
        },
        vault=vault,
        at=at,
    )


def _told_now(conn: Conn, tenant_id: TenantId, vault: KeyVault) -> str:
    """Who is told of a change taking effect at once; with a record that fails its check,
    nobody is bound (the job never waits on a change of these modes; the record is alerted
    by the daily sweep)."""
    try:
        return recipients.snapshot(conn, tenant_id, vault=vault)
    except recipients.Hostile:
        return recipients_json((), None)


_PROPOSE: Final = "select church_change_propose(%s, %s, %s, %s, %s, %s, null, %s)"
_APPLY: Final = "select church_change_apply(%s, %s)"
_IMMEDIATE: Final = (
    "select case"
    " when not exists (select 1 from provider_accounts o where o.tenant_id = a.tenant_id"
    "   and o.activated_at is not null) then 'first'"
    " when a.account_ref is not null and a.account_ref = church_current_account_ref()"
    "   then 'same_account' end"
    " from provider_accounts a where a.tenant_id = app_tenant_id() and a.id = %s"
)


def immediate_mode(conn: Conn, account_id: ProviderAccountId) -> str | None:
    """How a pending account may become active at once, if it may (migration 0009):
    ``first`` when the church has never had an active account, ``same_account`` when the
    probe found the processor account the church already uses; otherwise ``None`` (the
    change rules apply). The database checks the same again."""
    row = conn.execute(_IMMEDIATE, (account_id,)).fetchone()
    return None if row is None or row[0] is None else str(row[0])


def _probe(bound: BoundProvider) -> tuple[Capabilities, str | None]:
    """Probe the bound key (network calls: never with a transaction open, R5)."""
    capabilities = bound.provider.probe_capabilities()
    return capabilities, account_ref_of(bound.provider)


def _usable(capabilities: Capabilities, mode: ProviderMode) -> bool:
    """Usable, and test mode as probed and as recorded: a probe that reports live mode is
    never usable in this version (fix B item 2, ADR 0041), whatever the account says."""
    return capabilities.is_usable() and not capabilities.livemode and mode is ProviderMode.TEST
