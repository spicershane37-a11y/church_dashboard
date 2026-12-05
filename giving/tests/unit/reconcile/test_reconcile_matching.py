# SPDX-License-Identifier: AGPL-3.0-or-later
"""Matching a payout to the ledger, to the cent (PLAN 6.5), without a database.

Payouts built from every line type; a single missing cent is caught; negative payouts.
"""

from __future__ import annotations

import pytest

from giving.contracts.ledger import AdjustmentKind, GiftStatus
from giving.contracts.provider import PayoutLine, PayoutStatus
from giving.contracts.states import ReconcileStatus, UnmatchedStatus
from giving.core.money import SignedCents
from giving.reconcile.matching import (
    LineProblem,
    PayoutProblem,
    adjustment_kind_for,
    match_payout,
)
from tests.unit.reconcile.fakes import C, Ledger, line


def every_kind_of_line(ledger: Ledger) -> list[PayoutLine]:
    """PLAN 6.5's list: gift, fee, refund, part refund, dispute lost, dispute won, dispute fee,
    bank gift returned after success, failed-payment fee."""
    ledger.gift("pi_FAKE_a", 10_000)
    ledger.gift("pi_FAKE_b", 5_000)
    ledger.gift("pi_FAKE_c", 2_500)
    ledger.gift("pi_FAKE_d", 4_000)
    ledger.gift("pi_FAKE_e", 3_000)
    ledger.adjust(AdjustmentKind.REFUND, "re_FAKE_full", -2_500, "pi_FAKE_c")
    ledger.adjust(AdjustmentKind.REFUND, "re_FAKE_part", -1_000, "pi_FAKE_b")
    ledger.adjust(AdjustmentKind.DISPUTE, "du_FAKE_1", -4_000, "pi_FAKE_d")
    ledger.adjust(AdjustmentKind.DISPUTE_REVERSAL, "du_FAKE_1", 4_000, "pi_FAKE_d")
    ledger.adjust(AdjustmentKind.RETURN, "pi_FAKE_e", -3_000, "pi_FAKE_e")
    return [
        line(C.CHARGE, 10_000, 320, payment="pi_FAKE_a"),
        line(C.CHARGE, 5_000, 175, payment="pi_FAKE_b"),
        line(C.CHARGE, 2_500, 103, payment="pi_FAKE_c"),
        line(C.CHARGE, 4_000, 146, payment="pi_FAKE_d"),
        line(C.CHARGE, 3_000, 24, payment="pi_FAKE_e"),
        line(C.REFUND, -2_500, payment="pi_FAKE_c", source="re_FAKE_full"),
        line(C.REFUND, -1_000, payment="pi_FAKE_b", source="re_FAKE_part"),
        line(C.DISPUTE, -4_000, 1_500, payment="pi_FAKE_d", source="du_FAKE_1"),
        line(C.DISPUTE_REVERSAL, 4_000, -1_500, payment="pi_FAKE_d", source="du_FAKE_1"),
        line(C.FEE, -1_500, source="du_FAKE_2"),  # a dispute fee on its own line
        line(C.RETURN, -3_000, payment="pi_FAKE_e"),
        line(C.FEE, -400),  # a failed-payment fee
    ]


def net(lines: list[PayoutLine]) -> int:
    return sum(x.net_cents for x in lines if x.category is not C.PAYOUT)


def test_a_payout_of_every_line_type_matches_to_the_cent() -> None:
    ledger = Ledger()
    lines = every_kind_of_line(ledger)
    amount = net(lines)
    lines.append(line(C.PAYOUT, -amount))
    verdict = match_payout(
        amount_cents=SignedCents(amount),
        processor_status=PayoutStatus.PAID,
        lines=lines,
        view=ledger,
    )
    assert verdict.status is ReconcileStatus.MATCHED
    assert verdict.mismatch_cents == 0
    assert verdict.problem_lines == ()
    linked = [m for m in verdict.lines if m.gift_id or m.adjustment_id]
    assert len(linked) == 10  # five gifts, five corrections; fees and the payout line stand alone


@pytest.mark.parametrize("off_by", [1, -1])
def test_a_single_missing_cent_is_caught(off_by: int) -> None:
    ledger = Ledger()
    lines = every_kind_of_line(ledger)
    amount = net(lines) + off_by
    verdict = match_payout(
        amount_cents=SignedCents(amount),
        processor_status=PayoutStatus.PAID,
        lines=lines,
        view=ledger,
    )
    assert verdict.status is ReconcileStatus.MISMATCH
    assert verdict.mismatch_cents == off_by
    assert verdict.problems == (PayoutProblem.DOES_NOT_ADD_UP,)


def test_a_negative_payout_matches_when_it_adds_up() -> None:
    ledger = Ledger()
    ledger.gift("pi_FAKE_n", 2_000)
    ledger.adjust(AdjustmentKind.DISPUTE, "du_FAKE_n", -2_000, "pi_FAKE_n")
    lines = [
        line(C.DISPUTE, -2_000, 1_500, payment="pi_FAKE_n", source="du_FAKE_n"),
        line(C.PAYOUT, 3_500),
    ]
    verdict = match_payout(
        amount_cents=SignedCents(-3_500),
        processor_status=PayoutStatus.PAID,
        lines=lines,
        view=ledger,
    )
    assert verdict.status is ReconcileStatus.MATCHED
    off = match_payout(
        amount_cents=SignedCents(-3_499),
        processor_status=PayoutStatus.PAID,
        lines=lines[:1],
        view=ledger,
    )
    assert off.status is ReconcileStatus.MISMATCH
    assert off.mismatch_cents == 1


def test_fees_billed_separately_still_add_up() -> None:
    ledger = Ledger()
    ledger.gift("pi_FAKE_s1", 1_000)
    ledger.gift("pi_FAKE_s2", 2_000)
    lines = [
        line(C.CHARGE, 1_000, 0, payment="pi_FAKE_s1", billed_separately=True),
        line(C.CHARGE, 2_000, 0, payment="pi_FAKE_s2", billed_separately=True),
        line(C.FEE, -147),  # the lump
    ]
    verdict = match_payout(
        amount_cents=SignedCents(2_853),
        processor_status=PayoutStatus.PAID,
        lines=lines,
        view=ledger,
    )
    assert verdict.status is ReconcileStatus.MATCHED


def test_billed_separately_with_a_fee_shown_is_a_contradiction() -> None:
    ledger = Ledger()
    ledger.gift("pi_FAKE_x", 1_000)
    lines = [line(C.CHARGE, 1_000, 59, payment="pi_FAKE_x", billed_separately=True)]
    verdict = match_payout(
        amount_cents=SignedCents(941),
        processor_status=PayoutStatus.PAID,
        lines=lines,
        view=ledger,
    )
    assert verdict.status is ReconcileStatus.MISMATCH
    assert verdict.lines[0].problem is LineProblem.FEE_CONTRADICTS


def _one(ledger: Ledger, the_line: PayoutLine) -> LineProblem | None:
    verdict = match_payout(
        amount_cents=the_line.net_cents,
        processor_status=PayoutStatus.PAID,
        lines=[the_line],
        view=ledger,
    )
    assert (verdict.status is ReconcileStatus.MATCHED) == (verdict.lines[0].problem is None)
    return verdict.lines[0].problem


def test_each_way_a_line_can_be_off() -> None:
    ledger = Ledger()
    ledger.gift("pi_FAKE_ok", 1_000)
    ledger.gift("pi_FAKE_proc", 1_000, GiftStatus.PROCESSING)
    ledger.adjust(AdjustmentKind.REFUND, "re_FAKE_r", -500, "pi_FAKE_ok")
    assert _one(ledger, line(C.CHARGE, 1_000, payment="pi_FAKE_nope")) is LineProblem.NO_GIFT
    assert _one(ledger, line(C.CHARGE, 1_000)) is LineProblem.NO_GIFT
    assert _one(ledger, line(C.CHARGE, 999, payment="pi_FAKE_ok")) is LineProblem.AMOUNT_DIFFERS
    assert (
        _one(ledger, line(C.CHARGE, 1_000, payment="pi_FAKE_proc"))
        is LineProblem.GIFT_NOT_SUCCEEDED
    )
    assert _one(ledger, line(C.REFUND, -500, source="re_FAKE_x")) is LineProblem.NO_ADJUSTMENT
    assert _one(ledger, line(C.REFUND, -500)) is LineProblem.NO_ADJUSTMENT
    assert _one(ledger, line(C.REFUND, -499, source="re_FAKE_r")) is LineProblem.AMOUNT_DIFFERS
    assert (
        _one(ledger, line(C.REFUND, -500, payment="pi_FAKE_other", source="re_FAKE_r"))
        is LineProblem.WRONG_GIFT
    )
    assert _one(ledger, line(C.REFUND, -500, source="re_FAKE_r")) is None
    assert _one(ledger, line(C.ADJUSTMENT, 100)) is LineProblem.UNEXPLAINED_CATEGORY
    assert _one(ledger, line(C.OTHER, -100)) is LineProblem.UNEXPLAINED_CATEGORY
    assert _one(ledger, line(C.FEE, -100)) is None


def test_a_failed_refund_is_a_refund_line_with_money_coming_back() -> None:
    ledger = Ledger()
    ledger.adjust(AdjustmentKind.REFUND_REVERSAL, "re_FAKE_f", 700, "pi_FAKE_f")
    the_line = line(C.REFUND, 700, payment="pi_FAKE_f", source="re_FAKE_f")
    assert adjustment_kind_for(the_line) is AdjustmentKind.REFUND_REVERSAL
    assert _one(ledger, the_line) is None


def test_a_return_is_found_by_its_payment_or_its_source() -> None:
    ledger = Ledger()
    ledger.adjust(AdjustmentKind.RETURN, "pi_FAKE_ret", -800, "pi_FAKE_ret")
    assert _one(ledger, line(C.RETURN, -800, payment="pi_FAKE_ret")) is None
    assert _one(ledger, line(C.RETURN, -800, source="pi_FAKE_ret")) is None
    assert _one(ledger, line(C.RETURN, -800, source="pi_FAKE_zzz")) is LineProblem.NO_ADJUSTMENT


def test_an_unmatched_payment_is_explained_only_once_an_officer_has_decided() -> None:
    ledger = Ledger()
    ledger.unmatched["pi_FAKE_twice"] = UnmatchedStatus.OPEN
    charge = line(C.CHARGE, 1_000, payment="pi_FAKE_twice")
    refund = line(C.REFUND, -1_000, payment="pi_FAKE_twice", source="re_FAKE_twice")
    assert _one(ledger, charge) is LineProblem.UNMATCHED_PAYMENT_OPEN
    assert _one(ledger, refund) is LineProblem.UNMATCHED_PAYMENT_OPEN
    ledger.unmatched["pi_FAKE_twice"] = UnmatchedStatus.RESOLVED
    assert _one(ledger, charge) is None
    assert _one(ledger, refund) is None


def test_one_gift_never_explains_two_lines() -> None:
    ledger = Ledger()
    gift_id = ledger.gift("pi_FAKE_dup", 1_000)
    first, second = (
        line(C.CHARGE, 1_000, payment="pi_FAKE_dup"),
        line(C.CHARGE, 1_000, payment="pi_FAKE_dup"),
    )
    verdict = match_payout(
        amount_cents=SignedCents(2_000),
        processor_status=PayoutStatus.PAID,
        lines=[first, second],
        view=ledger,
    )
    assert verdict.lines[0].gift_id == gift_id
    assert verdict.lines[1].problem is LineProblem.COUNTED_TWICE
    assert verdict.status is ReconcileStatus.MISMATCH
    # ... nor a line of another payout.
    ledger.linked_gifts[gift_id] = "txn_FAKE_elsewhere"
    assert _one(ledger, first) is LineProblem.COUNTED_TWICE


def test_one_adjustment_never_explains_two_lines() -> None:
    ledger = Ledger()
    adj = ledger.adjust(AdjustmentKind.REFUND, "re_FAKE_dup", -300, "pi_FAKE_q")
    a = line(C.REFUND, -300, source="re_FAKE_dup")
    b = line(C.REFUND, -300, source="re_FAKE_dup")
    verdict = match_payout(
        amount_cents=SignedCents(-600),
        processor_status=PayoutStatus.PAID,
        lines=[a, b],
        view=ledger,
    )
    assert verdict.lines[1].problem is LineProblem.COUNTED_TWICE
    ledger.linked_adjustments[adj] = "txn_FAKE_elsewhere"
    assert _one(ledger, a) is LineProblem.COUNTED_TWICE


def test_the_payouts_own_line_must_be_minus_its_amount() -> None:
    ledger = Ledger()
    verdict = match_payout(
        amount_cents=SignedCents(0),
        processor_status=PayoutStatus.PAID,
        lines=[line(C.PAYOUT, -1)],
        view=ledger,
    )
    assert verdict.lines[0].problem is LineProblem.PAYOUT_LINE_DIFFERS
    assert verdict.status is ReconcileStatus.MISMATCH


@pytest.mark.parametrize("status", [PayoutStatus.PENDING, PayoutStatus.IN_TRANSIT])
def test_a_payout_not_yet_paid_stays_pending_but_links_its_lines(status: PayoutStatus) -> None:
    ledger = Ledger()
    gift_id = ledger.gift("pi_FAKE_p", 1_000)
    lines = [line(C.CHARGE, 1_000, 59, payment="pi_FAKE_p"), line(C.OTHER, 5)]
    verdict = match_payout(
        amount_cents=SignedCents(0), processor_status=status, lines=lines, view=ledger
    )
    assert verdict.status is ReconcileStatus.PENDING
    assert verdict.lines[0].gift_id == gift_id


@pytest.mark.parametrize("status", [PayoutStatus.FAILED, PayoutStatus.CANCELED])
def test_a_payout_that_never_arrived_is_a_mismatch_by_its_whole_amount(
    status: PayoutStatus,
) -> None:
    ledger = Ledger()
    ledger.gift("pi_FAKE_f1", 1_000)
    lines = [line(C.CHARGE, 1_000, 59, payment="pi_FAKE_f1")]
    verdict = match_payout(
        amount_cents=SignedCents(941), processor_status=status, lines=lines, view=ledger
    )
    assert verdict.status is ReconcileStatus.MISMATCH
    assert verdict.mismatch_cents == 941
    assert verdict.problems == (PayoutProblem.NEVER_ARRIVED,)


def test_changed_lines_and_payout_problems_make_a_mismatch() -> None:
    ledger = Ledger()
    ledger.gift("pi_FAKE_c1", 1_000)
    the_line = line(C.CHARGE, 1_000, payment="pi_FAKE_c1")
    changed = match_payout(
        amount_cents=SignedCents(1_000),
        processor_status=PayoutStatus.PAID,
        lines=[the_line],
        view=ledger,
        changed_lines=frozenset({the_line.line_ref}),
    )
    assert changed.lines[0].problem is LineProblem.LINE_CHANGED
    assert changed.lines[0].gift_id is None
    gone = match_payout(
        amount_cents=SignedCents(1_000),
        processor_status=PayoutStatus.PAID,
        lines=[the_line],
        view=ledger,
        problems=[PayoutProblem.LINE_GONE],
    )
    assert gone.status is ReconcileStatus.MISMATCH
    assert gone.mismatch_cents == 0
    assert gone.problems == (PayoutProblem.LINE_GONE,)


def test_an_empty_payout_of_nothing_matches() -> None:
    verdict = match_payout(
        amount_cents=SignedCents(0), processor_status=PayoutStatus.PAID, lines=[], view=Ledger()
    )
    assert verdict.status is ReconcileStatus.MATCHED
