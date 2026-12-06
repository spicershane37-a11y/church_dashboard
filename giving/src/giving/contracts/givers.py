# SPDX-License-Identifier: AGPL-3.0-or-later
"""Givers and their saved payment methods: what P02 (``giving.givers``) provides (decisions
D13, D14, D25; review B1).

**Ownership.** P02 is the only writer of ``givers`` and ``payment_methods`` and the only
code that opens a giver's sealed identity. Identity is read **only** with a ``Decision``
from ``authz.decide`` that allows it and does not redact the giver's name or email; a
``SYSTEM`` principal gets such a decision only for ``Action.SEND_MESSAGE`` (P11 sending a
receipt or statement to the giver's own address).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Protocol

from giving.contracts.ledger import GiverStatus, PaymentMethodStatus
from giving.contracts.provider import CardBrand, Funding, MethodKind

if TYPE_CHECKING:
    from giving.contracts.authz import Decision
    from giving.contracts.provider import PaymentMethodState
    from giving.contracts.vault import KeyVault
    from giving.core.ids import GiftId, GiverId, PaymentMethodId, ScheduleId
    from giving.db.pool import Conn


@dataclass(frozen=True, slots=True)
class GiverRecord:
    """A giver without identity: safe to pass anywhere."""

    id: GiverId
    status: GiverStatus
    processor_customer_ref: str | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class GiverIdentity:
    """A giver's name and email, opened from ``givers.identity_sealed`` (JSON
    ``{"name": ..., "email": ...}``, purpose ``giver.identity``). Hidden from ``repr``."""

    name: str = field(repr=False)
    email: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class PaymentMethodRecord:
    """A saved method as shown to its giver (brand and last four) and used to charge."""

    id: PaymentMethodId
    giver_id: GiverId
    kind: MethodKind
    processor_ref: str
    card_brand: CardBrand | None
    last4: str | None
    funding: Funding
    mandate_ref: str | None
    status: PaymentMethodStatus


class GiversApi(Protocol):
    """P02. Every function takes the church's ``tenant_tx``. Errors: ``NotFound``,
    ``PermissionDenied`` (a decision that does not allow it), ``Conflict``."""

    def find_or_create_by_email(
        self, conn: Conn, *, email: str, name: str, vault: KeyVault, at: datetime
    ) -> GiverRecord:
        """The giver with this email (blind index over ``normalize_for_index(email)``), or a
        new one with ``name`` and ``email`` sealed. An existing giver's name is not changed
        here. P05 calls it when a giver starts a gift; P09 when a giver signs in."""
        ...

    def find_by_email(self, conn: Conn, *, email: str, vault: KeyVault) -> GiverRecord | None:
        """Sign-in (P09) uses this and answers the same whether or not it finds one."""
        ...

    def get_giver(self, conn: Conn, giver_id: GiverId) -> GiverRecord: ...

    def read_identity(
        self, conn: Conn, giver_id: GiverId, *, decision: Decision, vault: KeyVault
    ) -> GiverIdentity:
        """Open the giver's identity. Raises ``PermissionDenied`` unless
        ``contracts.authz.require_decision_for(decision, tenant_id=<this church>,
        actions={LOOK_UP_GIVER, SEND_MESSAGE}, kind=GIVER_RECORD, owner_giver_id=giver_id,
        unredacted={GIVER_NAME, GIVER_EMAIL})`` passes (decision 14): a decision made by
        ``authz`` for **this** giver, in this church, for an action that reveals identity. The
        caller writes the audit entry the decision asks for (``must_audit``), in its own
        committed transaction before the name is shown (decision 15)."""
        ...

    def set_customer_ref(self, conn: Conn, giver_id: GiverId, customer_ref: str) -> None:
        """Store the processor customer the provider created (review M9). Set once; the
        same value again is not an error; a different one is ``Conflict``."""
        ...

    def record_claim(
        self,
        conn: Conn,
        giver_id: GiverId,
        *,
        gift_id: GiftId | None,
        schedule_id: ScheduleId | None,
        confirmed: bool,
        at: datetime,
    ) -> None:
        """R3 F6: attach a gift (one-time) or a repeating gift (its schedule) set up on the
        give page to the address's giver, as ``unconfirmed`` unless that giver was signed in
        (``confirmed``). Exactly one of ``gift_id`` and ``schedule_id``. ``givers.claims``."""
        ...

    def forget_processor_customers(self, conn: Conn, *, at: datetime) -> int:
        """Forget every giver's processor customer: the church's processor account changed,
        and each customer belongs to the old one (hardening fix A item 1). Returns how many."""
        ...

    def erase(self, conn: Conn, giver_id: GiverId, *, vault: KeyVault, at: datetime) -> None:
        """On request: replace the sealed identity with a sealed empty object, set
        ``erased``. Gift rows stay for the church's books (they carry no identity). Locks the
        giver row first (``for update``) so a method saved at the same moment is either seen
        and cleared or refused (review vault-givers F2). Every method of the giver becomes
        ``removed``; the caller (I1) cancels the giver's schedules and queued emails."""
        ...

    # Saved payment methods.
    def save_payment_method(
        self,
        conn: Conn,
        giver_id: GiverId,
        state: PaymentMethodState,
        *,
        vault: KeyVault,
        at: datetime,
    ) -> PaymentMethodRecord:
        """Record a method the processor saved (the bank's name sealed). Idempotent on
        ``state.payment_method_ref``. ``pending_verification`` when ``state.verified`` is
        false. Holds the giver row ``for share`` while checking its status (review F2).
        ``Conflict`` when the giver is not active, or when the method's customer differs from
        the giver's, **including** when the giver has no customer yet but the state names one
        (review F3). Callers that have just taken money record it first and call this after
        (R4): a refusal here never undoes the gift."""
        ...

    def payment_method_by_ref(self, conn: Conn, processor_ref: str) -> PaymentMethodRecord | None:
        """A saved method by the processor's reference (contract-gaps 13), for payment-method
        events."""
        ...

    def get_payment_method(self, conn: Conn, method_id: PaymentMethodId) -> PaymentMethodRecord: ...
    def list_payment_methods(self, conn: Conn, giver_id: GiverId) -> list[PaymentMethodRecord]: ...

    def set_payment_method_status(
        self, conn: Conn, method_id: PaymentMethodId, status: PaymentMethodStatus, *, at: datetime
    ) -> PaymentMethodRecord:
        """``removed`` is final. P06 calls this with ``blocked`` (after a failure in
        ``BLOCKS_PAYMENT_METHOD``) and then blocks the schedules that use it."""
        ...
