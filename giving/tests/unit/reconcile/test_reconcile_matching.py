# SPDX-License-Identifier: AGPL-3.0-or-later
"""Matching a payout to the ledger, to the cent (PLAN 6.5; decision 8), without a database.

Payouts built from every line type; a single missing cent is caught; negative payouts;
unmatched payments, payout reversals, acknowledged lines and fee flags (review F2, F4, F8,
F13; contract-gaps 33, 34).
"""

from __future__ import annotations

import pytest

from giving.contracts.ledger import AdjustmentKind, GiftStatus
from giving.contracts.provider import CardBrand, MethodKind, PayoutLine, PayoutStatus
from giving.contracts.reasons import UnmatchedResolution
from giving.contracts.settings import STANDARD_BANK_RATE, STANDARD_CARD_RATE, FeeRate
from giving.contracts.states import ReconcileStatus, UnmatchedStatus
from giving.core.money import Cents, SignedCents
from giving.reconcile.matching import (
    FailedPayoutFacts,
    LineProblem,
    PayoutProblem,
    UnmatchedFacts,
    adjustment_kind_for,
    adjustment_ref_for,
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


def officer_explained(lines: list[PayoutLine]) -> frozenset[str]:
    """The lines an officer acknowledged: fee lines not billed separately (review F8)."""
    return frozenset(x.line_ref for x in lines if x.category is C.FEE)


def net(lines: list[PayoutLine]) -> int:
    return sum(x.net_cents for x in lines if x.category is not C.PAYOUT)


def test_a_payout_of_every_line_type_matches_to_the_cent() -> None:
    ledger = Ledger()
    lines = every_kind_of_line(ledger)
    ledger.adjust(AdjustmentKind.REFUND_REVERSAL, "re_FAKE_part", 1_000, "pi_FAKE_b")
    ledger.payouts["po_FAKE_bounced"] = FailedPayoutFacts(SignedCents(2_000), never_arrived=True)
    reserve = line(C.RESERVE, -700)
    lines += [
        line(C.REFUND_FAILURE, 1_000, payment="pi_FAKE_b", source="re_FAKE_part"),
        line(C.PAYOUT_REVERSAL, 2_000, source="po_FAKE_bounced"),
        reserve,
    ]
    amount = net(lines)
    lines.append(line(C.PAYOUT, -amount))
    acknowledged = officer_explained(lines) | {reserve.line_ref}
    verdict = match_payout(
        amount_cents=SignedCents(amount),
        processor_status=PayoutStatus.PAID,
        lines=lines,
        view=ledger,
        acknowledged=acknowledged,
    )
    assert verdict.status is ReconcileStatus.MATCHED
    assert verdict.mismatch_cents == 0
    assert verdict.problem_lines == ()
    linked = [m for m in verdict.lines if m.gift_id or m.adjustment_id]
    assert len(linked) == 11  # five gifts, six corrections
    assert {m.line_ref for m in verdict.lines if m.acknowledged} == acknowledged
    # Without the officer the fees and the reserve keep it a mismatch.
    alone = match_payout(
        amount_cents=SignedCents(amount),
        processor_status=PayoutStatus.PAID,
        lines=lines,
        view=ledger,
    )
    assert alone.status is ReconcileStatus.MISMATCH
    assert {m.problem for m in alone.problem_lines} == {
        LineProblem.FEE_NOT_EXPLAINED,
        LineProblem.UNEXPLAINED_CATEGORY,
    }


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
        acknowledged=officer_explained(lines),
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
        line(C.FEE, -147, billed_separately=True),  # the lump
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
    ok = "pi_FAKE_ok"
    assert (
        _one(ledger, line(C.REFUND, -500, payment=ok, source="re_FAKE_x"))
        is LineProblem.NO_ADJUSTMENT
    )
    assert _one(ledger, line(C.REFUND, -500, payment=ok)) is LineProblem.NO_ADJUSTMENT
    assert (
        _one(ledger, line(C.REFUND, -499, payment=ok, source="re_FAKE_r"))
        is LineProblem.AMOUNT_DIFFERS
    )
    assert (
        _one(ledger, line(C.REFUND, -500, payment="pi_FAKE_other", source="re_FAKE_r"))
        is LineProblem.WRONG_GIFT
    )
    assert _one(ledger, line(C.REFUND, -500, payment=ok, source="re_FAKE_r")) is None
    assert _one(ledger, line(C.ADJUSTMENT, 100)) is LineProblem.UNEXPLAINED_CATEGORY
    assert _one(ledger, line(C.RESERVE, -100)) is LineProblem.UNEXPLAINED_CATEGORY
    assert _one(ledger, line(C.OTHER, -100)) is LineProblem.UNEXPLAINED_CATEGORY
    assert _one(ledger, line(C.FEE, -100)) is LineProblem.FEE_NOT_EXPLAINED
    assert _one(ledger, line(C.FEE, -100, billed_separately=True)) is None


@pytest.mark.parametrize(
    "category", [C.REFUND, C.REFUND_FAILURE, C.DISPUTE, C.DISPUTE_REVERSAL, C.RETURN]
)
def test_a_correction_line_that_names_no_payment_is_a_mismatch(category: C) -> None:
    # Review F13: without the payment the wrong-gift check cannot run, so it never matches,
    # even when an adjustment of that id and amount exists.
    ledger = Ledger()
    gross = -400 if category in {C.REFUND, C.DISPUTE, C.RETURN} else 400
    kind = adjustment_kind_for(line(category, gross))
    assert kind is not None
    ref = "pi_FAKE_np" if category is C.RETURN else "re_FAKE_np"
    ledger.adjust(kind, ref, gross, "pi_FAKE_np")
    assert _one(ledger, line(category, gross, payment="pi_FAKE_np", source=ref)) is None
    assert _one(ledger, line(category, gross, source=ref)) is LineProblem.NO_PAYMENT


def test_a_failed_refund_is_its_own_line_with_money_coming_back() -> None:
    # Contract-gaps 33: REFUND_FAILURE, matched to the refund_reversal by the refund id.
    ledger = Ledger()
    ledger.adjust(AdjustmentKind.REFUND_REVERSAL, "re_FAKE_f", 700, "pi_FAKE_f")
    the_line = line(C.REFUND_FAILURE, 700, payment="pi_FAKE_f", source="re_FAKE_f")
    assert adjustment_kind_for(the_line) is AdjustmentKind.REFUND_REVERSAL
    assert _one(ledger, the_line) is None
    # A positive REFUND line is not a failed refund: it finds no refund of +700.
    assert (
        _one(ledger, line(C.REFUND, 700, payment="pi_FAKE_f", source="re_FAKE_f"))
        is LineProblem.NO_ADJUSTMENT
    )


def test_a_return_is_found_by_its_payment() -> None:
    ledger = Ledger()
    ledger.adjust(AdjustmentKind.RETURN, "pi_FAKE_ret", -800, "pi_FAKE_ret")
    assert _one(ledger, line(C.RETURN, -800, payment="pi_FAKE_ret")) is None
    assert adjustment_ref_for(line(C.RETURN, -800, source="pi_FAKE_ret")) is None
    assert _one(ledger, line(C.RETURN, -800, source="pi_FAKE_ret")) is LineProblem.NO_PAYMENT


def test_an_unmatched_payment_is_explained_only_once_an_officer_has_decided() -> None:
    ledger = Ledger()
    ledger.unmatched_paid("pi_FAKE_twice", 1_000, UnmatchedStatus.OPEN)
    charge = line(C.CHARGE, 1_000, payment="pi_FAKE_twice")
    assert _one(ledger, charge) is LineProblem.UNMATCHED_PAYMENT_OPEN
    ledger.unmatched_paid("pi_FAKE_twice", 1_000)
    assert _one(ledger, charge) is None


def test_a_refunded_unmatched_payment_explains_one_full_refund_of_its_own_once() -> None:
    """Hardening fix A item 4: an unmatched payment resolved as refunded (by the steward or
    on seeing the refund) explains a refund line of its whole amount, once; not another
    amount, and not twice, in this payout or an earlier one."""
    ledger = Ledger()
    ledger.unmatched["pi_FAKE_back"] = UnmatchedFacts(
        UnmatchedStatus.RESOLVED, Cents(5_000), UnmatchedResolution.REFUND_SEEN
    )
    refund = line(C.REFUND, -5_000, payment="pi_FAKE_back", source="re_FAKE_back")
    assert _one(ledger, refund) is None
    part = line(C.REFUND, -500, payment="pi_FAKE_back", source="re_FAKE_part")
    assert _one(ledger, part) is LineProblem.AMOUNT_DIFFERS
    verdict = match_payout(
        amount_cents=SignedCents(-10_000),
        processor_status=PayoutStatus.PAID,
        lines=[refund, line(C.REFUND, -5_000, payment="pi_FAKE_back", source="re_FAKE_2")],
        view=ledger,
    )
    assert [m.problem for m in verdict.lines] == [None, LineProblem.COUNTED_TWICE]
    ledger.recorded_before[(C.REFUND, "pi_FAKE_back")] = "txn_FAKE_earlier"
    assert _one(ledger, refund) is LineProblem.COUNTED_TWICE


def test_a_resolved_unmatched_payment_explains_one_charge_of_its_own_amount_once() -> None:
    # Review F2, decision 8: not any amount, not twice, and never a refund or a dispute.
    ledger = Ledger()
    ledger.unmatched_paid("pi_FAKE_dupe", 5_000)
    assert (
        _one(ledger, line(C.CHARGE, 99_999, payment="pi_FAKE_dupe")) is LineProblem.AMOUNT_DIFFERS
    )
    first, second = (
        line(C.CHARGE, 5_000, payment="pi_FAKE_dupe"),
        line(C.CHARGE, 5_000, payment="pi_FAKE_dupe"),
    )
    verdict = match_payout(
        amount_cents=SignedCents(10_000),
        processor_status=PayoutStatus.PAID,
        lines=[first, second],
        view=ledger,
    )
    assert [m.problem for m in verdict.lines] == [None, LineProblem.COUNTED_TWICE]
    # ... nor a charge line of another payout recorded earlier.
    ledger.recorded_before[(C.CHARGE, "pi_FAKE_dupe")] = "txn_FAKE_earlier"
    assert _one(ledger, first) is LineProblem.COUNTED_TWICE
    for correction in (
        line(C.REFUND, -500, payment="pi_FAKE_dupe", source="re_FAKE_dupe"),
        line(C.DISPUTE, -5_000, payment="pi_FAKE_dupe", source="du_FAKE_dupe"),
    ):
        assert _one(ledger, correction) is LineProblem.NO_ADJUSTMENT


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
    a = line(C.REFUND, -300, payment="pi_FAKE_q", source="re_FAKE_dup")
    b = line(C.REFUND, -300, payment="pi_FAKE_q", source="re_FAKE_dup")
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


@pytest.mark.parametrize("status", [PayoutStatus.FAILED, PayoutStatus.CANCELED])
def test_a_payout_that_never_arrived_is_settled_by_acknowledging_its_own_line(
    status: PayoutStatus,
) -> None:
    ledger = Ledger()
    ledger.gift("pi_FAKE_f2", 1_000)
    charge, own = line(C.CHARGE, 1_000, 59, payment="pi_FAKE_f2"), line(C.PAYOUT, -941)
    other = line(C.RESERVE, 0)

    def judged(acknowledged: set[str], lines: list[PayoutLine]) -> ReconcileStatus:
        return match_payout(
            amount_cents=SignedCents(941),
            processor_status=status,
            lines=lines,
            view=ledger,
            acknowledged=frozenset(acknowledged),
        ).status

    assert judged({own.line_ref}, [charge, own]) is ReconcileStatus.MATCHED
    # Acknowledging any other line, or a payout line that is not -amount, is not enough.
    assert judged({other.line_ref}, [charge, own, other]) is ReconcileStatus.MISMATCH
    wrong = line(C.PAYOUT, -940)
    assert judged({wrong.line_ref}, [charge, wrong]) is ReconcileStatus.MISMATCH


def test_a_charge_and_a_changed_line_are_never_explained_by_an_acknowledgement() -> None:
    ledger = Ledger()
    charge = line(C.CHARGE, 1_000, payment="pi_FAKE_none")
    reserve = line(C.RESERVE, -50)
    verdict = match_payout(
        amount_cents=SignedCents(950),
        processor_status=PayoutStatus.PAID,
        lines=[charge, reserve],
        view=ledger,
        changed_lines=frozenset({reserve.line_ref}),
        acknowledged=frozenset({charge.line_ref, reserve.line_ref}),
    )
    assert [m.problem for m in verdict.lines] == [LineProblem.NO_GIFT, LineProblem.LINE_CHANGED]


def test_a_payout_reversal_is_explained_by_a_failed_payout_of_ours_once() -> None:
    # Review F4: the money of a failed payout, re-sent in a later one.
    ledger = Ledger()
    ledger.payouts["po_FAKE_failed"] = FailedPayoutFacts(SignedCents(941), never_arrived=True)
    ledger.payouts["po_FAKE_paid"] = FailedPayoutFacts(SignedCents(941), never_arrived=False)
    ok = line(C.PAYOUT_REVERSAL, 941, source="po_FAKE_failed")
    assert _one(ledger, ok) is None
    assert (
        _one(ledger, line(C.PAYOUT_REVERSAL, 940, source="po_FAKE_failed"))
        is LineProblem.AMOUNT_DIFFERS
    )
    for source in ("po_FAKE_paid", "po_FAKE_unknown", None):
        assert (
            _one(ledger, line(C.PAYOUT_REVERSAL, 941, source=source))
            is LineProblem.NO_FAILED_PAYOUT
        )
    # Not the payout itself, and never twice.
    own = match_payout(
        amount_cents=SignedCents(941),
        processor_status=PayoutStatus.PAID,
        lines=[ok],
        view=ledger,
        payout_ref="po_FAKE_failed",
    )
    assert own.lines[0].problem is LineProblem.NO_FAILED_PAYOUT
    twice = match_payout(
        amount_cents=SignedCents(1_882),
        processor_status=PayoutStatus.PAID,
        lines=[ok, line(C.PAYOUT_REVERSAL, 941, source="po_FAKE_failed")],
        view=ledger,
    )
    assert [m.problem for m in twice.lines] == [None, LineProblem.COUNTED_TWICE]
    ledger.recorded_before[(C.PAYOUT_REVERSAL, "po_FAKE_failed")] = "txn_FAKE_earlier"
    assert _one(ledger, ok) is LineProblem.COUNTED_TWICE


def _rate(kind: MethodKind) -> FeeRate:
    return STANDARD_CARD_RATE if kind is MethodKind.CARD else STANDARD_BANK_RATE


def test_a_charge_whose_fee_is_not_the_expected_rates_is_flagged_but_still_matches() -> None:
    # Review F8: flagged for a person; the processor's price depends on what the line does
    # not show (an international card), so it is not a mismatch.
    ledger = Ledger()
    ledger.gift("pi_FAKE_v", 1_000, kind=MethodKind.CARD, brand=CardBrand.VISA)
    ledger.gift("pi_FAKE_a", 1_000, kind=MethodKind.CARD, brand=CardBrand.AMEX)
    ledger.gift("pi_FAKE_b", 1_000, kind=MethodKind.BANK)
    ledger.gift("pi_FAKE_u", 1_000)

    def flagged(the_line: PayoutLine) -> bool:
        verdict = match_payout(
            amount_cents=the_line.net_cents,
            processor_status=PayoutStatus.PAID,
            lines=[the_line],
            view=ledger,
            expected_rate=_rate,
        )
        assert verdict.status is ReconcileStatus.MATCHED
        return bool(verdict.fee_flags)

    assert not flagged(line(C.CHARGE, 1_000, 59, payment="pi_FAKE_v"))  # 2.9% + 30
    assert flagged(line(C.CHARGE, 1_000, 60, payment="pi_FAKE_v"))
    assert flagged(line(C.CHARGE, 1_000, 58, payment="pi_FAKE_v"))
    assert not flagged(line(C.CHARGE, 1_000, 99, payment="pi_FAKE_a"))  # Amex: priced apart
    assert not flagged(line(C.CHARGE, 1_000, 8, payment="pi_FAKE_b"))  # 0.8%
    assert flagged(line(C.CHARGE, 1_000, 9, payment="pi_FAKE_b"))
    assert not flagged(line(C.CHARGE, 1_000, 99, payment="pi_FAKE_u"))  # method not known
    assert not flagged(line(C.CHARGE, 1_000, 0, payment="pi_FAKE_v", billed_separately=True))
    # Without a rate there is no flag at all.
    plain = match_payout(
        amount_cents=SignedCents(940),
        processor_status=PayoutStatus.PAID,
        lines=[line(C.CHARGE, 1_000, 60, payment="pi_FAKE_v")],
        view=ledger,
    )
    assert plain.fee_flags == ()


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
