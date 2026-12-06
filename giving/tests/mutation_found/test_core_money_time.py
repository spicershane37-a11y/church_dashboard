# SPDX-License-Identifier: AGPL-3.0-or-later
"""R1 mutation review, core money and time helpers (docs/build-notes/hardening/R1-mutation.md).

Each test fails on a mutant that every earlier test let live."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, tzinfo

import pytest

from giving.core.clock import FakeClock
from giving.core.errors import InvalidInput
from giving.core.money import basis_points

START = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


class _NoOffset(tzinfo):
    """A zone that names itself but cannot say its offset: such a time is not aware
    (Python's own rule), though its ``tzinfo`` is set."""

    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        return None

    def dst(self, dt: datetime | None) -> timedelta | None:
        return None

    def tzname(self, dt: datetime | None) -> str | None:
        return "FAKE"


def test_basis_points_returns_the_checked_rate() -> None:
    # mutant core/money.py:65 "return None"
    assert basis_points(290) == 290
    assert basis_points(0) == 0


def test_a_time_whose_zone_has_no_offset_is_refused() -> None:
    # mutant core/clock.py:37 "or -> and": tzinfo set but utcoffset() None
    odd = datetime(2026, 12, 1, 12, 0, tzinfo=_NoOffset())
    with pytest.raises(InvalidInput):
        FakeClock(odd)
    clock = FakeClock(START)
    with pytest.raises(InvalidInput):
        clock.set(odd)


def test_the_fake_clock_may_stand_still() -> None:
    # mutants core/clock.py:53 "< -> <=" and :61 "< -> <=": moving by nothing is allowed
    clock = FakeClock(START)
    assert clock.advance(timedelta(0)) == START
    clock.set(START)
    assert clock.now() == START
    with pytest.raises(InvalidInput):
        clock.advance(timedelta(microseconds=-1))
    with pytest.raises(InvalidInput):
        clock.set(START - timedelta(microseconds=1))
