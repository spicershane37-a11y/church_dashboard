# SPDX-License-Identifier: AGPL-3.0-or-later
"""Known examples for the fee arithmetic, and the refusals."""

from __future__ import annotations

import pytest

from giving.core.errors import MoneyError
from giving.core.money import (
    BasisPoints,
    Cents,
    basis_points,
    cents,
    fee_for,
    gross_up,
    net_of,
    signed_cents,
)

CARD_STANDARD = (BasisPoints(290), Cents(30))
CARD_NONPROFIT = (BasisPoints(220), Cents(30))
ACH = (BasisPoints(80), Cents(0), Cents(500))


def test_a_ten_dollar_card_gift_costs_59_cents_at_the_standard_rate() -> None:
    assert fee_for(Cents(1000), *CARD_STANDARD) == 59


def test_a_ten_dollar_card_gift_costs_52_cents_at_the_nonprofit_rate() -> None:
    assert fee_for(Cents(1000), *CARD_NONPROFIT) == 52


def test_half_a_cent_rounds_up_as_stripe_states() -> None:
    # 2% of 125 cents is 2.5 cents: Stripe's rule "0.025 rounds up to 0.03".
    assert fee_for(Cents(125), BasisPoints(200), Cents(0)) == 3


def test_less_than_half_a_cent_rounds_down() -> None:
    # 2% of 124 cents is 2.48 cents.
    assert fee_for(Cents(124), BasisPoints(200), Cents(0)) == 2


def test_a_bank_gift_fee_is_capped_at_five_dollars() -> None:
    assert fee_for(Cents(100_000), *ACH) == 500
    assert fee_for(Cents(10_000), *ACH) == 80


def test_the_cap_applies_to_the_whole_fee_including_the_fixed_part() -> None:
    assert fee_for(Cents(100_000), BasisPoints(100), Cents(30), Cents(500)) == 500


def test_covering_the_fee_on_a_hundred_dollar_bank_gift_adds_81_cents() -> None:
    # PLAN.md 4.3 shows "about $0.81" for a $100 bank gift.
    assert gross_up(Cents(10_000), *ACH) == 10_081


def test_covering_the_fee_on_a_hundred_dollar_card_gift_at_the_standard_rate() -> None:
    total = gross_up(Cents(10_000), *CARD_STANDARD)
    assert total == 10_330
    assert total - fee_for(total, *CARD_STANDARD) >= 10_000
    assert (total - 1) - fee_for(Cents(total - 1), *CARD_STANDARD) < 10_000


def test_covering_the_fee_on_a_large_bank_gift_adds_exactly_the_cap() -> None:
    assert gross_up(Cents(1_000_000), *ACH) == 1_000_500


def test_with_no_fee_the_total_is_the_gift() -> None:
    assert gross_up(Cents(5000), BasisPoints(0), Cents(0)) == 5000
    assert gross_up(Cents(5000), BasisPoints(290), Cents(30), Cents(0)) == 5000


def test_net_of_can_be_negative_for_a_tiny_card_charge() -> None:
    assert net_of(Cents(10), *CARD_STANDARD) == -20
    assert net_of(Cents(10_000), *CARD_STANDARD) == 9680


@pytest.mark.parametrize("bad", [1.0, "5", True, None])
def test_amounts_must_be_whole_ints(bad: object) -> None:
    with pytest.raises(MoneyError):
        cents(bad)  # type: ignore[arg-type]
    with pytest.raises(MoneyError):
        signed_cents(bad)  # type: ignore[arg-type]


def test_cents_refuses_a_negative_amount_and_signed_cents_accepts_it() -> None:
    with pytest.raises(MoneyError):
        cents(-1)
    assert signed_cents(-1) == -1
    assert cents(0) == 0


@pytest.mark.parametrize("bad", [-1, 10_000, 20_000])
def test_rates_of_100_percent_or_more_and_negative_rates_are_refused(bad: int) -> None:
    with pytest.raises(MoneyError):
        basis_points(bad)
    with pytest.raises(MoneyError):
        fee_for(Cents(100), BasisPoints(bad), Cents(0))
    with pytest.raises(MoneyError):
        gross_up(Cents(100), BasisPoints(bad), Cents(0))


def test_negative_fixed_fees_caps_and_totals_are_refused() -> None:
    with pytest.raises(MoneyError):
        fee_for(Cents(100), BasisPoints(100), Cents(-1))
    with pytest.raises(MoneyError):
        fee_for(Cents(100), BasisPoints(100), Cents(0), Cents(-1))
    with pytest.raises(MoneyError):
        fee_for(Cents(-100), BasisPoints(100), Cents(0))
    with pytest.raises(MoneyError):
        gross_up(Cents(-100), BasisPoints(100), Cents(0))
