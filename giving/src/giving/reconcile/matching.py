# SPDX-License-Identifier: AGPL-3.0-or-later
"""Matching one payout to the ledger, to the cent (PLAN 6.5; ENGINEERING-STANDARDS M7;
decision 8).

Pure: the ledger is read through ``LedgerView``, so the rules can be tested over all inputs
without a database. ``service`` supplies a view backed by SQL.

**The arithmetic.** The net of every line except the payout's own balance line (category
``payout``) must add up to the payout's amount exactly. Not close. Equal. Negative payouts
(the processor takes money back from the bank) follow the same rule.

**Every line must be explained**, by category:

====================  ===================================================================
``charge``            a gift of ours, ``succeeded``, whose total equals the line's gross
                      (decision 8); or, for a payment recorded as an **unmatched payment**
                      an officer has resolved, exactly one charge line of that payment's
                      own amount, once (decision 8; review F2)
``refund``            a ``refund`` adjustment, by the refund id (``source_ref``), with the
                      same amount
``refund_failure``    a ``refund_reversal`` adjustment by the refund id (contract-gaps 33)
``dispute``           a ``dispute`` adjustment, by the dispute id (``source_ref``)
``dispute_reversal``  a ``dispute_reversal`` adjustment, by the dispute id
``return``            a ``return`` adjustment, by the payment id (``payment_ref``)
``payout_reversal``   an earlier payout of ours, by its id (``source_ref``), that the
                      processor reports ``failed`` or ``canceled``, of the same amount,
                      re-sent once (review F4)
``fee``               only when the processor marks it billed separately (a lump fee);
                      any other fee line is for an officer to acknowledge (review F8)
``payout``            the payout itself; its net must be minus the payout's amount
``adjustment``,       never explained by the books: the processor's own corrections, reserves
``reserve``,          and the rest. The payout is a mismatch until an officer acknowledges
``other``             the line (``ReconcileApi.acknowledge_line``; decision 8)
====================  ===================================================================

Every correction line names the payment it belongs to (``payment_ref``); one that does not is
a mismatch (review F13). A line whose processor says its fee is billed separately must show a
fee of zero. A gift or adjustment explains at most one line, in this payout and across all
payouts: a second line for it is a mismatch (it would count the money twice). A line links its
gift or adjustment only when it matches completely.

**Acknowledged lines.** A line an officer acknowledged (code, sealed note, who; decision 8)
counts as explained, whatever the books say, except a charge (never acknowledged: a gift's
money is fixed in the ledger) and a line the processor now reports differently. A payout that
never arrived (``failed``/``canceled``) is a mismatch by its whole amount until an officer
acknowledges its own ``payout`` line (code ``payout_failed``); its money comes back later as
a ``payout_reversal`` line of another payout.

**Fees** (review F8): a charge line whose fee differs from the fee at the rate
``contracts.settings.fee_rate_for`` gives for the gift's method is **flagged**
(``LineMatch.fee_differs``) for the officers' page. It does not make the payout a mismatch:
the processor's price for a card depends on facts the line does not carry (an international
card costs more), so a difference is a question for a person, not proof of a fault.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Final, Protocol

from giving.contracts.ledger import AdjustmentKind, GiftStatus
from giving.contracts.provider import (
    CardBrand,
    MethodKind,
    PayoutLine,
    PayoutLineCategory,
    PayoutStatus,
)
from giving.contracts.reasons import UnmatchedResolution
from giving.contracts.settings import FeeRate
from giving.contracts.states import ReconcileStatus, UnmatchedStatus
from giving.core.ids import AdjustmentId, GiftId
from giving.core.money import Cents, SignedCents, fee_for

_C = PayoutLineCategory

ADJUSTMENT_CATEGORIES: Final = frozenset(
    {_C.REFUND, _C.REFUND_FAILURE, _C.DISPUTE, _C.DISPUTE_REVERSAL, _C.RETURN}
)
UNEXPLAINED: Final = frozenset({_C.ADJUSTMENT, _C.RESERVE, _C.OTHER})
SETTLED: Final = frozenset({PayoutStatus.PAID})
NEVER_ARRIVED: Final = frozenset({PayoutStatus.FAILED, PayoutStatus.CANCELED})
FEE_CHECKED_BRANDS: Final = frozenset({CardBrand.VISA, CardBrand.MASTERCARD, CardBrand.DISCOVER})
"""Card brands whose fee the standard or nonprofit rate prices (PLAN 3.2); others differ."""


class LineProblem(StrEnum):
    """Why one line is off. Codes only: they reach the officers' alert and the logs."""

    NO_GIFT = "no_gift"  # a charge that names no gift of ours
    GIFT_NOT_SUCCEEDED = "gift_not_succeeded"  # paid out, but the ledger has no success yet
    AMOUNT_DIFFERS = "amount_differs"  # the gift's total or the adjustment's amount differs
    NO_ADJUSTMENT = "no_adjustment"  # a correction the ledger has not recorded
    NO_PAYMENT = "no_payment"  # a correction line that names no payment (review F13)
    WRONG_GIFT = "wrong_gift"  # the adjustment is on a different payment's gift
    UNMATCHED_PAYMENT_OPEN = "unmatched_payment_open"  # waiting for an officer's decision
    UNEXPLAINED_CATEGORY = "unexplained_category"  # adjustment / reserve / other
    FEE_NOT_EXPLAINED = "fee_not_explained"  # a fee line not billed separately (review F8)
    NO_FAILED_PAYOUT = "no_failed_payout"  # a payout reversal of no failed payout of ours
    COUNTED_TWICE = "counted_twice"  # its gift or adjustment already explains another line
    FEE_CONTRADICTS = "fee_contradicts"  # billed separately, yet a fee is shown
    PAYOUT_LINE_DIFFERS = "payout_line_differs"  # the payout's own line is not -amount
    LINE_CHANGED = "line_changed"  # the processor now reports this line differently


class PayoutProblem(StrEnum):
    """Why a whole payout is off."""

    DOES_NOT_ADD_UP = "does_not_add_up"  # lines' net differs from the amount
    NEVER_ARRIVED = "never_arrived"  # failed or cancelled: nothing reached the bank
    LINE_GONE = "line_gone"  # a line we recorded is no longer reported
    FACTS_CHANGED = "facts_changed"  # amount, date or account differ from what we recorded


@dataclass(frozen=True, slots=True)
class GiftFacts:
    id: GiftId
    status: GiftStatus
    total_cents: Cents
    method_kind: MethodKind | None = None
    card_brand: CardBrand | None = None


@dataclass(frozen=True, slots=True)
class AdjustmentFacts:
    id: AdjustmentId
    kind: AdjustmentKind
    amount_cents: SignedCents
    gift_payment_ref: str | None  # the payment of the gift it corrects


@dataclass(frozen=True, slots=True)
class UnmatchedFacts:
    """A payment the ledger recorded as no gift's (``unmatched_payments``), and how it was
    resolved (``None`` while open)."""

    status: UnmatchedStatus
    amount_cents: Cents
    resolution: UnmatchedResolution | None = None


REFUNDED: Final = frozenset(
    {UnmatchedResolution.REFUNDED_BY_CHURCH, UnmatchedResolution.REFUND_SEEN}
)
"""Resolutions under which the payment's refund line is explained by the payment itself
(hardening fix A item 4): the refund of a payment that was no gift has no adjustment."""


@dataclass(frozen=True, slots=True)
class FailedPayoutFacts:
    """An earlier payout of ours that a ``payout_reversal`` line may name."""

    amount_cents: SignedCents
    never_arrived: bool  # the processor reports it failed or cancelled


class LedgerView(Protocol):
    """What matching reads from the ledger and from earlier payouts."""

    def gift_for_payment(self, payment_ref: str) -> GiftFacts | None: ...

    def adjustment(self, kind: AdjustmentKind, processor_ref: str) -> AdjustmentFacts | None: ...

    def unmatched_payment(self, payment_ref: str) -> UnmatchedFacts | None: ...

    def gift_explains_other_line(self, gift_id: GiftId, line_ref: str) -> bool:
        """A line other than ``line_ref`` already links this gift as its charge."""
        ...

    def adjustment_explains_other_line(
        self, adjustment_id: AdjustmentId, line_ref: str
    ) -> bool: ...

    def unmatched_charge_before(self, payment_ref: str, line_ref: str) -> bool:
        """Another charge line of this unmatched payment was recorded before ``line_ref``
        (by when it was recorded, then by its reference): that one is the line it explains."""
        ...

    def unmatched_refund_before(self, payment_ref: str, line_ref: str) -> bool:
        """The same, for a refund line of this unmatched payment (fix A item 4)."""
        ...

    def payout(self, payout_ref: str) -> FailedPayoutFacts | None:
        """A recorded payout by its processor id, with whether it never arrived."""
        ...

    def reversal_before(self, payout_ref: str, line_ref: str) -> bool:
        """Another ``payout_reversal`` line of this payout was recorded before ``line_ref``."""
        ...


ExpectedRate = Callable[[MethodKind], FeeRate]
"""The rate ``fee_rate_for`` gives for a method kind, for the fee flag (review F8)."""


@dataclass(frozen=True, slots=True)
class LineMatch:
    """One line's verdict: the gift or adjustment it links, or the problem."""

    line_ref: str
    gift_id: GiftId | None = None
    adjustment_id: AdjustmentId | None = None
    problem: LineProblem | None = None
    acknowledged: bool = False  # explained by an officer's acknowledgement
    fee_differs: bool = False  # a charge whose fee is not the expected rate's (flag only)


@dataclass(frozen=True, slots=True)
class PayoutVerdict:
    status: ReconcileStatus
    mismatch_cents: SignedCents
    lines: tuple[LineMatch, ...]
    problems: tuple[PayoutProblem, ...] = field(default=())

    @property
    def problem_lines(self) -> tuple[LineMatch, ...]:
        return tuple(line for line in self.lines if line.problem is not None)

    @property
    def fee_flags(self) -> tuple[LineMatch, ...]:
        return tuple(line for line in self.lines if line.fee_differs)


_KIND_OF: Final = {
    _C.REFUND: AdjustmentKind.REFUND,
    _C.REFUND_FAILURE: AdjustmentKind.REFUND_REVERSAL,
    _C.DISPUTE: AdjustmentKind.DISPUTE,
    _C.DISPUTE_REVERSAL: AdjustmentKind.DISPUTE_REVERSAL,
    _C.RETURN: AdjustmentKind.RETURN,
}


def adjustment_kind_for(line: PayoutLine) -> AdjustmentKind | None:
    """Which adjustment kind a correction line is (``None`` for other categories)."""
    return _KIND_OF.get(line.category)


def adjustment_ref_for(line: PayoutLine) -> str | None:
    """The ``adjustments.processor_ref`` a correction line names (contracts.ledger): the
    payment for a return, else the refund or dispute id."""
    if line.category is _C.RETURN:
        return line.payment_ref
    return line.source_ref


def expected_fee(gross: Cents, rate: FeeRate) -> Cents:
    """The fee the processor takes on ``gross`` at ``rate`` (half a cent rounds up)."""
    return fee_for(gross, rate.pct, rate.fixed, rate.cap)


class _Matcher:
    def __init__(self, view: LedgerView, expected_rate: ExpectedRate | None) -> None:
        self.view = view
        self.expected_rate = expected_rate
        self.gifts: set[GiftId] = set()
        self.adjustments: set[AdjustmentId] = set()
        self.unmatched: set[str] = set()
        self.unmatched_refunds: set[str] = set()
        self.reversals: set[str] = set()

    def _unmatched_charge(self, line: PayoutLine) -> LineMatch:
        ref = line.line_ref
        payment = line.payment_ref
        facts = None if payment is None else self.view.unmatched_payment(payment)
        if payment is None or facts is None:
            return LineMatch(ref, problem=LineProblem.NO_GIFT)
        if facts.status is UnmatchedStatus.OPEN:
            return LineMatch(ref, problem=LineProblem.UNMATCHED_PAYMENT_OPEN)
        if int(facts.amount_cents) != int(line.gross_cents):
            return LineMatch(ref, problem=LineProblem.AMOUNT_DIFFERS)
        if payment in self.unmatched or self.view.unmatched_charge_before(payment, ref):
            return LineMatch(ref, problem=LineProblem.COUNTED_TWICE)
        self.unmatched.add(payment)
        return LineMatch(ref)

    def _unmatched_refund(self, line: PayoutLine, kind: AdjustmentKind | None) -> LineMatch | None:
        """A refund line of a payment that was no gift's, resolved as refunded (by the
        steward, or by the program on seeing this very line: fix A item 4): explained by the
        payment itself when it refunds the whole amount, once. ``None``: not that case."""
        payment = line.payment_ref
        if kind is not AdjustmentKind.REFUND or payment is None:
            return None
        facts = self.view.unmatched_payment(payment)
        if facts is None or facts.resolution not in REFUNDED:
            return None
        ref = line.line_ref
        if int(facts.amount_cents) != -int(line.gross_cents):
            return LineMatch(ref, problem=LineProblem.AMOUNT_DIFFERS)
        if payment in self.unmatched_refunds or self.view.unmatched_refund_before(payment, ref):
            return LineMatch(ref, problem=LineProblem.COUNTED_TWICE)
        self.unmatched_refunds.add(payment)
        return LineMatch(ref)

    def _fee_differs(self, line: PayoutLine, gift: GiftFacts) -> bool:
        if self.expected_rate is None or gift.method_kind is None or line.fee_billed_separately:
            return False
        if gift.method_kind is MethodKind.CARD and gift.card_brand not in FEE_CHECKED_BRANDS:
            return False
        rate = self.expected_rate(gift.method_kind)
        return int(line.fee_cents) != int(expected_fee(Cents(int(line.gross_cents)), rate))

    def charge(self, line: PayoutLine) -> LineMatch:
        ref = line.line_ref
        if line.fee_billed_separately and line.fee_cents != 0:
            return LineMatch(ref, problem=LineProblem.FEE_CONTRADICTS)
        gift = None if line.payment_ref is None else self.view.gift_for_payment(line.payment_ref)
        if gift is None:
            return self._unmatched_charge(line)
        if gift.status is not GiftStatus.SUCCEEDED:
            return LineMatch(ref, problem=LineProblem.GIFT_NOT_SUCCEEDED)
        if int(gift.total_cents) != int(line.gross_cents):
            return LineMatch(ref, problem=LineProblem.AMOUNT_DIFFERS)
        if gift.id in self.gifts or self.view.gift_explains_other_line(gift.id, ref):
            return LineMatch(ref, problem=LineProblem.COUNTED_TWICE)
        self.gifts.add(gift.id)
        return LineMatch(ref, gift_id=gift.id, fee_differs=self._fee_differs(line, gift))

    def correction(self, line: PayoutLine) -> LineMatch:
        ref = line.line_ref
        if line.payment_ref is None:
            return LineMatch(ref, problem=LineProblem.NO_PAYMENT)
        kind, processor_ref = adjustment_kind_for(line), adjustment_ref_for(line)
        found = None
        if kind is not None and processor_ref is not None:
            found = self.view.adjustment(kind, processor_ref)
        if found is None:
            return self._unmatched_refund(line, kind) or LineMatch(
                ref, problem=LineProblem.NO_ADJUSTMENT
            )
        if found.amount_cents != line.gross_cents:
            return LineMatch(ref, problem=LineProblem.AMOUNT_DIFFERS)
        if line.payment_ref != found.gift_payment_ref:
            return LineMatch(ref, problem=LineProblem.WRONG_GIFT)
        if found.id in self.adjustments or self.view.adjustment_explains_other_line(found.id, ref):
            return LineMatch(ref, problem=LineProblem.COUNTED_TWICE)
        self.adjustments.add(found.id)
        return LineMatch(ref, adjustment_id=found.id)

    def reversal(self, line: PayoutLine, own_ref: str | None) -> LineMatch:
        ref, failed_ref = line.line_ref, line.source_ref
        earlier = None if failed_ref is None else self.view.payout(failed_ref)
        if failed_ref is None or failed_ref == own_ref or earlier is None:
            return LineMatch(ref, problem=LineProblem.NO_FAILED_PAYOUT)
        if not earlier.never_arrived:
            return LineMatch(ref, problem=LineProblem.NO_FAILED_PAYOUT)
        if int(earlier.amount_cents) != int(line.net_cents):
            return LineMatch(ref, problem=LineProblem.AMOUNT_DIFFERS)
        if failed_ref in self.reversals or self.view.reversal_before(failed_ref, ref):
            return LineMatch(ref, problem=LineProblem.COUNTED_TWICE)
        self.reversals.add(failed_ref)
        return LineMatch(ref)

    def fee(self, line: PayoutLine) -> LineMatch:
        if line.fee_billed_separately:
            return LineMatch(line.line_ref)
        return LineMatch(line.line_ref, problem=LineProblem.FEE_NOT_EXPLAINED)


def _acknowledge(match: LineMatch, line: PayoutLine) -> LineMatch:
    """An acknowledged line counts as explained (module docstring)."""
    if (
        match.problem is None
        or line.category is _C.CHARGE
        or match.problem is LineProblem.LINE_CHANGED
    ):
        return match
    return LineMatch(match.line_ref, acknowledged=True)


def match_payout(
    *,
    amount_cents: SignedCents,
    processor_status: PayoutStatus,
    lines: Sequence[PayoutLine],
    view: LedgerView,
    payout_ref: str | None = None,
    changed_lines: frozenset[str] = frozenset(),
    acknowledged: frozenset[str] = frozenset(),
    problems: Sequence[PayoutProblem] = (),
    expected_rate: ExpectedRate | None = None,
) -> PayoutVerdict:
    """The verdict on one payout. ``changed_lines``: line references the processor now
    reports differently from what was recorded. ``acknowledged``: line references an officer
    acknowledged. ``problems``: payout-level problems found while storing it.
    ``expected_rate``: the rate for the fee flag (``None``: no flag). A payout not yet paid
    stays ``pending`` whatever its lines say (its matched lines are still linked; it is judged
    once paid, and a month with a pending payout cannot be signed); a failed or cancelled one
    never reached the bank and is a mismatch by its whole amount until its own line is
    acknowledged."""
    matcher = _Matcher(view, expected_rate)
    verdicts: list[LineMatch] = []
    total = 0
    failure_acknowledged = False
    for line in lines:
        if line.line_ref in changed_lines:
            match = LineMatch(line.line_ref, problem=LineProblem.LINE_CHANGED)
        elif line.category is _C.PAYOUT:
            ok = line.net_cents == -amount_cents
            match = LineMatch(
                line.line_ref, problem=None if ok else LineProblem.PAYOUT_LINE_DIFFERS
            )
            failure_acknowledged |= ok and line.line_ref in acknowledged
        elif line.category is _C.CHARGE:
            match = matcher.charge(line)
        elif line.category in ADJUSTMENT_CATEGORIES:
            match = matcher.correction(line)
        elif line.category is _C.PAYOUT_REVERSAL:
            match = matcher.reversal(line, payout_ref)
        elif line.category is _C.FEE:
            match = matcher.fee(line)
        else:
            match = LineMatch(line.line_ref, problem=LineProblem.UNEXPLAINED_CATEGORY)
        if line.line_ref in acknowledged:
            match = _acknowledge(match, line)
        verdicts.append(match)
        if line.category is not _C.PAYOUT:
            total += line.net_cents
    found = list(problems)
    difference = SignedCents(amount_cents - total)
    if processor_status in NEVER_ARRIVED and not failure_acknowledged:
        found.append(PayoutProblem.NEVER_ARRIVED)
        difference = amount_cents
    elif difference != 0:
        found.append(PayoutProblem.DOES_NOT_ADD_UP)
    line_problem = any(v.problem is not None for v in verdicts)
    if processor_status not in SETTLED | NEVER_ARRIVED:
        # Not paid yet: judged when it is (the ledger may still be catching up).
        status = ReconcileStatus.PENDING
    elif found or line_problem:
        status = ReconcileStatus.MISMATCH
    else:
        status = ReconcileStatus.MATCHED
    return PayoutVerdict(
        status=status,
        mismatch_cents=SignedCents(0) if status is ReconcileStatus.MATCHED else difference,
        lines=tuple(verdicts),
        problems=tuple(found),
    )
