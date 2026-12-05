# SPDX-License-Identifier: AGPL-3.0-or-later
"""Deposit matching over thousands of generated payouts (ENGINEERING-STANDARDS 4: "Tests over
all inputs ... deposit matching").

A payout generated to be consistent with its ledger always matches; moving its amount by
any number of cents, or any one line's net, always makes it a mismatch by exactly that many
cents; a payout that is not paid yet is never judged.
"""

from __future__ import annotations

from dataclasses import replace

from hypothesis import assume, given
from hypothesis import strategies as st

from giving.contracts.ledger import AdjustmentKind
from giving.contracts.provider import PayoutLine, PayoutStatus
from giving.contracts.states import ReconcileStatus
from giving.core.money import SignedCents
from giving.reconcile.matching import PayoutProblem, match_payout
from tests.unit.reconcile.fakes import C, Ledger, line

cents = st.integers(min_value=1, max_value=1_000_000)
fees = st.integers(min_value=0, max_value=5_000)


@st.composite
def consistent_payout(draw: st.DrawFn) -> tuple[Ledger, list[PayoutLine]]:
    """A ledger and payout lines that explain each other: charges, part or whole refunds,
    failed refunds, disputes won and lost, returns and standalone fees."""
    ledger = Ledger()
    lines: list[PayoutLine] = []
    for i in range(draw(st.integers(min_value=0, max_value=8))):
        total = draw(cents)
        pay = f"pi_FAKE_{i}"
        ledger.gift(pay, total)
        lines.append(line(C.CHARGE, total, draw(fees), payment=pay))
        kind = draw(st.sampled_from(["none", "refund", "refund_failed", "dispute", "return"]))
        part = draw(st.integers(min_value=1, max_value=total))
        if kind == "refund":
            ledger.adjust(AdjustmentKind.REFUND, f"re_FAKE_{i}", -part, pay)
            lines.append(line(C.REFUND, -part, payment=pay, source=f"re_FAKE_{i}"))
        elif kind == "refund_failed":
            ledger.adjust(AdjustmentKind.REFUND, f"re_FAKE_{i}", -part, pay)
            ledger.adjust(AdjustmentKind.REFUND_REVERSAL, f"re_FAKE_{i}", part, pay)
            lines.append(line(C.REFUND, -part, payment=pay, source=f"re_FAKE_{i}"))
            lines.append(line(C.REFUND, part, payment=pay, source=f"re_FAKE_{i}"))
        elif kind == "dispute":
            ledger.adjust(AdjustmentKind.DISPUTE, f"du_FAKE_{i}", -total, pay)
            lines.append(line(C.DISPUTE, -total, 1_500, payment=pay, source=f"du_FAKE_{i}"))
            if draw(st.booleans()):
                ledger.adjust(AdjustmentKind.DISPUTE_REVERSAL, f"du_FAKE_{i}", total, pay)
                lines.append(line(C.DISPUTE_REVERSAL, total, payment=pay, source=f"du_FAKE_{i}"))
        elif kind == "return":
            ledger.adjust(AdjustmentKind.RETURN, pay, -total, pay)
            lines.append(line(C.RETURN, -total, payment=pay))
    for _ in range(draw(st.integers(min_value=0, max_value=3))):
        lines.append(line(C.FEE, -draw(fees)))
    return ledger, draw(st.permutations(lines))


def _net(lines: list[PayoutLine]) -> int:
    return sum(x.net_cents for x in lines)


@given(consistent_payout())
def test_a_consistent_payout_always_matches(case: tuple[Ledger, list[PayoutLine]]) -> None:
    ledger, lines = case
    verdict = match_payout(
        amount_cents=SignedCents(_net(lines)),
        processor_status=PayoutStatus.PAID,
        lines=lines,
        view=ledger,
    )
    assert verdict.status is ReconcileStatus.MATCHED
    assert verdict.mismatch_cents == 0


@given(consistent_payout(), st.integers(min_value=-1_000_000, max_value=1_000_000))
def test_any_difference_in_the_amount_is_caught_to_the_cent(
    case: tuple[Ledger, list[PayoutLine]], off: int
) -> None:
    ledger, lines = case
    verdict = match_payout(
        amount_cents=SignedCents(_net(lines) + off),
        processor_status=PayoutStatus.PAID,
        lines=lines,
        view=ledger,
    )
    if off == 0:
        assert verdict.status is ReconcileStatus.MATCHED
    else:
        assert verdict.status is ReconcileStatus.MISMATCH
        assert verdict.mismatch_cents == off
        assert PayoutProblem.DOES_NOT_ADD_UP in verdict.problems


@given(consistent_payout(), st.data())
def test_a_line_whose_money_differs_from_the_ledger_is_caught(
    case: tuple[Ledger, list[PayoutLine]], data: st.DataObject
) -> None:
    ledger, lines = case
    money = [i for i, x in enumerate(lines) if x.category is not C.FEE]
    assume(money)
    i = data.draw(st.sampled_from(money))
    off = data.draw(st.integers(min_value=-500, max_value=500).filter(bool))
    bad = lines[i]
    lines[i] = replace(
        bad,
        gross_cents=SignedCents(bad.gross_cents + off),
        net_cents=SignedCents(bad.net_cents + off),
    )
    # Even when the payout amount follows the changed line, the ledger disagrees.
    verdict = match_payout(
        amount_cents=SignedCents(_net(lines)),
        processor_status=PayoutStatus.PAID,
        lines=lines,
        view=ledger,
    )
    assert verdict.status is ReconcileStatus.MISMATCH
    # Usually line i itself; a failed refund's line moved onto its reversal's amount takes
    # the reversal instead, and the real reversal line is then counted twice.
    assert verdict.problem_lines


@given(
    consistent_payout(),
    st.sampled_from([PayoutStatus.PENDING, PayoutStatus.IN_TRANSIT]),
    st.integers(),
)
def test_a_payout_not_yet_paid_is_never_judged(
    case: tuple[Ledger, list[PayoutLine]], status: PayoutStatus, amount: int
) -> None:
    ledger, lines = case
    verdict = match_payout(
        amount_cents=SignedCents(amount), processor_status=status, lines=lines, view=ledger
    )
    assert verdict.status is ReconcileStatus.PENDING
