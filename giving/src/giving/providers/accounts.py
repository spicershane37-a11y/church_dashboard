# SPDX-License-Identifier: AGPL-3.0-or-later
"""``ProviderAccountsApi``: adding, probing, activating and disabling a church's processor
accounts. The only writer of ``provider_accounts`` (except the catch-up columns, P07's).

Callers (P01's settings screen, I1's command line) have already had ``decide`` allow
``MANAGE_PROCESSOR`` and write their own audit entry for it. ``conn`` is always the church's
``tenant_tx``.

**Which church?** The contract's methods take the transaction but not the church's id. A
church's transaction can read exactly one ``tenants`` row, its own (decision D31), so the
id is read from there and anything else is refused (see "Contract problems" in
``docs/build-notes/providers.md``).

The rules, each also enforced by the database where it can be:

* only a restricted key of the account's mode is stored (``keys.check_api_key``), sealed
  with the church's key; the webhook secret likewise; neither is logged or returned;
* an account becomes ``active`` only when the probe proves it safe and able to take gifts
  **and** its mode matches the account's (the ``provider_accounts`` CHECKs);
* activating disables the church's previous active account in the same transaction (one
  active account per church, a unique index);
* an active church keeps an active account (a deferred trigger, checked at commit).
"""

from __future__ import annotations

import json
from datetime import datetime

from giving.contracts.provider import Capabilities, ProviderFactory
from giving.contracts.states import ProcessorName, ProviderAccountStatus, ProviderMode
from giving.contracts.vault import KeyVault, SealFunction, SealPurpose
from giving.core.errors import Conflict, InvalidInput, NotFound
from giving.core.ids import ProviderAccountId, TenantId, new_uuid
from giving.db.pool import Conn
from giving.providers.keys import check_api_key, check_webhook_secret

_ACTIVE = ProviderAccountStatus.ACTIVE.value
_PENDING = ProviderAccountStatus.PENDING.value
_DISABLED = ProviderAccountStatus.DISABLED.value


def church_of(conn: Conn) -> TenantId:
    """The church whose ``tenant_tx`` ``conn`` is: the one ``tenants`` row it can see."""
    rows = conn.execute("select id from tenants").fetchall()
    if len(rows) != 1:
        raise InvalidInput("processor accounts are managed inside one church's transaction")
    return TenantId(rows[0][0])


# FIX-PHASE(providers): implement ProviderAccountsApi.set_webhook_secret (webhook_secret optional
#   in add_account) and reprobe.
class ProviderAccounts:
    """``contracts.provider.ProviderAccountsApi``."""

    def __init__(self, *, vault: KeyVault, seal: SealFunction, factory: ProviderFactory) -> None:
        self._vault = vault
        self._seal = seal
        self._factory = factory

    def add_account(
        self,
        conn: Conn,
        *,
        processor: ProcessorName,
        mode: ProviderMode,
        api_key: str,
        webhook_secret: str,
        at: datetime,
    ) -> ProviderAccountId:
        check_api_key(api_key, mode)
        check_webhook_secret(webhook_secret)
        if processor is ProcessorName.FAKE and mode is not ProviderMode.TEST:
            raise InvalidInput("the fake processor exists in test mode only")
        tenant_id = church_of(conn)
        account_id = ProviderAccountId(new_uuid())
        key_sealed = self._seal(
            api_key.encode("ascii"),
            tenant_id=tenant_id,
            purpose=SealPurpose.PROVIDER_API_KEY,
            vault=self._vault,
            conn=conn,
        )
        secret_sealed = self._seal(
            webhook_secret.encode("ascii"),
            tenant_id=tenant_id,
            purpose=SealPurpose.PROVIDER_WEBHOOK_SIGNING_KEY,
            vault=self._vault,
            conn=conn,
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
                key_sealed.encode(),
                secret_sealed.encode(),
                _PENDING,
                at,
                at,
            ),
        )
        return account_id

    def probe_and_activate(
        self, conn: Conn, account_id: ProviderAccountId, *, at: datetime
    ) -> Capabilities:
        """Only a ``pending`` account is probed: an active one is replaced by adding and
        activating a new one, and a disabled one stays disabled (``Conflict``)."""
        tenant_id = church_of(conn)
        status, mode = self._status_and_mode(conn, account_id)
        if status != _PENDING:
            raise Conflict(f"only a pending account can be probed and activated, not {status}")
        bound = self._factory.provider_for_account(tenant_id, conn, account_id)
        capabilities = bound.provider.probe_capabilities()
        conn.execute(
            "update provider_accounts set capabilities = %s, capabilities_probed_at = %s,"
            " updated_at = %s where id = %s",
            (json.dumps(capabilities.to_json()), at, at, account_id),
        )
        if capabilities.is_usable() and capabilities.livemode == (mode is ProviderMode.LIVE):
            conn.execute(
                "update provider_accounts set status = %s, updated_at = %s"
                " where status = %s and id <> %s",
                (_DISABLED, at, _ACTIVE, account_id),
            )
            conn.execute(
                "update provider_accounts set status = %s, updated_at = %s where id = %s",
                (_ACTIVE, at, account_id),
            )
        return capabilities

    def disable_account(self, conn: Conn, account_id: ProviderAccountId, *, at: datetime) -> None:
        """Disabling twice is not an error. If the church is active and this was its active
        account, the database refuses at commit unless another was activated meanwhile."""
        church_of(conn)
        status, _mode = self._status_and_mode(conn, account_id)
        if status != _DISABLED:
            conn.execute(
                "update provider_accounts set status = %s, updated_at = %s where id = %s",
                (_DISABLED, at, account_id),
            )

    @staticmethod
    def _status_and_mode(conn: Conn, account_id: ProviderAccountId) -> tuple[str, ProviderMode]:
        row = conn.execute(
            "select status, mode from provider_accounts where id = %s for update", (account_id,)
        ).fetchone()
        if row is None:
            raise NotFound("no such processor account")
        return str(row[0]), ProviderMode(row[1])
