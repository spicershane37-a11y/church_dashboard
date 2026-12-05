# SPDX-License-Identifier: AGPL-3.0-or-later
"""Matching one payout to the ledger, to the cent (PLAN 6.5; ENGINEERING-STANDARDS M7).

Pure: the ledger is read through ``LedgerView``, so the rules can be tested over all inputs
without a database. ``service`` supplies a view backed by SQL.

**The arithmetic.** The net of every line except the payout's own balance line (category
``payout``) must add up to the payout's amount exactly. Not close. Equal. Negative payouts
(the processor takes money back from the bank) follow the same rule.

**Every line must be explained**, by category:

==================  =====================================================================
``charge``          a gift of ours, ``succeeded``, whose total equals the line's gross
``refund``          a ``refund`` adjustment (gross below zero) or a ``refund_reversal``
                    (gross above zero, a refund that failed), by the refund id
                    (``source_ref``), with the same amount
``dispute``         a ``dispute`` adjustment, by the dispute id (``source_ref``)
``dispute_reversal``  a ``dispute_reversal`` adjustment, by the dispute id
``return``          a ``return`` adjustment, by the payment id (``payment_ref``, else
                    ``source_ref``)
``fee``             explained by itself: a fee charged on its own line (dispute fee,
                    failed-debit fee, fees billed separately); it has no gift
``payout``          the payout itself; its net must be minus the payout's amount
``adjustment``,     never explained: something the processor added or removed that the
``other``           ledger knows nothing of. The payout is a mismatch until a person has
                    found out what it was (see the hand-back)
==================  =====================================================================

A charge, refund, dispute or return of a payment that the ledger recorded as an
**unmatched payment** (paid twice in two tabs, ``unmatched_payments``) is explained once an
officer has decided what it was, and is a mismatch while that decision is open.

A line whose processor says its fee is billed separately must show a fee of zero
(``PayoutLine.fee_billed_separately``); the lump fee then arrives on ``fee`` lines and the
arithmetic still holds. A gift or adjustment explains at most one line, in this payout and
across all payouts: a second line for it is a mismatch (it would count the money twice).
A line links its gift or adjustment only when it matches completely.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Final, Protocol

from giving.contracts.ledger import AdjustmentKind, GiftStatus
from giving.contracts.provider import PayoutLine, PayoutLineCategory, PayoutStatus
from giving.contracts.states import ReconcileStatus, UnmatchedStatus
from giving.core.ids import AdjustmentId, GiftId
from giving.core.money import Cents, SignedCents

_C = PayoutLineCategory

ADJUSTMENT_CATEGORIES: Final = frozenset({_C.REFUND, _C.DISPUTE, _C.DISPUTE_REVERSAL, _C.RETURN})
SELF_EXPLAINED: Final = frozenset({_C.FEE})
UNEXPLAINED: Final = frozenset({_C.ADJUSTMENT, _C.OTHER})
SETTLED: Final = frozenset({PayoutStatus.PAID})
NEVER_ARRIVED: Final = frozenset({PayoutStatus.FAILED, PayoutStatus.CANCELED})


class LineProblem(StrEnum):
    """Why one line is off. Codes only: they reach the officers' alert and the logs."""

    NO_GIFT = "no_gift"  # a charge that names no gift of ours
    GIFT_NOT_SUCCEEDED = "gift_not_succeeded"  # paid out, but the ledger has no success yet
    AMOUNT_DIFFERS = "amount_differs"  # the gift's total or the adjustment's amount differs
    NO_ADJUSTMENT = "no_adjustment"  # a correction the ledger has not recorded
    WRONG_GIFT = "wrong_gift"  # the adjustment is on a different payment's gift
    UNMATCHED_PAYMENT_OPEN = "unmatched_payment_open"  # waiting for an officer's decision
    UNEXPLAINED_CATEGORY = "unexplained_category"  # adjustment / other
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


@dataclass(frozen=True, slots=True)
class AdjustmentFacts:
    id: AdjustmentId
    kind: AdjustmentKind
    amount_cents: SignedCents
    gift_payment_ref: str | None  # the payment of the gift it corrects


class LedgerView(Protocol):
    """What matching reads from the ledger and from earlier payouts."""

    def gift_for_payment(self, payment_ref: str) -> GiftFacts | None: ...

    def adjustment(self, kind: AdjustmentKind, processor_ref: str) -> AdjustmentFacts | None: ...

    def unmatched_payment(self, payment_ref: str) -> UnmatchedStatus | None: ...

    def gift_explains_other_line(self, gift_id: GiftId, line_ref: str) -> bool:
        """A line other than ``line_ref`` already links this gift as its charge."""
        ...

    def adjustment_explains_other_line(
        self, adjustment_id: AdjustmentId, line_ref: str
    ) -> bool: ...


@dataclass(frozen=True, slots=True)
class LineMatch:
    """One line's verdict: the gift or adjustment it links, or the problem."""

    line_ref: str
    gift_id: GiftId | None = None
    adjustment_id: AdjustmentId | None = None
    problem: LineProblem | None = None


@dataclass(frozen=True, slots=True)
class PayoutVerdict:
    status: ReconcileStatus
    mismatch_cents: SignedCents
    lines: tuple[LineMatch, ...]
    problems: tuple[PayoutProblem, ...] = field(default=())

    @property
    def problem_lines(self) -> tuple[LineMatch, ...]:
        return tuple(line for line in self.lines if line.problem is not None)


def adjustment_kind_for(line: PayoutLine) -> AdjustmentKind | None:
    """Which adjustment kind a correction line is (``None`` for other categories)."""
    if line.category is _C.REFUND:
        return AdjustmentKind.REFUND_REVERSAL if line.gross_cents > 0 else AdjustmentKind.REFUND
    return {
        _C.DISPUTE: AdjustmentKind.DISPUTE,
        _C.DISPUTE_REVERSAL: AdjustmentKind.DISPUTE_REVERSAL,
        _C.RETURN: AdjustmentKind.RETURN,
    }.get(line.category)


def adjustment_ref_for(line: PayoutLine) -> str | None:
    """The ``adjustments.processor_ref`` a correction line names (contracts.ledger)."""
    if line.category is _C.RETURN:
        return line.payment_ref or line.source_ref
    return line.source_ref


class _Matcher:
    def __init__(self, view: LedgerView) -> None:
        self.view = view
        self.gifts: set[GiftId] = set()
        self.adjustments: set[AdjustmentId] = set()

    def _unmatched(self, line: PayoutLine, otherwise: LineProblem) -> LineMatch:
        status = None if line.payment_ref is None else self.view.unmatched_payment(line.payment_ref)
        if status is UnmatchedStatus.RESOLVED:
            return LineMatch(line.line_ref)
        if status is UnmatchedStatus.OPEN:
            return LineMatch(line.line_ref, problem=LineProblem.UNMATCHED_PAYMENT_OPEN)
        return LineMatch(line.line_ref, problem=otherwise)

    def charge(self, line: PayoutLine) -> LineMatch:
        ref = line.line_ref
        if line.fee_billed_separately and line.fee_cents != 0:
            return LineMatch(ref, problem=LineProblem.FEE_CONTRADICTS)
        gift = None if line.payment_ref is None else self.view.gift_for_payment(line.payment_ref)
        if gift is None:
            return self._unmatched(line, LineProblem.NO_GIFT)
        if gift.status is not GiftStatus.SUCCEEDED:
            return LineMatch(ref, problem=LineProblem.GIFT_NOT_SUCCEEDED)
        if int(gift.total_cents) != int(line.gross_cents):
            return LineMatch(ref, problem=LineProblem.AMOUNT_DIFFERS)
        if gift.id in self.gifts or self.view.gift_explains_other_line(gift.id, ref):
            return LineMatch(ref, problem=LineProblem.COUNTED_TWICE)
        self.gifts.add(gift.id)
        return LineMatch(ref, gift_id=gift.id)

    def correction(self, line: PayoutLine) -> LineMatch:
        ref = line.line_ref
        kind, processor_ref = adjustment_kind_for(line), adjustment_ref_for(line)
        found = None
        if kind is not None and processor_ref is not None:
            found = self.view.adjustment(kind, processor_ref)
        if found is None:
            return self._unmatched(line, LineProblem.NO_ADJUSTMENT)
        if found.amount_cents != line.gross_cents:
            return LineMatch(ref, problem=LineProblem.AMOUNT_DIFFERS)
        if line.payment_ref is not None and line.payment_ref != found.gift_payment_ref:
            return LineMatch(ref, problem=LineProblem.WRONG_GIFT)
        if found.id in self.adjustments or self.view.adjustment_explains_other_line(found.id, ref):
            return LineMatch(ref, problem=LineProblem.COUNTED_TWICE)
        self.adjustments.add(found.id)
        return LineMatch(ref, adjustment_id=found.id)


def match_payout(
    *,
    amount_cents: SignedCents,
    processor_status: PayoutStatus,
    lines: Sequence[PayoutLine],
    view: LedgerView,
    changed_lines: frozenset[str] = frozenset(),
    problems: Sequence[PayoutProblem] = (),
) -> PayoutVerdict:
    """The verdict on one payout. ``changed_lines``: line references the processor now
    reports differently from what was recorded. ``problems``: payout-level problems found
    while storing it. A payout not yet paid stays ``pending`` whatever its lines say (its
    matched lines are still linked; it is judged once paid, and a month with a pending
    payout cannot be signed); a failed or cancelled one never reached the bank and is a
    mismatch by its whole amount."""
    matcher = _Matcher(view)
    verdicts: list[LineMatch] = []
    total = 0
    for line in lines:
        if line.line_ref in changed_lines:
            verdicts.append(LineMatch(line.line_ref, problem=LineProblem.LINE_CHANGED))
        elif line.category is _C.PAYOUT:
            ok = line.net_cents == -amount_cents
            verdicts.append(
                LineMatch(line.line_ref, problem=None if ok else LineProblem.PAYOUT_LINE_DIFFERS)
            )
        elif line.category is _C.CHARGE:
            verdicts.append(matcher.charge(line))
        elif line.category in ADJUSTMENT_CATEGORIES:
            verdicts.append(matcher.correction(line))
        elif line.category in SELF_EXPLAINED:
            verdicts.append(LineMatch(line.line_ref))
        else:
            verdicts.append(LineMatch(line.line_ref, problem=LineProblem.UNEXPLAINED_CATEGORY))
        if line.category is not _C.PAYOUT:
            total += line.net_cents
    found = list(problems)
    difference = SignedCents(amount_cents - total)
    if processor_status in NEVER_ARRIVED:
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
