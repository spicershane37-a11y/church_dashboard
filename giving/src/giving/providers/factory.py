# SPDX-License-Identifier: AGPL-3.0-or-later
"""``ProviderFactory``: a church's processor account turned into a ``PaymentProvider``.

This is the only code that opens a church's sealed key and webhook secret
(ENGINEERING-STANDARDS S7). Each time it binds an account to act (``provider_for``,
``provider_for_account``), it writes ``provider.key_opened`` to that church's audit log in
the caller's transaction, so the opening and the work it was for commit or roll back
together; the data names the account, the processor, the mode, the sealed key's version
and the purpose it was sealed for (``contracts.audit.AUDIT_ACTIONS``, review P04-3).
``verifier_for_account`` opens only the webhook secret, to check a signature, and writes
nothing (decision 32): an unsigned post can neither open the key nor grow the audit log.

An account that is not ``pending`` is bound only if its activation carries the MAC a
confirmed change wrote (``providers.activation``; CONFIRM N3 b): otherwise
``AccountNotConfirmed`` and no key is opened.

Every key is checked again as it is opened (``keys.check_api_key``): a full-power ``sk_``
key, or a key of the wrong mode, that reached the database by any road is refused here too.

Fake accounts (processor ``fake``, test mode only, by the database) are served from a
``FakeProviderRegistry`` handed in by the test set-up: one ``FakeProvider`` per account,
kept for the registry's life, so a test can script the very instance the program uses. A
factory built without a registry refuses fake accounts.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from giving.contracts.audit import AuditFunction, SubjectRef
from giving.contracts.authz import Principal, PrincipalKind
from giving.contracts.provider import (
    BoundProvider,
    PaymentProvider,
    ProviderEvent,
    WebhookVerifier,
)
from giving.contracts.states import ProcessorName, ProviderAccountStatus, ProviderMode
from giving.contracts.vault import KeyVault, OpenFunction, Sealed, SealPurpose, place
from giving.core.clock import Clock
from giving.core.errors import ConfigError, InvalidInput, NotFound, SwitchedOff
from giving.core.ids import ProviderAccountId, TenantId
from giving.db.pool import Conn
from giving.integrity import manifest
from giving.providers import signature
from giving.providers.accounts import church_of
from giving.providers.activation import AccountNotConfirmed, activation_confirmed
from giving.providers.events import parse_event_body
from giving.providers.fake import FakeProvider
from giving.providers.keys import check_api_key
from giving.providers.stripe_api import LibraryStripeApi, StripeApi, quiet_stripe_logs
from giving.providers.stripe_provider import StripeProvider

KEY_OPENED: Final = "provider.key_opened"
ACTOR_LABEL: Final = "providers"

_SELECT = (
    "select id, processor, mode, status, key_sealed, webhook_secret_sealed, account_ref"
    " from provider_accounts where tenant_id = %s"
)

type StripeApiFor = Callable[[str], StripeApi]


@dataclass(frozen=True, slots=True)
class SignatureVerifier:
    """``contracts.provider.WebhookVerifier`` for one account: Stripe's signature scheme
    (both processors use it) with the account's webhook secret, and the event read from the
    verified body. It holds no API key and writes nothing."""

    secret: str | None = field(repr=False)
    livemode: bool
    clock: Clock

    def verify_webhook(self, raw_body: bytes, headers: Mapping[str, str]) -> ProviderEvent:
        signature.verify(raw_body, headers, self.secret, now=self.clock.now())
        return parse_event_body(raw_body, livemode=self.livemode)


class FakeProviderRegistry:
    """One ``FakeProvider`` per (church, account), made on first use. Tests keep the
    registry and fetch the instance with ``get`` to script it."""

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._providers: dict[tuple[TenantId, ProviderAccountId], FakeProvider] = {}

    def provider(
        self,
        tenant_id: TenantId,
        account_id: ProviderAccountId,
        *,
        webhook_secret: str | None,
        account_ref: str | None,
    ) -> FakeProvider:
        key = (tenant_id, account_id)
        existing = self._providers.get(key)
        if existing is None:
            self._providers[key] = FakeProvider(
                self._clock,
                account_ref=account_ref or f"acct_FAKE{account_id.hex[:12]}",
                webhook_secret=webhook_secret,
            )
        elif existing._webhook_secret is None:
            # The secret was stored after the account was first opened (contract-gaps 14).
            existing._webhook_secret = webhook_secret
        return self._providers[key]

    def get(self, tenant_id: TenantId, account_id: ProviderAccountId) -> FakeProvider:
        """The instance the program uses for this account (``KeyError`` if not made yet)."""
        return self._providers[(tenant_id, account_id)]


class DefaultProviderFactory:
    """``contracts.provider.ProviderFactory``. Built once at start-up; building it fixes the
    ``stripe`` library's logger at WARNING (decision 30)."""

    def __init__(
        self,
        *,
        vault: KeyVault,
        open_sealed: OpenFunction,
        audit: AuditFunction,
        clock: Clock,
        fakes: FakeProviderRegistry | None = None,
        stripe_api_for: StripeApiFor = LibraryStripeApi.for_key,
    ) -> None:
        self._vault = vault
        self._open = open_sealed
        self._audit = audit
        self._clock = clock
        self._fakes = fakes
        self._stripe_api_for = stripe_api_for
        quiet_stripe_logs()

    def provider_for(self, tenant_id: TenantId, conn: Conn) -> BoundProvider:
        row = conn.execute(
            _SELECT + " and status = %s", (tenant_id, ProviderAccountStatus.ACTIVE.value)
        ).fetchone()
        if row is None:
            raise SwitchedOff("the church has no active processor account")
        return self._bind(tenant_id, conn, row)

    def provider_for_account(
        self, tenant_id: TenantId, conn: Conn, account_id: ProviderAccountId
    ) -> BoundProvider:
        row = conn.execute(_SELECT + " and id = %s", (tenant_id, account_id)).fetchone()
        if row is None:
            raise NotFound("no such processor account")
        return self._bind(tenant_id, conn, row)

    def verifier_for_account(
        self, tenant_id: TenantId, conn: Conn, account_id: ProviderAccountId
    ) -> WebhookVerifier:
        row = conn.execute(
            "select mode, webhook_secret_sealed from provider_accounts"
            " where tenant_id = %s and id = %s",
            (tenant_id, account_id),
        ).fetchone()
        if row is None:
            raise NotFound("no such processor account")
        raw_mode, secret_sealed = row
        secret = self._open_secret(tenant_id, conn, account_id, secret_sealed)
        return SignatureVerifier(
            secret=secret, livemode=ProviderMode(raw_mode) is ProviderMode.LIVE, clock=self._clock
        )

    def accounts_to_visit(self, conn: Conn) -> list[ProviderAccountId]:
        rows = conn.execute(
            "select id from provider_accounts where tenant_id = %s and status <> %s"
            " order by created_at, id",
            (church_of(conn), ProviderAccountStatus.PENDING.value),
        ).fetchall()
        return [ProviderAccountId(r[0]) for r in rows]

    def _open_secret(
        self, tenant_id: TenantId, conn: Conn, account_id: ProviderAccountId, sealed: object
    ) -> str | None:
        if sealed is None:
            return None
        return self._open_text(
            tenant_id, conn, account_id, sealed, SealPurpose.PROVIDER_WEBHOOK_SIGNING_KEY
        )

    def _bind(self, tenant_id: TenantId, conn: Conn, row: tuple[Any, ...]) -> BoundProvider:
        raw_id, raw_processor, raw_mode, status, key_sealed, secret_sealed, account_ref = row
        account_id = ProviderAccountId(raw_id)
        # CONFIRM N3 b: an account made active (or once active) is used only if a confirmed
        # change made it so, as its activation MAC shows; the database alone cannot make one.
        if status != ProviderAccountStatus.PENDING.value and not activation_confirmed(
            conn, tenant_id, account_id, vault=self._vault
        ):
            raise AccountNotConfirmed("no confirmed change made this account active")
        # CONFIRM-3 Y1: and the account gifts go to is the one the church's manifest signed (an
        # account the church left, or one listed by the owner, made active again is not).
        if status != ProviderAccountStatus.PENDING.value:
            try:
                manifest.check(conn, tenant_id, ("account",), vault=self._vault)
            except manifest.Broken as exc:
                raise AccountNotConfirmed("the account in use is not the one signed") from exc
        processor = ProcessorName(raw_processor)
        mode = ProviderMode(raw_mode)
        key_version = self._key_version(key_sealed)
        api_key = self._open_text(
            tenant_id, conn, account_id, key_sealed, SealPurpose.PROVIDER_API_KEY
        )
        secret = self._open_secret(tenant_id, conn, account_id, secret_sealed)
        self._audit(
            conn,
            actor=Principal(kind=PrincipalKind.SYSTEM, tenant_id=tenant_id, label=ACTOR_LABEL),
            action=KEY_OPENED,
            subject=SubjectRef(kind="provider_account", id=str(account_id)),
            data={
                "provider_account_id": str(account_id),
                "processor": processor.value,
                "mode": mode.value,
                "key_version": key_version,
                "purpose": SealPurpose.PROVIDER_API_KEY.value,
            },
            occurred_at=self._clock.now(),
            vault=self._vault,
        )
        check_api_key(api_key, mode)
        provider: PaymentProvider
        if processor is ProcessorName.STRIPE:
            provider = StripeProvider(
                api_key=api_key,
                webhook_secret=secret,
                clock=self._clock,
                api=self._stripe_api_for(api_key),
            )
        else:
            if self._fakes is None:
                raise ConfigError("fake processor accounts are for tests only")
            provider = self._fakes.provider(
                tenant_id,
                account_id,
                webhook_secret=secret,
                account_ref=account_ref if isinstance(account_ref, str) else None,
            )
        return BoundProvider(
            account_id=account_id, processor=processor, mode=mode, provider=provider
        )

    @staticmethod
    def _key_version(sealed: object) -> int:
        """The church data-key version the API key is sealed under (for the audit entry)."""
        if not isinstance(sealed, bytes | memoryview):
            raise InvalidInput("a sealed value is missing")
        return Sealed.decode(bytes(sealed)).key_version

    def _open_text(
        self,
        tenant_id: TenantId,
        conn: Conn,
        account_id: ProviderAccountId,
        sealed: object,
        purpose: SealPurpose,
    ) -> str:
        if not isinstance(sealed, bytes | memoryview):
            raise InvalidInput("a sealed value is missing")
        plain = self._open(
            Sealed.decode(bytes(sealed)),
            tenant_id=tenant_id,
            purpose=purpose,
            vault=self._vault,
            conn=conn,
            bind=place(purpose, account_id),
        )
        try:
            return plain.decode("ascii")
        except UnicodeDecodeError:
            raise InvalidInput("a sealed processor credential is not text") from None
