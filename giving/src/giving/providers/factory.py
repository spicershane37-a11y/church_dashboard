# SPDX-License-Identifier: AGPL-3.0-or-later
"""``ProviderFactory``: a church's processor account turned into a ``PaymentProvider``.

This is the only code that opens a church's sealed key and webhook secret
(ENGINEERING-STANDARDS S7). Each time it does, it writes ``provider.key_opened`` to that
church's audit log in the caller's transaction, so the opening and the work it was for
commit or roll back together.

Every key is checked again as it is opened (``keys.check_api_key``): a full-power ``sk_``
key, or a key of the wrong mode, that reached the database by any road is refused here too.

Fake accounts (processor ``fake``, test mode only, by the database) are served from a
``FakeProviderRegistry`` handed in by the test set-up: one ``FakeProvider`` per account,
kept for the registry's life, so a test can script the very instance the program uses. A
factory built without a registry refuses fake accounts.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Final

from giving.contracts.audit import AuditFunction, SubjectRef
from giving.contracts.authz import Principal, PrincipalKind
from giving.contracts.provider import BoundProvider, PaymentProvider
from giving.contracts.states import ProcessorName, ProviderAccountStatus, ProviderMode
from giving.contracts.vault import KeyVault, OpenFunction, Sealed, SealPurpose
from giving.core.clock import Clock
from giving.core.errors import ConfigError, InvalidInput, NotFound, SwitchedOff
from giving.core.ids import ProviderAccountId, TenantId
from giving.db.pool import Conn
from giving.providers.fake import FakeProvider
from giving.providers.keys import check_api_key
from giving.providers.stripe_api import LibraryStripeApi, StripeApi
from giving.providers.stripe_provider import StripeProvider

KEY_OPENED: Final = "provider.key_opened"
ACTOR_LABEL: Final = "providers"

_SELECT = (
    "select id, processor, mode, status, key_sealed, webhook_secret_sealed, account_ref"
    " from provider_accounts where tenant_id = %s"
)

type StripeApiFor = Callable[[str], StripeApi]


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
        if key not in self._providers:
            self._providers[key] = FakeProvider(
                self._clock,
                account_ref=account_ref or f"acct_FAKE{account_id.hex[:12]}",
                webhook_secret=webhook_secret,
            )
        return self._providers[key]

    def get(self, tenant_id: TenantId, account_id: ProviderAccountId) -> FakeProvider:
        """The instance the program uses for this account (``KeyError`` if not made yet)."""
        return self._providers[(tenant_id, account_id)]


# FIX-PHASE(providers): implement ProviderFactory.verifier_for_account (no key opened, nothing
#   audited; decision 32) and accounts_to_visit; set the stripe logger to WARNING (decision 30).
class DefaultProviderFactory:
    """``contracts.provider.ProviderFactory``. Built once at start-up."""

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

    def _bind(self, tenant_id: TenantId, conn: Conn, row: tuple[Any, ...]) -> BoundProvider:
        raw_id, raw_processor, raw_mode, _status, key_sealed, secret_sealed, account_ref = row
        account_id = ProviderAccountId(raw_id)
        processor = ProcessorName(raw_processor)
        mode = ProviderMode(raw_mode)
        api_key = self._open_text(tenant_id, conn, key_sealed, SealPurpose.PROVIDER_API_KEY)
        secret = (
            None
            if secret_sealed is None
            else self._open_text(
                tenant_id, conn, secret_sealed, SealPurpose.PROVIDER_WEBHOOK_SIGNING_KEY
            )
        )
        self._audit(
            conn,
            actor=Principal(kind=PrincipalKind.SYSTEM, tenant_id=tenant_id, label=ACTOR_LABEL),
            action=KEY_OPENED,
            subject=SubjectRef(kind="provider_account", id=str(account_id)),
            data={"processor": processor.value, "mode": mode.value},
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

    def _open_text(
        self, tenant_id: TenantId, conn: Conn, sealed: object, purpose: SealPurpose
    ) -> str:
        if not isinstance(sealed, bytes | memoryview):
            raise InvalidInput("a sealed value is missing")
        plain = self._open(
            Sealed.decode(bytes(sealed)),
            tenant_id=tenant_id,
            purpose=purpose,
            vault=self._vault,
            conn=conn,
        )
        try:
            return plain.decode("ascii")
        except UnicodeDecodeError:
            raise InvalidInput("a sealed processor credential is not text") from None
