# SPDX-License-Identifier: AGPL-3.0-or-later
"""The nonprofit rate check's rules (PLAN 3.2; BUILD P08; decision 9), without a database.

Fixtures for the nonprofit rate, the standard rate, American Express, an international card,
a zero fee and a late fee; two clean matches verify; one mismatch alarms; a gift under
``RATE_CHECK_MIN_CENTS``, one whose fee cannot tell the rates apart and one made on the
approval day are never judged (review F9, F10).
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from giving.contracts.provider import CardBrand, Funding, MethodKind, PaymentState, PaymentStatus
from giving.contracts.reconcile import RATE_CHECK_MIN_CENTS
from giving.contracts.settings import STANDARD_CARD_RATE, FeeRate
from giving.contracts.states import RateState
from giving.core.errors import Conflict, InvalidInput
from giving.core.money import BasisPoints, Cents, fee_for
from giving.reconcile.rate import (
    Judgement,
    Outcome,
    RateRow,
    applied,
    decide,
    expected_fee,
    is_clean,
    judge,
)

ZONE = "America/New_York"
T0 = datetime(2026, 12, 1, 17, 0, tzinfo=UTC)
NONPROFIT = FeeRate(BasisPoints(220), Cents(30))

_refs = iter(range(1, 1_000_000))


def payment(
    amount: int = 1000,
    fee: int | None = 52,
    *,
    created: datetime | None = None,
    brand: CardBrand | None = CardBrand.VISA,
    country: str | None = "US",
    kind: MethodKind | None = MethodKind.CARD,
    status: PaymentStatus = PaymentStatus.SUCCEEDED,
    billed_separately: bool = False,
    ref: str | None = None,
) -> PaymentState:
    return PaymentState(
        payment_ref=ref or f"pi_FAKE{next(_refs):06d}",
        status=status,
        amount_cents=Cents(amount),
        reference=None,
        attempt_reference=None,
        customer_ref=None,
        payment_method_ref=None,
        method_kind=kind,
        created_at=created or T0 + timedelta(hours=1),
        fee_cents=None if fee is None else Cents(fee),
        fee_billed_separately=billed_separately,
        card_brand=brand,
        card_country=country,
        funding=Funding.CREDIT if kind is MethodKind.CARD else None,
    )


def approved(**changes: object) -> RateRow:
    row = RateRow(
        state=RateState.CHURCH_SAYS_APPROVED,
        entered=NONPROFIT,
        approved_on=date(2026, 11, 30),
        verified_on=None,
        clean_match_count=0,
        last_mismatch_at=None,
        last_mismatch_payment_ref=None,
        changed_at=T0,
    )
    return replace(row, **changes)  # type: ignore[arg-type]


AT = T0 + timedelta(hours=2)


def j(row: RateRow, p: PaymentState, *, at: datetime = AT) -> Outcome:
    return judge(row, p, standard=STANDARD_CARD_RATE, at=at, zone=ZONE)


def test_plan_examples_ten_dollars_at_each_rate() -> None:
    assert expected_fee(Cents(1000), NONPROFIT) == 52
    assert expected_fee(Cents(1000), STANDARD_CARD_RATE) == 59


def test_a_fee_at_the_nonprofit_rate_matches_and_counts() -> None:
    p = payment(fee=52)
    out = j(approved(), p)
    assert out.judgement is Judgement.MATCH
    assert out.counts
    assert out.row is not None
    assert out.row.clean_match_count == 1
    assert out.row.last_counted_payment_ref == p.payment_ref
    assert out.row.state is RateState.CHURCH_SAYS_APPROVED
    assert not out.raises_alarm


def test_a_fee_at_the_standard_rate_is_a_mismatch_and_alarms() -> None:
    p = payment(fee=59)
    out = j(approved(clean_match_count=1), p)
    assert out.judgement is Judgement.MISMATCH
    assert out.raises_alarm
    assert not out.counts
    assert out.row is not None
    assert out.row.state is RateState.MISMATCH
    assert out.row.clean_match_count == 0
    assert out.row.last_mismatch_payment_ref == p.payment_ref
    assert out.row.last_mismatch_at == AT


@pytest.mark.parametrize("fee", [51, 53])
def test_one_cent_either_way_is_a_mismatch(fee: int) -> None:
    assert j(approved(), payment(fee=fee)).judgement is Judgement.MISMATCH


@pytest.mark.parametrize(
    "unclean",
    [
        {"brand": CardBrand.AMEX, "fee": 59},
        {"brand": CardBrand.DINERS, "fee": 59},
        {"brand": None, "fee": 59},
        {"country": "GB", "fee": 99},
        {"country": None, "fee": 99},
        {"kind": MethodKind.BANK, "brand": None, "country": None, "fee": 8},
        {"status": PaymentStatus.PROCESSING, "fee": 59},
        {"status": PaymentStatus.FAILED, "fee": 59},
        {"amount": RATE_CHECK_MIN_CENTS - 1, "fee": 99},
    ],
    ids=[
        "amex",
        "diners",
        "no-brand",
        "international",
        "no-country",
        "bank",
        "processing",
        "failed",
        "under-500",
    ],
)
def test_an_unclean_gift_is_never_judged(unclean: dict[str, object]) -> None:
    out = j(approved(), payment(**unclean))  # type: ignore[arg-type]
    assert out.judgement is Judgement.NOT_JUDGED
    assert out.row is None


@pytest.mark.parametrize("brand", [CardBrand.VISA, CardBrand.MASTERCARD, CardBrand.DISCOVER])
def test_us_visa_mastercard_and_discover_are_clean(brand: CardBrand) -> None:
    assert is_clean(payment(brand=brand))


def test_a_gift_of_exactly_the_minimum_is_clean() -> None:
    # Decision 9: "under 500 cents is never clean"; 500 itself is.
    assert is_clean(payment(RATE_CHECK_MIN_CENTS))
    assert not is_clean(payment(RATE_CHECK_MIN_CENTS - 1))


def test_a_fee_that_cannot_tell_the_rates_apart_is_never_judged() -> None:
    # Review F9: at 51 cents 2.9% + 30 and 2.2% + 30 both give 31. Even with the minimum
    # lowered, two such gifts must never verify the nonprofit rate.
    assert expected_fee(Cents(51), NONPROFIT) == expected_fee(Cents(51), STANDARD_CARD_RATE)
    same = approved(entered=STANDARD_CARD_RATE)
    out = j(same, payment(1000, 59))
    assert out.judgement is Judgement.NOT_JUDGED
    assert out.row is None


def test_a_payment_made_on_the_approval_day_is_not_judged() -> None:
    # Review F10: the processor's switch may take effect during that day (church time).
    row = approved(approved_on=date(2026, 12, 1))
    assert j(row, payment(fee=59, created=T0)).judgement is Judgement.NOT_JUDGED
    # 04:59 UTC on 2 December is still 1 December in New York.
    late_that_day = datetime(2026, 12, 2, 4, 59, tzinfo=UTC)
    assert j(row, payment(fee=59, created=late_that_day)).judgement is Judgement.NOT_JUDGED
    next_day = datetime(2026, 12, 2, 5, 0, tzinfo=UTC)
    assert j(row, payment(fee=59, created=next_day)).judgement is Judgement.MISMATCH


@pytest.mark.parametrize(
    "zero", [{"fee": 0}, {"fee": 0, "billed_separately": True}, {"billed_separately": True}]
)
def test_a_zero_fee_is_never_read_as_free(zero: dict[str, object]) -> None:
    out = j(approved(), payment(**zero))  # type: ignore[arg-type]
    assert out.judgement is Judgement.FEE_BILLED_SEPARATELY
    assert out.row is None
    assert not out.raises_alarm


def test_a_late_fee_waits_then_is_judged() -> None:
    p = payment(fee=None)
    first = j(approved(), p)
    assert first.judgement is Judgement.FEE_NOT_KNOWN
    assert first.row is None
    later = j(approved(), replace(p, fee_cents=Cents(52)))
    assert later.judgement is Judgement.MATCH


def test_two_clean_matches_in_a_row_verify() -> None:
    first = j(approved(), payment())
    assert first.row is not None
    assert first.row.state is RateState.CHURCH_SAYS_APPROVED
    second_at = AT + timedelta(days=1)
    second = j(first.row, payment(created=second_at), at=second_at)
    assert second.row is not None
    assert second.row.state is RateState.VERIFIED
    assert second.row.clean_match_count == 2
    assert second.row.verified_on == date(2026, 12, 2)


def test_unclean_gifts_between_matches_do_not_break_the_row() -> None:
    first = j(approved(), payment())
    assert first.row is not None
    amex = j(first.row, payment(brand=CardBrand.AMEX, fee=99))
    assert amex.row is None
    later = AT + timedelta(hours=1)
    second = j(first.row, payment(created=later), at=later)
    assert second.row is not None
    assert second.row.state is RateState.VERIFIED


def test_a_mismatch_between_two_matches_starts_the_count_again() -> None:
    first = j(approved(), payment())
    assert first.row is not None
    bad = j(first.row, payment(fee=59))
    assert bad.row is not None
    assert bad.row.clean_match_count == 0
    # In mismatch nothing more is judged until an officer decides again.
    later = AT + timedelta(hours=1)
    assert j(bad.row, payment(created=later), at=later).row is None


def test_a_verified_rate_alarms_when_a_clean_gift_stops_matching() -> None:
    row = approved(state=RateState.VERIFIED, verified_on=date(2026, 12, 1), clean_match_count=2)
    ok = j(row, payment())
    assert ok.judgement is Judgement.MATCH
    assert ok.row is None
    assert not ok.counts
    bad = j(row, payment(fee=59))
    assert bad.raises_alarm
    assert bad.row is not None
    assert bad.row.state is RateState.MISMATCH
    assert bad.row.verified_on is None


@pytest.mark.parametrize("state", [RateState.NOT_APPLIED, RateState.APPLIED])
def test_nothing_is_judged_before_an_officer_says_approved(state: RateState) -> None:
    row = approved(state=state, entered=None, approved_on=None)
    assert j(row, payment(fee=59)).judgement is Judgement.NOT_JUDGED


def test_a_decision_starts_judging_afresh() -> None:
    row = approved(state=RateState.MISMATCH, clean_match_count=0, last_mismatch_at=T0)
    new = decide(row, entered=NONPROFIT, approved_on=date(2026, 12, 1), at=AT, zone=ZONE)
    assert new.state is RateState.CHURCH_SAYS_APPROVED
    assert new.entered == NONPROFIT
    assert new.clean_match_count == 0
    assert new.verified_on is None
    assert new.changed_at == AT
    assert new.last_mismatch_at == T0  # the history of the alarm is kept


def test_a_decision_refuses_a_cap_and_a_future_date() -> None:
    with pytest.raises(InvalidInput):
        decide(
            approved(),
            entered=FeeRate(BasisPoints(220), Cents(30), Cents(500)),
            approved_on=date(2026, 12, 1),
            at=AT,
            zone=ZONE,
        )
    with pytest.raises(InvalidInput):
        decide(approved(), entered=NONPROFIT, approved_on=date(2026, 12, 2), at=AT, zone=ZONE)


def test_the_church_day_decides_what_future_means() -> None:
    # 03:00 UTC on 2 December is still 1 December in New York.
    at = datetime(2026, 12, 2, 3, 0, tzinfo=UTC)
    decide(approved(), entered=NONPROFIT, approved_on=date(2026, 12, 1), at=at, zone=ZONE)
    with pytest.raises(InvalidInput):
        decide(approved(), entered=NONPROFIT, approved_on=date(2026, 12, 2), at=at, zone=ZONE)


def test_applying_moves_not_applied_to_applied_once() -> None:
    # Contract-gaps 35.
    fresh = approved(state=RateState.NOT_APPLIED, entered=None, approved_on=None)
    row = applied(fresh, applied_on=date(2026, 12, 1), at=AT, zone=ZONE)
    assert (row.state, row.applied_on, row.changed_at) == (
        RateState.APPLIED,
        date(2026, 12, 1),
        AT,
    )
    with pytest.raises(Conflict):
        applied(row, applied_on=date(2026, 12, 1), at=AT, zone=ZONE)
    with pytest.raises(InvalidInput):
        applied(fresh, applied_on=date(2026, 12, 2), at=AT, zone=ZONE)


@given(
    amount=st.integers(min_value=RATE_CHECK_MIN_CENTS, max_value=10_000_000),
    pct=st.integers(min_value=0, max_value=1000),
    fixed=st.integers(min_value=0, max_value=100),
    delta=st.integers(min_value=-500, max_value=500),
)
def test_only_the_exact_fee_matches(amount: int, pct: int, fixed: int, delta: int) -> None:
    rate = FeeRate(BasisPoints(pct), Cents(fixed))
    exact = fee_for(Cents(amount), BasisPoints(pct), Cents(fixed))
    assume(exact != expected_fee(Cents(amount), STANDARD_CARD_RATE))
    fee = exact + delta
    assume(fee >= 0)
    out = j(approved(entered=rate), payment(amount, fee))
    if fee == 0:
        assert out.judgement is Judgement.FEE_BILLED_SEPARATELY
    elif delta == 0:
        assert out.judgement is Judgement.MATCH
    else:
        assert out.judgement is Judgement.MISMATCH
