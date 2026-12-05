# SPDX-License-Identifier: AGPL-3.0-or-later
"""Small helpers shared by the P02 (vault and givers) tests. Fake data only."""

from __future__ import annotations

import secrets
from dataclasses import dataclass

from giving.contracts.authz import Action, Field
from giving.contracts.provider import CardBrand, Funding, MethodKind, PaymentMethodState
from giving.contracts.vault import KeyVault, WrappedKey
from giving.core.ids import TenantId
from giving.vault.local import LocalKeyVault
from tests.fixtures.factories import fake_ref
from tests.fixtures.strict import allowed_decision

# FIX-PHASE(vault-givers): bind these to the church and giver each test opens, once
# read_identity checks the binding (decision 14).
ALLOW = allowed_decision()
ALLOW_AUDITED = allowed_decision(Action.LOOK_UP_GIVER, must_audit=True)
REDACT_NAME = allowed_decision(redact=frozenset({Field.GIVER_NAME}))
REDACT_EMAIL = allowed_decision(redact=frozenset({Field.GIVER_EMAIL}))
REDACT_AMOUNT = allowed_decision(redact=frozenset({Field.INDIVIDUAL_AMOUNT}))


def new_vault() -> LocalKeyVault:
    return LocalKeyVault({1: secrets.token_bytes(32)})


def card_state(*, customer_ref: str | None = None, ref: str | None = None) -> PaymentMethodState:
    return PaymentMethodState(
        payment_method_ref=ref or fake_ref("pm"),
        customer_ref=customer_ref,
        kind=MethodKind.CARD,
        card_brand=CardBrand.VISA,
        bank_name=None,
        last4="4242",
        funding=Funding.CREDIT,
        mandate_ref=None,
        usable=True,
    )


def bank_state(
    *, verified: bool = True, mandate: bool = True, ref: str | None = None, bank: str | None = None
) -> PaymentMethodState:
    return PaymentMethodState(
        payment_method_ref=ref or fake_ref("pm"),
        customer_ref=None,
        kind=MethodKind.BANK,
        card_brand=None,
        bank_name=bank if bank is not None else "FAKE Test Bank 001",
        last4="6789",
        funding=Funding.UNKNOWN,
        mandate_ref=fake_ref("mandate") if mandate else None,
        usable=True,
        verified=verified,
    )


@dataclass
class FailingVault:
    """Wraps a real vault and raises after ``unwraps_left`` more unwraps: a crash at a
    chosen point in the middle of a rotation, from outside the code under test."""

    inner: KeyVault
    unwraps_left: int

    def wrap(self, data_key: bytes, tenant_id: TenantId) -> WrappedKey:
        return self.inner.wrap(data_key, tenant_id)

    def unwrap(self, wrapped: WrappedKey, tenant_id: TenantId) -> bytes:
        if self.unwraps_left <= 0:
            raise RuntimeError("simulated crash")
        self.unwraps_left -= 1
        return self.inner.unwrap(wrapped, tenant_id)

    def service_mac(self, message: bytes) -> bytes:
        return self.inner.service_mac(message)
