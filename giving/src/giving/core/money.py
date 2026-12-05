# SPDX-License-Identifier: AGPL-3.0-or-later
"""Money as whole US cents, and the processor fee arithmetic.

Rules (decision D7, ENGINEERING-STANDARDS M1):

* Money is an ``int`` number of US cents. There are no floats and no decimals in this module,
  and a test (``tests/security/test_no_floats.py``) fails the build if one appears.
* Rates are basis points: 1 basis point is 0.01%, so 2.9% is ``BasisPoints(290)``.
* ``Cents`` is never negative. Amounts that can be negative (payouts, adjustments, payout
  lines) use ``SignedCents``.

The fee rule is Stripe's published one: the fee is the percentage of the total plus the fixed
fee, rounded to the nearest cent with halves rounded up ("if the fee is 0.025, Stripe will
round up to 0.03"). Some rates have a cap (US bank debits: 0.8% capped at $5.00); the cap
applies to the whole fee.
"""

from __future__ import annotations

from typing import NewType

from giving.core.errors import MoneyError

Cents = NewType("Cents", int)
"""A non-negative amount of US cents."""

SignedCents = NewType("SignedCents", int)
"""An amount of US cents that may be negative (refunds, disputes, negative payouts)."""

BasisPoints = NewType("BasisPoints", int)
"""A rate in hundredths of a percent: 10000 basis points is 100%."""

BASIS_POINTS_PER_WHOLE = 10_000
_HALF = BASIS_POINTS_PER_WHOLE // 2


def _require_int(value: object, name: str) -> int:
    # bool is a subclass of int; True must never be read as one cent.
    if isinstance(value, bool) or not isinstance(value, int):
        raise MoneyError(f"{name} must be an int, got {type(value).__name__}")
    return value


def cents(value: int) -> Cents:
    """Check that ``value`` is a non-negative ``int`` and return it as ``Cents``."""
    amount = _require_int(value, "amount")
    if amount < 0:
        raise MoneyError("amount must not be negative")
    return Cents(amount)


def signed_cents(value: int) -> SignedCents:
    """Check that ``value`` is an ``int`` and return it as ``SignedCents``."""
    return SignedCents(_require_int(value, "amount"))


def basis_points(value: int) -> BasisPoints:
    """Check that ``value`` is an ``int`` from 0 to 9999 and return it as ``BasisPoints``.

    A rate of 100% or more is refused: no fee can take the whole gift.
    """
    rate = _require_int(value, "rate")
    if not 0 <= rate < BASIS_POINTS_PER_WHOLE:
        raise MoneyError("rate must be from 0 to 9999 basis points")
    return BasisPoints(rate)


def _check_fee_inputs(pct: BasisPoints, fixed: Cents, cap: Cents | None) -> None:
    basis_points(pct)
    cents(fixed)
    if cap is not None:
        cents(cap)


def fee_for(total: Cents, pct: BasisPoints, fixed: Cents, cap: Cents | None = None) -> Cents:
    """The processor's fee on a charge of ``total`` cents.

    ``round_half_up(total * pct / 10000) + fixed``, then limited to ``cap`` if a cap is given.
    Integer arithmetic only. Examples, from ``PLAN.md`` part 3.2: a $10.00 gift costs 52 cents
    at 2.2% + 30 cents and 59 cents at 2.9% + 30 cents.
    """
    cents(total)
    _check_fee_inputs(pct, fixed, cap)
    percentage_part = (total * pct + _HALF) // BASIS_POINTS_PER_WHOLE
    fee = percentage_part + fixed
    if cap is not None and fee > cap:
        fee = cap
    return Cents(fee)


def net_of(total: Cents, pct: BasisPoints, fixed: Cents, cap: Cents | None = None) -> SignedCents:
    """What the church receives from a charge of ``total``: ``total - fee_for(total)``.

    Can be negative for a tiny total with a fixed fee, hence ``SignedCents``.
    """
    return SignedCents(total - fee_for(total, pct, fixed, cap))


def gross_up(net: Cents, pct: BasisPoints, fixed: Cents, cap: Cents | None = None) -> Cents:
    """The smallest total whose net (total minus ``fee_for(total)``) is at least ``net``.

    Used for "cover the fee": the giver pays ``gross_up(gift)`` and the church receives at
    least the intended gift. The extra, ``gross_up(gift) - gift``, is the smallest that does so:
    one cent less and the church would receive less than the gift.

    How: the net of a total never goes down as the total goes up (each extra cent adds one
    cent to the total and at most one cent to the fee, because the rate is below 100%), so a
    binary search between ``net`` and a total that is certainly enough finds the smallest.
    """
    cents(net)
    _check_fee_inputs(pct, fixed, cap)
    divisor = BASIS_POINTS_PER_WHOLE - pct
    # Uncapped, fee(T) <= T*pct/10000 + 1/2 + fixed, so this total is always enough.
    high = ((net + fixed + 1) * BASIS_POINTS_PER_WHOLE + divisor - 1) // divisor
    if cap is not None:
        # The fee is never more than the cap, so net + cap is always enough too.
        high = min(high, net + cap)
    low: int = net
    while low < high:
        middle = (low + high) // 2
        if middle - fee_for(Cents(middle), pct, fixed, cap) >= net:
            high = middle
        else:
            low = middle + 1
    return Cents(low)
