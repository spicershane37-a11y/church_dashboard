# SPDX-License-Identifier: AGPL-3.0-or-later
"""Three simulated years (PLAN 6.4; BUILD.md P06): weekly, two-weekly, twice-monthly and
monthly gifts, every due gift exactly once. Includes the 29th, 30th and 31st, February in a
leap year (2028), the clock changes in March and November, and New Year's Eve, in the
church's time zone (America/New_York).

The run is started once a day at 04:30 UTC: 23:30 the evening before in winter, 00:30 in
summer. So when the clocks go forward in March one local day gets no run at all (its gifts
are charged the next day, once), and when they go back in November one local day is run
twice (nothing is charged twice). The expected dates come from a day-by-day definition
written here, not from the scheduler's own calendar.
"""

from __future__ import annotations

from calendar import monthrange
from datetime import UTC, date, datetime, timedelta

from giving.contracts.email import TemplateKind
from giving.contracts.ledger import Cadence
from giving.contracts.scheduler import MAX_DAYS_LATE
from giving.core.clock import local_date
from tests.integration.scheduler.harness import ZONE, World

FIRST_RUN = datetime(2027, 1, 1, 4, 30, tzinfo=UTC)  # local 2026-12-31 23:30
LAST_RUN = datetime(2030, 1, 1, 4, 30, tzinfo=UTC)  # local 2029-12-31 23:30
END = date(2029, 12, 31)

PLANS: list[tuple[str, Cadence, date, int | None, int | None, str]] = [
    ("weekly", Cadence.WEEKLY, date(2027, 1, 3), None, None, "card"),
    ("weekly from the clock change", Cadence.WEEKLY, date(2027, 3, 14), None, None, "card"),
    ("weekly by bank", Cadence.WEEKLY, date(2027, 1, 6), None, None, "bank"),
    ("two-weekly", Cadence.BIWEEKLY, date(2027, 1, 8), None, None, "card"),
    ("twice monthly 1 and 15", Cadence.SEMIMONTHLY, date(2027, 1, 1), 1, 15, "card"),
    ("twice monthly 30 and 31", Cadence.SEMIMONTHLY, date(2027, 1, 30), 30, 31, "bank"),
    ("monthly 29", Cadence.MONTHLY, date(2027, 1, 29), 29, None, "card"),
    ("monthly 30", Cadence.MONTHLY, date(2027, 1, 30), 30, None, "card"),
    ("monthly 31", Cadence.MONTHLY, date(2027, 1, 31), 31, None, "card"),
    ("monthly 1", Cadence.MONTHLY, date(2027, 1, 1), 1, None, "card"),
    ("monthly from New Year's Eve", Cadence.MONTHLY, date(2027, 12, 31), 31, None, "card"),
]


def is_due(cadence: Cadence, start: date, day_1: int | None, day_2: int | None, d: date) -> bool:
    if d < start:
        return False
    if d == start:
        return True
    last = monthrange(d.year, d.month)[1]
    if cadence is Cadence.WEEKLY:
        return (d - start).days % 7 == 0
    if cadence is Cadence.BIWEEKLY:
        return (d - start).days % 14 == 0
    days = {min(day_1 or 0, last)} | ({min(day_2, last)} if day_2 else set())
    return d.day in days


def expected(cadence: Cadence, start: date, day_1: int | None, day_2: int | None) -> list[date]:
    out, d = [], start
    while d <= END:
        if is_due(cadence, start, day_1, day_2, d):
            out.append(d)
        d += timedelta(days=1)
    return out


def test_three_years_of_every_cadence_each_due_gift_exactly_once(world: World) -> None:
    world.clock.set(FIRST_RUN)  # every start date is within a year of the set-up (review L4)
    sids = {
        name: world.schedule(
            cadence=cadence, start=start, day_1=d1, day_2=d2, kind=kind, amount=1000 + n
        )
        for n, (name, cadence, start, d1, d2, kind) in enumerate(PLANS)
    }
    run_dates: list[date] = []
    while world.clock.now() <= LAST_RUN:
        run_date = local_date(world.clock.now(), ZONE)
        run_dates.append(run_date)
        world.run(run_date)
        world.clock.advance(timedelta(days=1))

    # The clock changes really did skip and repeat a local day.
    assert date(2027, 3, 14) not in run_dates
    assert run_dates.count(date(2027, 11, 7)) == 2
    assert run_dates[-1] == END

    total = 0
    for n, (name, cadence, start, d1, d2, _) in enumerate(PLANS):
        want = expected(cadence, start, d1, d2)
        got = world.gifts(sids[name])
        assert [g[0] for g in got] == want, name
        assert {g[1] for g in got} == {"succeeded"}, name
        total += len(want)
        # Each was charged on its day, or late by a day when the clocks skipped it.
        for due, started in world.rows(
            "select g.due_date, a.started_at from gifts g join gift_attempts a"
            " on a.gift_id = g.id where g.schedule_id = %s",
            sids[name],
        ):
            assert 0 <= (local_date(started, ZONE) - due).days <= min(1, MAX_DAYS_LATE), name
        assert {p.request.amount_cents for p in world.provider.payments
                if p.request.reference in {str(g) for g in world.gift_ids(sids[name])}} == {
            1000 + n
        }, name  # fmt: skip
    assert len(world.provider.payments) == total
    world.assert_never_charged_twice()
    # Nothing was skipped and nothing went wrong, so no giver or officer was told anything
    # but receipts and confirmations (decisions 3, 35; R1).
    assert world.outbox.of(TemplateKind.GIFT_SKIPPED) == []
    assert world.outbox.alerts() == []
    assert len(world.outbox.of(TemplateKind.GIFT_RECEIPT)) == total
    # Spot checks a reader can verify by hand.
    assert date(2028, 2, 29) in [g[0] for g in world.gifts(sids["monthly 29"])]
    assert date(2027, 2, 28) in [g[0] for g in world.gifts(sids["monthly 31"])]
    assert [g[0] for g in world.gifts(sids["twice monthly 30 and 31"])
            if g[0].month == 2 and g[0].year == 2028] == [date(2028, 2, 29)]  # fmt: skip
