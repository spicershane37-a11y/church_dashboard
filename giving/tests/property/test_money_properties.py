# SPDX-License-Identifier: AGPL-3.0-or-later
"""Properties of the fee arithmetic over all amounts and rates (BUILD.md Phase 0 tests)."""

from __future__ import annotations

from fractions import Fraction

from hypothesis import given
from hypothesis import strategies as st

from giving.core.money import BasisPoints, Cents, fee_for, gross_up

amounts = st.integers(min_value=0, max_value=10**11)  # up to a billion dollars
rates = st.integers(min_value=0, max_value=9999)
fixed_fees = st.integers(min_value=0, max_value=10_000)
caps = st.none() | st.integers(min_value=0, max_value=100_000)


@given(amounts, rates, fixed_fees, caps)
def test_the_church_nets_at_least_the_intended_gift_and_one_cent_less_would_not(
    net: int, pct: int, fixed: int, cap: int | None
) -> None:
    p, f = BasisPoints(pct), Cents(fixed)
    c = None if cap is None else Cents(cap)
    total = gross_up(Cents(net), p, f, c)
    assert total >= net
    assert total - fee_for(total, p, f, c) >= net
    if total > net:
        smaller = Cents(total - 1)
        assert smaller - fee_for(smaller, p, f, c) < net


@given(amounts, rates, fixed_fees, caps)
def test_the_fee_is_the_exact_fee_rounded_half_up_then_capped(
    total: int, pct: int, fixed: int, cap: int | None
) -> None:
    exact = Fraction(total * pct, 10_000) + fixed
    fee = fee_for(Cents(total), BasisPoints(pct), Cents(fixed), None if cap is None else Cents(cap))
    rounded = int(exact) if exact - int(exact) < Fraction(1, 2) else int(exact) + 1
    expected = rounded if cap is None else min(rounded, cap)
    assert fee == expected


@given(amounts, rates, fixed_fees, caps)
def test_one_more_cent_of_total_never_lowers_what_the_church_receives(
    total: int, pct: int, fixed: int, cap: int | None
) -> None:
    p, f = BasisPoints(pct), Cents(fixed)
    c = None if cap is None else Cents(cap)
    now = total - fee_for(Cents(total), p, f, c)
    after = total + 1 - fee_for(Cents(total + 1), p, f, c)
    assert after >= now


@given(st.integers(min_value=0, max_value=10**9), rates, fixed_fees)
def test_the_extra_is_never_more_than_a_cent_above_the_plan_formula(
    net: int, pct: int, fixed: int
) -> None:
    # PLAN.md 4.3: (gift + fixed) / (1 - rate), rounded up to the cent. Ours is never above it.
    formula = -((-(net + fixed) * 10_000) // (10_000 - pct))
    assert gross_up(Cents(net), BasisPoints(pct), Cents(fixed)) <= formula + 1
