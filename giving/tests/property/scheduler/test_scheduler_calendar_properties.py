# SPDX-License-Identifier: AGPL-3.0-or-later
"""The calendar rule over generated dates: it agrees with a day-by-day definition of "due"
written independently, so no due date is ever skipped or made twice (PLAN 6.4)."""

from __future__ import annotations

from calendar import monthrange
from datetime import date, timedelta

from hypothesis import given
from hypothesis import strategies as st

from giving.contracts.ledger import Cadence
from giving.scheduler.calendar import due_dates, next_due_date

DATES = st.dates(min_value=date(2020, 1, 1), max_value=date(2040, 12, 31))


@st.composite
def schedules(draw: st.DrawFn) -> dict[str, object]:
    cadence = draw(st.sampled_from(list(Cadence)))
    start = draw(DATES)
    anchors: dict[str, object] = dict.fromkeys(("anchor_weekday", "anchor_day_1", "anchor_day_2"))
    if cadence in {Cadence.WEEKLY, Cadence.BIWEEKLY}:
        anchors["anchor_weekday"] = start.isoweekday()
    elif cadence is Cadence.MONTHLY:
        anchors["anchor_day_1"] = draw(st.integers(1, 31))
    else:
        first = draw(st.integers(1, 30))
        anchors["anchor_day_1"] = first
        anchors["anchor_day_2"] = draw(st.integers(first + 1, 31))
    return {"cadence": cadence, "start_date": start, **anchors}


def is_due(s: dict[str, object], day: date) -> bool:
    """The definition, one day at a time."""
    start = s["start_date"]
    assert isinstance(start, date)
    if day < start:
        return False
    if day == start:
        return True
    last = monthrange(day.year, day.month)[1]
    match s["cadence"]:
        case Cadence.WEEKLY:
            return (day - start).days % 7 == 0
        case Cadence.BIWEEKLY:
            return (day - start).days % 14 == 0
        case Cadence.MONTHLY:
            return day.day == min(int(str(s["anchor_day_1"])), last)
        case _:
            return day.day in {
                min(int(str(s["anchor_day_1"])), last),
                min(int(str(s["anchor_day_2"])), last),
            }


@given(schedules(), DATES)
def test_the_next_due_date_is_the_first_due_day_after(s: dict[str, object], after: date) -> None:
    got = next_due_date(after=after, **s)  # type: ignore[arg-type]
    assert got > after or got == s["start_date"]
    assert is_due(s, got)
    day = after + timedelta(days=1)
    while day < got:
        assert not is_due(s, day), f"{day} was skipped"
        day += timedelta(days=1)


@given(schedules(), st.integers(0, 400))
def test_listing_due_dates_gives_each_due_day_once(s: dict[str, object], length: int) -> None:
    start = s["start_date"]
    assert isinstance(start, date)
    first_after = start - timedelta(days=3)
    through = start + timedelta(days=length)
    got = list(due_dates(first_after=first_after, through=through, **s))  # type: ignore[arg-type]
    expected = [
        first_after + timedelta(days=n)
        for n in range(1, (through - first_after).days + 1)
        if is_due(s, first_after + timedelta(days=n))
    ]
    assert got == expected
    assert len(got) == len(set(got))
