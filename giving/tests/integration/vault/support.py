# SPDX-License-Identifier: AGPL-3.0-or-later
"""Small helpers shared by the P02 (vault and givers) tests. Fake data only."""

from __future__ import annotations

import secrets
from dataclasses import dataclass

from giving.authz import decide
from giving.contracts.authz import (
    Action,
    ChurchPolicy,
    Decision,
    Principal,
    PrincipalKind,
    Resource,
    ResourceKind,
    Role,
)
from giving.contracts.provider import CardBrand, Funding, MethodKind, PaymentMethodState
from giving.contracts.reasons import AccessReason
from giving.contracts.vault import KeyVault, WrappedKey
from giving.core.ids import GiverId, TenantId, UserId, new_uuid
from giving.vault.local import LocalKeyVault
from tests.fixtures.factories import fake_ref


def giver_record(tenant: TenantId, giver: GiverId) -> Resource:
    """The resource every caller of ``read_identity`` asks about (authz guard, notify)."""
    return Resource(ResourceKind.GIVER_RECORD, tenant, owner_giver_id=giver, ref=str(giver))


def send_to(tenant: TenantId, giver: GiverId) -> Decision:
    """What P11 gets from the real ``authz.decide`` to send a giver their own email."""
    system = Principal(kind=PrincipalKind.SYSTEM, tenant_id=tenant, label="tests")
    return decide(system, Action.SEND_MESSAGE, giver_record(tenant, giver), ChurchPolicy())


def steward_looks_up(tenant: TenantId, giver: GiverId) -> Decision:
    """What the steward gets from the real ``authz.decide`` to look a giver up (audited)."""
    steward = Principal(
        kind=PrincipalKind.USER,
        tenant_id=tenant,
        user_id=UserId(new_uuid()),
        roles=frozenset({Role.STEWARD}),
        stepped_up=True,
        reason_code=AccessReason.GIVER_ASKED,
    )
    return decide(steward, Action.LOOK_UP_GIVER, giver_record(tenant, giver), ChurchPolicy())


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


@dataclass
class CountingVault:
    """Wraps a real vault and counts unwraps: a call that handles many values unwraps each
    data key version it needs once (review F7)."""

    inner: KeyVault
    unwraps: int = 0

    def wrap(self, data_key: bytes, tenant_id: TenantId) -> WrappedKey:
        return self.inner.wrap(data_key, tenant_id)

    def unwrap(self, wrapped: WrappedKey, tenant_id: TenantId) -> bytes:
        self.unwraps += 1
        return self.inner.unwrap(wrapped, tenant_id)

    def service_mac(self, message: bytes) -> bytes:
        return self.inner.service_mac(message)
