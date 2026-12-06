# SPDX-License-Identifier: AGPL-3.0-or-later
"""Money on the page: the one helper that turns whole cents into words, and the one that reads
a typed amount back into whole cents (decision D7, M1). No float is ever made.

Every amount a page shows goes through ``money`` (the templates' ``money`` filter); every
amount a form sends goes through ``parse_amount``. Nothing else formats or parses money.
"""

from __future__ import annotations

import re
from typing import Final

from giving.core.errors import InvalidInput
from giving.core.money import BasisPoints, Cents

_TYPED: Final = re.compile(r"^\$?\s*([0-9]{1,3}(?:,[0-9]{3})+|[0-9]{1,9})(?:\.([0-9]{1,2}))?$")
"""``50``, ``50.5``, ``$1,250.00``: dollars with an optional dollar sign, thousands commas
(in groups of three) and at most two figures of cents."""


def money(cents: int) -> str:
    """``$1,234.05`` (or ``-$12.00``) from whole cents."""
    if isinstance(cents, bool) or not isinstance(cents, int):
        raise InvalidInput("an amount is a whole number of cents")
    sign = "-" if cents < 0 else ""
    whole = abs(cents)
    return f"{sign}${whole // 100:,}.{whole % 100:02d}"


_PERCENT: Final = re.compile(r"^([0-9]{1,2})(?:\.([0-9]{1,2}))?\s*%?$")


def parse_percent(typed: str) -> BasisPoints:
    """Basis points from a typed percentage: ``2.2`` or ``2.2%`` is 220."""
    match = _PERCENT.match(typed.strip())
    if match is None:
        raise InvalidInput("Please type the percentage as a number, for example 2.2.")
    return BasisPoints(int(match.group(1)) * 100 + int((match.group(2) or "").ljust(2, "0")))


def parse_amount(typed: str) -> Cents:
    """Whole cents from what a person typed, or ``InvalidInput`` with a plain message."""
    match = _TYPED.match(typed.strip())
    if match is None:
        raise InvalidInput("Please type the amount in dollars, for example 50 or 25.50.")
    dollars = int(match.group(1).replace(",", ""))
    figures = (match.group(2) or "").ljust(2, "0")
    return Cents(dollars * 100 + int(figures))
