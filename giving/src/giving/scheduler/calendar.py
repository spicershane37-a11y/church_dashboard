# SPDX-License-Identifier: AGPL-3.0-or-later
"""The calendar rule of a recurring gift (``contracts.scheduler.DueDates``; PLAN 4.2).

Dates only. "Today" is worked out once, in the church's time zone, with
``core.clock.local_date(clock.now(), zone)``; everything here works on plain dates, so clock
changes (March and November) cannot move a due date or make one happen twice.

* weekly: ``start_date`` and every 7 days after it (the anchor weekday is the start date's).
* biweekly: ``start_date`` and every 14 days after it.
* monthly: the anchor day of every month; a day past a month's end (the 29th, 30th or 31st)
  falls on that month's last day.
* semimonthly: the two anchor days of every month, each moved to the month's last day when
  past its end. When both land on the same last day (30 and 31 in February) that month has
  one due date, not two: a schedule can never have two gifts on one date.

``start_date`` is always the first due date. It must be one of the rule's dates
(``check_start_on_rule``, review L3), counting a day past a month's end as that month's last
day (a monthly gift on the 31st may start on February 28).
"""

from __future__ import annotations

from calendar import monthrange
from collections.abc import Iterator
from datetime import date, timedelta
from typing import TYPE_CHECKING

from giving.contracts.ledger import Cadence
from giving.core.errors import InvalidInput

if TYPE_CHECKING:
    from giving.contracts.scheduler import DueDates

_STEP_DAYS = {Cadence.WEEKLY: 7, Cadence.BIWEEKLY: 14}


def check_anchors(
    cadence: Cadence,
    *,
    start_date: date,
    anchor_weekday: int | None,
    anchor_day_1: int | None,
    anchor_day_2: int | None,
) -> None:
    """Refuse anchors that do not fit the cadence (the database checks the same)."""
    if cadence in _STEP_DAYS:
        if (
            anchor_weekday != start_date.isoweekday()
            or anchor_day_1 is not None
            or anchor_day_2 is not None
        ):
            raise InvalidInput("a weekly or biweekly schedule's anchor is its start weekday")
        return
    if anchor_weekday is not None or anchor_day_1 is None or not 1 <= anchor_day_1 <= 31:
        raise InvalidInput("a monthly or semimonthly schedule needs a day of the month")
    if cadence is Cadence.MONTHLY:
        if anchor_day_2 is not None:
            raise InvalidInput("a monthly schedule has one day of the month")
        return
    if anchor_day_2 is None or not anchor_day_1 < anchor_day_2 <= 31:
        raise InvalidInput("a semimonthly schedule has two days of the month, first < second")


def check_start_on_rule(
    cadence: Cadence,
    *,
    start_date: date,
    anchor_day_1: int | None,
    anchor_day_2: int | None,
) -> None:
    """Refuse a monthly or twice-monthly start date that is not one of the rule's own dates
    (review L3: monthly on the 15th starting the 14th would charge the 14th and the 15th).
    A day past the month's end counts on the last day (the 31st's rule starts on February 28
    in a year without a February 29). Weekly and two-weekly anchors are the start's weekday,
    which ``check_anchors`` already holds."""
    if cadence in _STEP_DAYS:
        return
    days = tuple(day for day in (anchor_day_1, anchor_day_2) if day is not None)
    if start_date not in _month_days(start_date.year, start_date.month, days):
        raise InvalidInput("a schedule starts on one of its own due dates")


def _month_days(year: int, month: int, anchors: tuple[int, ...]) -> list[date]:
    last = monthrange(year, month)[1]
    return sorted({date(year, month, min(day, last)) for day in anchors})


def _next_month(year: int, month: int) -> tuple[int, int]:
    return (year + 1, 1) if month == 12 else (year, month + 1)


def next_due_date(
    cadence: Cadence,
    *,
    start_date: date,
    anchor_weekday: int | None,
    anchor_day_1: int | None,
    anchor_day_2: int | None,
    after: date,
) -> date:
    """The first due date strictly after ``after``, or ``start_date`` if that is later."""
    check_anchors(
        cadence,
        start_date=start_date,
        anchor_weekday=anchor_weekday,
        anchor_day_1=anchor_day_1,
        anchor_day_2=anchor_day_2,
    )
    if after < start_date:
        return start_date
    step = _STEP_DAYS.get(cadence)
    if step is not None:
        periods = (after - start_date).days // step + 1
        return start_date + timedelta(days=step * periods)
    anchors = (anchor_day_1,) if cadence is Cadence.MONTHLY else (anchor_day_1, anchor_day_2)
    days = tuple(day for day in anchors if day is not None)
    year, month = after.year, after.month
    for candidate in _month_days(year, month, days):
        if candidate > after:
            return candidate
    year, month = _next_month(year, month)
    return _month_days(year, month, days)[0]


def next_period_starts(cadence: Cadence, charged: date) -> date:
    """The first day a charge may fall on after a charge due on ``charged``, when a giver
    moves the gift's day (fix-round-3 item 2): never two charges in one giving period.
    Monthly and twice a month: the 1st of the next calendar month (a twice-monthly gift moved
    may skip its other date that month: never two charges too close). Weekly and every two
    weeks: one full period after ``charged`` (7 or 14 days)."""
    step = _STEP_DAYS.get(cadence)
    if step is not None:
        return charged + timedelta(days=step)
    year, month = _next_month(charged.year, charged.month)
    return date(year, month, 1)


def first_on_rule(
    cadence: Cadence,
    *,
    anchor_weekday: int | None,
    anchor_day_1: int | None,
    anchor_day_2: int | None,
    on_or_after: date,
) -> date:
    """The first day on or after ``on_or_after`` that the rule falls on: the anchor weekday
    for weekly and every two weeks (the first date then sets the two-week rhythm), the
    anchor day (or days) of the month otherwise, moved to a short month's last day. This is
    the start date of a schedule whose days change (fix-round-3 item 2)."""
    step = _STEP_DAYS.get(cadence)
    if step is not None:
        if anchor_weekday is None or not 1 <= anchor_weekday <= 7:
            raise InvalidInput("a weekly or biweekly schedule's anchor is a weekday")
        ahead = (anchor_weekday - on_or_after.isoweekday()) % 7
        return on_or_after + timedelta(days=ahead)
    after = on_or_after - timedelta(days=1)
    return next_due_date(
        cadence,
        start_date=after,
        anchor_weekday=None,
        anchor_day_1=anchor_day_1,
        anchor_day_2=anchor_day_2,
        after=after,
    )


def due_dates(
    cadence: Cadence,
    *,
    start_date: date,
    anchor_weekday: int | None,
    anchor_day_1: int | None,
    anchor_day_2: int | None,
    first_after: date,
    through: date,
) -> Iterator[date]:
    """Every due date ``d`` with ``first_after < d <= through``, in order."""
    current = first_after
    while True:
        current = next_due_date(
            cadence,
            start_date=start_date,
            anchor_weekday=anchor_weekday,
            anchor_day_1=anchor_day_1,
            anchor_day_2=anchor_day_2,
            after=current,
        )
        if current > through:
            return
        yield current


if TYPE_CHECKING:
    _conforms: DueDates = next_due_date
