# SPDX-License-Identifier: AGPL-3.0-or-later
"""The calendar rule on hand-picked dates (PLAN 4.2 and 6.4)."""

from __future__ import annotations

from datetime import date

import pytest

from giving.contracts.ledger import Cadence
from giving.core.errors import InvalidInput
from giving.scheduler.calendar import check_anchors, due_dates, next_due_date


def _monthly(day: int, start: date, after: date) -> date:
    return next_due_date(
        Cadence.MONTHLY,
        start_date=start,
        anchor_weekday=None,
        anchor_day_1=day,
        anchor_day_2=None,
        after=after,
    )


def _list(cadence: Cadence, start: date, through: date, **anchors: int | None) -> list[date]:
    values: dict[str, int | None] = {
        "anchor_weekday": None,
        "anchor_day_1": None,
        "anchor_day_2": None,
    }
    values.update(anchors)
    return list(
        due_dates(
            cadence,
            start_date=start,
            first_after=date(1999, 1, 1),
            through=through,
            **values,
        )
    )


def test_the_31st_falls_on_the_last_day_of_shorter_months() -> None:
    got = _list(Cadence.MONTHLY, date(2027, 1, 31), date(2028, 4, 30), anchor_day_1=31)
    assert got == [
        date(2027, 1, 31), date(2027, 2, 28), date(2027, 3, 31), date(2027, 4, 30),
        date(2027, 5, 31), date(2027, 6, 30), date(2027, 7, 31), date(2027, 8, 31),
        date(2027, 9, 30), date(2027, 10, 31), date(2027, 11, 30), date(2027, 12, 31),
        date(2028, 1, 31), date(2028, 2, 29), date(2028, 3, 31), date(2028, 4, 30),
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("day", "february"),
    [(29, date(2027, 2, 28)), (30, date(2027, 2, 28)), (29, date(2028, 2, 29))],
)
def test_the_29th_and_30th_in_february(day: int, february: date) -> None:
    start = date(february.year, 1, day)
    assert _monthly(day, start, start) == february
    # And it goes back to the anchor day afterwards, not the clamped day.
    assert _monthly(day, start, february) == date(february.year, 3, day)


def test_start_date_is_the_first_due_date_even_off_the_rule() -> None:
    start = date(2027, 2, 28)
    assert _monthly(31, start, date(2027, 2, 1)) == start
    assert _monthly(31, start, start) == date(2027, 3, 31)


def test_semimonthly_takes_both_days_and_merges_them_when_they_land_together() -> None:
    got = _list(
        Cadence.SEMIMONTHLY, date(2028, 1, 30), date(2028, 3, 31), anchor_day_1=30, anchor_day_2=31
    )
    assert got == [
        date(2028, 1, 30), date(2028, 1, 31), date(2028, 2, 29), date(2028, 3, 30),
        date(2028, 3, 31),
    ]  # fmt: skip
    got = _list(
        Cadence.SEMIMONTHLY, date(2027, 1, 1), date(2027, 2, 28), anchor_day_1=1, anchor_day_2=15
    )
    assert got == [date(2027, 1, 1), date(2027, 1, 15), date(2027, 2, 1), date(2027, 2, 15)]


def test_weekly_and_biweekly_step_from_the_start_date_across_the_year_end() -> None:
    start = date(2027, 12, 24)  # a Friday
    weekly = _list(Cadence.WEEKLY, start, date(2028, 1, 14), anchor_weekday=5)
    assert weekly == [date(2027, 12, 24), date(2027, 12, 31), date(2028, 1, 7), date(2028, 1, 14)]
    biweekly = _list(Cadence.BIWEEKLY, start, date(2028, 1, 21), anchor_weekday=5)
    assert biweekly == [date(2027, 12, 24), date(2028, 1, 7), date(2028, 1, 21)]


def test_december_rolls_into_january() -> None:
    assert _monthly(15, date(2027, 1, 15), date(2027, 12, 15)) == date(2028, 1, 15)
    assert _monthly(15, date(2027, 1, 15), date(2027, 12, 31)) == date(2028, 1, 15)


@pytest.mark.parametrize(
    ("cadence", "anchors"),
    [
        (Cadence.WEEKLY, {"anchor_weekday": 2}),  # start is a Friday
        (Cadence.WEEKLY, {"anchor_weekday": 5, "anchor_day_1": 1}),
        (Cadence.BIWEEKLY, {"anchor_weekday": 5, "anchor_day_2": 1}),
        (Cadence.MONTHLY, {}),
        (Cadence.MONTHLY, {"anchor_day_1": 0}),
        (Cadence.MONTHLY, {"anchor_day_1": 32}),
        (Cadence.MONTHLY, {"anchor_day_1": 1, "anchor_weekday": 5}),
        (Cadence.MONTHLY, {"anchor_day_1": 1, "anchor_day_2": 15}),
        (Cadence.SEMIMONTHLY, {"anchor_day_1": 15}),
        (Cadence.SEMIMONTHLY, {"anchor_day_1": 15, "anchor_day_2": 15}),
        (Cadence.SEMIMONTHLY, {"anchor_day_1": 15, "anchor_day_2": 1}),
        (Cadence.SEMIMONTHLY, {"anchor_day_1": 1, "anchor_day_2": 32}),
    ],
)
def test_anchors_that_do_not_fit_the_cadence_are_refused(
    cadence: Cadence, anchors: dict[str, int]
) -> None:
    values: dict[str, int | None] = {
        "anchor_weekday": None,
        "anchor_day_1": None,
        "anchor_day_2": None,
    }
    values.update(anchors)
    with pytest.raises(InvalidInput):
        check_anchors(cadence, start_date=date(2027, 12, 24), **values)
    with pytest.raises(InvalidInput):
        next_due_date(cadence, start_date=date(2027, 12, 24), after=date(2028, 1, 1), **values)
