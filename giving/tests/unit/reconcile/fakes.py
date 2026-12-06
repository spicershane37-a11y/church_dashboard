# SPDX-License-Identifier: AGPL-3.0-or-later
"""An in-memory ``matching.LedgerView`` and a payout-line maker, shared by P08's tests."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime

from giving.contracts.ledger import AdjustmentKind, GiftStatus
from giving.contracts.provider import CardBrand, MethodKind, PayoutLine, PayoutLineCategory
from giving.contracts.states import UnmatchedStatus
from giving.core.ids import AdjustmentId, GiftId
from giving.core.money import Cents, SignedCents
from giving.reconcile.matching import (
    AdjustmentFacts,
    FailedPayoutFacts,
    GiftFacts,
    UnmatchedFacts,
)

C = PayoutLineCategory
WHEN = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


@dataclass
class Ledger:
    """An in-memory ``LedgerView``."""

    gifts: dict[str, GiftFacts] = field(default_factory=dict)
    adjustments: dict[tuple[AdjustmentKind, str], AdjustmentFacts] = field(default_factory=dict)
    unmatched: dict[str, UnmatchedFacts] = field(default_factory=dict)
    linked_gifts: dict[GiftId, str] = field(default_factory=dict)
    linked_adjustments: dict[AdjustmentId, str] = field(default_factory=dict)
    payouts: dict[str, FailedPayoutFacts] = field(default_factory=dict)
    # Lines recorded before, in other payouts: (category, payment or source ref) -> line ref.
    recorded_before: dict[tuple[PayoutLineCategory, str], str] = field(default_factory=dict)

    def gift(
        self,
        payment_ref: str,
        total: int,
        status: GiftStatus = GiftStatus.SUCCEEDED,
        *,
        kind: MethodKind | None = None,
        brand: CardBrand | None = None,
    ) -> GiftId:
        gift_id = GiftId(uuid.uuid4())
        self.gifts[payment_ref] = GiftFacts(gift_id, status, Cents(total), kind, brand)
        return gift_id

    def unmatched_paid(
        self, payment_ref: str, amount: int, status: UnmatchedStatus = UnmatchedStatus.RESOLVED
    ) -> None:
        self.unmatched[payment_ref] = UnmatchedFacts(status, Cents(amount))

    def adjust(self, kind: AdjustmentKind, ref: str, amount: int, payment_ref: str) -> AdjustmentId:
        adj = AdjustmentId(uuid.uuid4())
        self.adjustments[(kind, ref)] = AdjustmentFacts(adj, kind, SignedCents(amount), payment_ref)
        return adj

    # LedgerView
    def gift_for_payment(self, payment_ref: str) -> GiftFacts | None:
        return self.gifts.get(payment_ref)

    def adjustment(self, kind: AdjustmentKind, processor_ref: str) -> AdjustmentFacts | None:
        return self.adjustments.get((kind, processor_ref))

    def unmatched_payment(self, payment_ref: str) -> UnmatchedFacts | None:
        return self.unmatched.get(payment_ref)

    def unmatched_charge_before(self, payment_ref: str, line_ref: str) -> bool:
        return self.recorded_before.get((C.CHARGE, payment_ref), line_ref) != line_ref

    def unmatched_refund_before(self, payment_ref: str, line_ref: str) -> bool:
        return self.recorded_before.get((C.REFUND, payment_ref), line_ref) != line_ref

    def payout(self, payout_ref: str) -> FailedPayoutFacts | None:
        return self.payouts.get(payout_ref)

    def reversal_before(self, payout_ref: str, line_ref: str) -> bool:
        return self.recorded_before.get((C.PAYOUT_REVERSAL, payout_ref), line_ref) != line_ref

    def gift_explains_other_line(self, gift_id: GiftId, line_ref: str) -> bool:
        return self.linked_gifts.get(gift_id, line_ref) != line_ref

    def adjustment_explains_other_line(self, adjustment_id: AdjustmentId, line_ref: str) -> bool:
        return self.linked_adjustments.get(adjustment_id, line_ref) != line_ref


_n = iter(range(1, 1_000_000))


def line(
    category: PayoutLineCategory,
    gross: int,
    fee: int = 0,
    *,
    payment: str | None = None,
    source: str | None = None,
    billed_separately: bool = False,
) -> PayoutLine:
    return PayoutLine(
        line_ref=f"txn_FAKE{next(_n):06d}",
        payout_ref="po_FAKE000001",
        category=category,
        gross_cents=SignedCents(gross),
        fee_cents=SignedCents(fee),
        net_cents=SignedCents(gross - fee),
        payment_ref=payment,
        source_ref=source,
        fee_billed_separately=billed_separately,
        created_at=WHEN,
    )
