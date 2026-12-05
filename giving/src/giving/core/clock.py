# SPDX-License-Identifier: AGPL-3.0-or-later
"""The one place that reads the system time (decision D8, ENGINEERING-STANDARDS M8).

Every other module takes a ``Clock`` and calls ``clock.now()``. Tests pass a ``FakeClock``
and move it forward. A test (``tests/security/test_clock_discipline.py``) and a ruff rule fail
the build if any other file under ``src/`` reads the system time.

Instants are always aware ``datetime`` values in UTC. "Which day" and "which year" are
always worked out in the church's own time zone with ``local_date``.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from giving.core.errors import InvalidInput


class Clock(Protocol):
    """Something that says what time it is."""

    def now(self) -> datetime:
        """The current instant: an aware ``datetime`` in UTC."""
        ...


class SystemClock:
    """The real clock. Used only by the program's entry points, which pass it inward."""

    def now(self) -> datetime:
        return datetime.now(UTC)


def _require_aware(instant: datetime) -> datetime:
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise InvalidInput("a naive datetime was given; instants must be timezone-aware")
    return instant.astimezone(UTC)


class FakeClock:
    """A clock for tests. It stands still until moved."""

    def __init__(self, start: datetime) -> None:
        self._now = _require_aware(start)

    def now(self) -> datetime:
        return self._now

    def advance(self, delta: timedelta) -> datetime:
        """Move forward by ``delta`` (never backward) and return the new time."""
        if delta < timedelta(0):
            raise InvalidInput("a FakeClock only moves forward")
        self._now = self._now + delta
        return self._now

    def set(self, instant: datetime) -> None:
        """Jump to ``instant``, which must not be earlier than the current time."""
        target = _require_aware(instant)
        if target < self._now:
            raise InvalidInput("a FakeClock only moves forward")
        self._now = target


def zone(name: str) -> ZoneInfo:
    """The IANA time zone ``name`` (for example ``America/New_York``), or ``InvalidInput``."""
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise InvalidInput("unknown time zone") from exc


def local_date(instant: datetime, zone_name: str) -> date:
    """The calendar date of ``instant`` in the church's time zone ``zone_name``."""
    return _require_aware(instant).astimezone(zone(zone_name)).date()
