# SPDX-License-Identifier: AGPL-3.0-or-later
"""The nonprofit rate check's rules (PLAN 3.2; BUILD P08), without a database.

Fixtures for the nonprofit rate, the standard rate, American Express, an international card,
a zero fee and a late fee; two clean matches verify; one mismatch alarms.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from giving.contracts.provider import CardBrand, Funding, MethodKind, PaymentState, PaymentStatus
from giving.contracts.settings import STANDARD_CARD_RATE, FeeRate
from giving.contracts.states import RateState
from giving.core.errors import InvalidInput
from giving.core.money import BasisPoints, Cents, fee_for
from giving.reconcile.rate import Judgement, RateRow, decide, expected_fee, is_clean, judge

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
        approved_on=date(2026, 12, 1),
        verified_on=None,
        clean_match_count=0,
        last_mismatch_at=None,
        last_mismatch_payment_ref=None,
        changed_at=T0,
    )
    return replace(row, **changes)  # type: ignore[arg-type]


AT = T0 + timedelta(hours=2)


def test_plan_examples_ten_dollars_at_each_rate() -> None:
    assert expected_fee(Cents(1000), NONPROFIT) == 52
    assert expected_fee(Cents(1000), STANDARD_CARD_RATE) == 59


def test_a_fee_at_the_nonprofit_rate_matches() -> None:
    out = judge(approved(), payment(fee=52), at=AT, zone=ZONE)
    assert out.judgement is Judgement.MATCH
    assert out.row is not None
    assert out.row.clean_match_count == 1
    assert out.row.state is RateState.CHURCH_SAYS_APPROVED
    assert not out.raises_alarm


def test_a_fee_at_the_standard_rate_is_a_mismatch_and_alarms() -> None:
    p = payment(fee=59)
    out = judge(approved(clean_match_count=1), p, at=AT, zone=ZONE)
    assert out.judgement is Judgement.MISMATCH
    assert out.raises_alarm
    assert out.row is not None
    assert out.row.state is RateState.MISMATCH
    assert out.row.clean_match_count == 0
    assert out.row.last_mismatch_payment_ref == p.payment_ref
    assert out.row.last_mismatch_at == AT


@pytest.mark.parametrize("fee", [51, 53])
def test_one_cent_either_way_is_a_mismatch(fee: int) -> None:
    assert judge(approved(), payment(fee=fee), at=AT, zone=ZONE).judgement is Judgement.MISMATCH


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
    ],
)
def test_an_unclean_gift_is_never_judged(unclean: dict[str, object]) -> None:
    out = judge(approved(), payment(**unclean), at=AT, zone=ZONE)  # type: ignore[arg-type]
    assert out.judgement is Judgement.NOT_JUDGED
    assert out.row is None


@pytest.mark.parametrize("brand", [CardBrand.VISA, CardBrand.MASTERCARD, CardBrand.DISCOVER])
def test_us_visa_mastercard_and_discover_are_clean(brand: CardBrand) -> None:
    assert is_clean(payment(brand=brand))


@pytest.mark.parametrize(
    "zero", [{"fee": 0}, {"fee": 0, "billed_separately": True}, {"billed_separately": True}]
)
def test_a_zero_fee_is_never_read_as_free(zero: dict[str, object]) -> None:
    # Even when the entered rate would predict zero, zero is not judged a match.
    row = approved(entered=FeeRate(BasisPoints(0), Cents(0)))
    out = judge(row, payment(**zero), at=AT, zone=ZONE)  # type: ignore[arg-type]
    assert out.judgement is Judgement.FEE_BILLED_SEPARATELY
    assert out.row is None
    assert not out.raises_alarm


def test_a_late_fee_waits_then_is_judged() -> None:
    p = payment(fee=None)
    first = judge(approved(), p, at=AT, zone=ZONE)
    assert first.judgement is Judgement.FEE_NOT_KNOWN
    assert first.row is None
    later = judge(approved(), replace(p, fee_cents=Cents(52)), at=AT, zone=ZONE)
    assert later.judgement is Judgement.MATCH


def test_two_clean_matches_in_a_row_verify() -> None:
    first = judge(approved(), payment(created=T0 + timedelta(minutes=1)), at=AT, zone=ZONE)
    assert first.row is not None
    assert first.row.state is RateState.CHURCH_SAYS_APPROVED
    second_at = AT + timedelta(days=1)
    second = judge(first.row, payment(created=second_at), at=second_at, zone=ZONE)
    assert second.row is not None
    assert second.row.state is RateState.VERIFIED
    assert second.row.clean_match_count == 2
    assert second.row.verified_on == date(2026, 12, 2)


def test_the_same_payment_seen_twice_counts_once() -> None:
    p = payment(created=T0 + timedelta(minutes=1))
    first = judge(approved(), p, at=AT, zone=ZONE)
    assert first.row is not None
    again = judge(first.row, p, at=AT + timedelta(minutes=5), zone=ZONE)
    assert again.judgement is Judgement.MATCH
    assert again.row is None  # nothing written: still one match, not verified


def test_a_payment_whose_clock_runs_ahead_still_counts_once() -> None:
    # The processor's clock is ahead of ours: created_at is after our "at".
    p = payment(created=AT + timedelta(seconds=30))
    first = judge(approved(), p, at=AT, zone=ZONE)
    assert first.row is not None
    assert first.row.changed_at == p.created_at
    assert judge(first.row, p, at=AT + timedelta(seconds=1), zone=ZONE).row is None


def test_a_payment_from_before_the_decision_does_not_count() -> None:
    out = judge(approved(), payment(created=T0 - timedelta(minutes=1)), at=AT, zone=ZONE)
    assert out.judgement is Judgement.MATCH
    assert out.row is None


def test_a_payment_from_before_the_approval_date_is_not_judged() -> None:
    row = approved(approved_on=date(2026, 12, 2))
    out = judge(row, payment(fee=59, created=T0), at=AT, zone=ZONE)
    assert out.judgement is Judgement.NOT_JUDGED


def test_unclean_gifts_between_matches_do_not_break_the_row() -> None:
    first = judge(approved(), payment(created=T0 + timedelta(minutes=1)), at=AT, zone=ZONE)
    assert first.row is not None
    amex = judge(first.row, payment(brand=CardBrand.AMEX, fee=99), at=AT, zone=ZONE)
    assert amex.row is None
    later = AT + timedelta(hours=1)
    second = judge(first.row, payment(created=later), at=later, zone=ZONE)
    assert second.row is not None
    assert second.row.state is RateState.VERIFIED


def test_a_mismatch_between_two_matches_starts_the_count_again() -> None:
    first = judge(approved(), payment(created=T0 + timedelta(minutes=1)), at=AT, zone=ZONE)
    assert first.row is not None
    bad = judge(first.row, payment(fee=59), at=AT, zone=ZONE)
    assert bad.row is not None
    assert bad.row.clean_match_count == 0
    # In mismatch nothing more is judged until an officer decides again.
    later = AT + timedelta(hours=1)
    assert judge(bad.row, payment(created=later), at=later, zone=ZONE).row is None


def test_a_verified_rate_alarms_when_a_clean_gift_stops_matching() -> None:
    row = approved(state=RateState.VERIFIED, verified_on=date(2026, 12, 1), clean_match_count=2)
    ok = judge(row, payment(), at=AT, zone=ZONE)
    assert ok.judgement is Judgement.MATCH
    assert ok.row is None
    bad = judge(row, payment(fee=59), at=AT, zone=ZONE)
    assert bad.raises_alarm
    assert bad.row is not None
    assert bad.row.state is RateState.MISMATCH
    assert bad.row.verified_on is None


@pytest.mark.parametrize("state", [RateState.NOT_APPLIED, RateState.APPLIED])
def test_nothing_is_judged_before_an_officer_says_approved(state: RateState) -> None:
    row = approved(state=state, entered=None, approved_on=None)
    assert judge(row, payment(fee=59), at=AT, zone=ZONE).judgement is Judgement.NOT_JUDGED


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


@given(
    amount=st.integers(min_value=50, max_value=10_000_000),
    pct=st.integers(min_value=0, max_value=1000),
    fixed=st.integers(min_value=0, max_value=100),
    delta=st.integers(min_value=-500, max_value=500),
)
def test_only_the_exact_fee_matches(amount: int, pct: int, fixed: int, delta: int) -> None:
    rate = FeeRate(BasisPoints(pct), Cents(fixed))
    exact = fee_for(Cents(amount), BasisPoints(pct), Cents(fixed))
    fee = exact + delta
    assume(fee >= 0)
    out = judge(approved(entered=rate), payment(amount, fee), at=AT, zone=ZONE)
    if fee == 0:
        assert out.judgement is Judgement.FEE_BILLED_SEPARATELY
    elif delta == 0:
        assert out.judgement is Judgement.MATCH
    else:
        assert out.judgement is Judgement.MISMATCH
