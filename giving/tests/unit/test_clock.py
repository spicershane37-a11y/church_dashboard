# SPDX-License-Identifier: AGPL-3.0-or-later
"""The clock: real time is UTC and aware; the fake clock only moves forward; local dates."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone

import pytest

from giving.core.clock import Clock, FakeClock, SystemClock, local_date, zone
from giving.core.errors import InvalidInput

START = datetime(2026, 12, 31, 23, 50, tzinfo=UTC)


def test_the_system_clock_gives_an_aware_utc_time() -> None:
    clock: Clock = SystemClock()
    now = clock.now()
    assert now.tzinfo is UTC
    assert now.year >= 2026


def test_the_fake_clock_stands_still_until_moved() -> None:
    clock = FakeClock(START)
    assert clock.now() == START
    assert clock.now() == START
    assert clock.advance(timedelta(minutes=15)) == START + timedelta(minutes=15)
    clock.set(START + timedelta(days=1))
    assert clock.now() == START + timedelta(days=1)


def test_the_fake_clock_converts_other_offsets_to_utc() -> None:
    eastern = timezone(timedelta(hours=-5))
    clock = FakeClock(datetime(2026, 12, 31, 18, 50, tzinfo=eastern))
    assert clock.now() == START
    assert clock.now().tzinfo is UTC


def test_the_fake_clock_refuses_to_go_backward() -> None:
    clock = FakeClock(START)
    with pytest.raises(InvalidInput):
        clock.advance(timedelta(seconds=-1))
    with pytest.raises(InvalidInput):
        clock.set(START - timedelta(seconds=1))


def test_naive_times_are_refused() -> None:
    naive = datetime(2026, 1, 1)  # noqa: DTZ001 - deliberately naive
    with pytest.raises(InvalidInput):
        FakeClock(naive)
    with pytest.raises(InvalidInput):
        local_date(naive, "America/New_York")


def test_a_gift_late_on_new_years_eve_is_dated_in_the_churchs_zone() -> None:
    # 04:50 UTC on 1 January is still 31 December in Florida.
    instant = datetime(2027, 1, 1, 4, 50, tzinfo=UTC)
    assert local_date(instant, "America/New_York") == date(2026, 12, 31)
    assert local_date(instant, "UTC") == date(2027, 1, 1)


@pytest.mark.parametrize("name", ["Not/AZone", "", "../etc/passwd"])
def test_unknown_time_zones_are_refused(name: str) -> None:
    with pytest.raises(InvalidInput):
        zone(name)
