# SPDX-License-Identifier: AGPL-3.0-or-later
"""Repeating gifts over weeks and months (I2 item 2): the real job runner run hour by hour
and day by day with the clock moved forward, against the processor's own record.

Each simulation ends with ``World.assert_money_agrees`` and ``one_charge_per_date``: never two
payments that took money for one schedule and due date, whatever failed, timed out, was held,
was switched off, fell on a month end or a leap day, or was dated by a processor whose clock
runs ahead of or behind ours.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest

from giving.contracts.fake_provider import ChargeScript, EventOrder, Scenario
from giving.contracts.provider import FailureCode, MethodKind, PaymentStatus
from tests.e2e.support import MONEY_TAKEN, World, make_world
from tests.fixtures.real_stack import RealStack

pytestmark = pytest.mark.db

NOON = 17  # 17:00 UTC: midday in New York, winter and summer


def at(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, NOON, tzinfo=UTC)


def world_on(stack: RealStack, day: date) -> World:
    stack.clock.set(at(day))
    return make_world(stack)


def monthly(world: World, start: date, kind: MethodKind = MethodKind.CARD, n: int = 1) -> str:
    """A monthly gift starting on ``start``: a set-up page if it starts later, the first gift
    on the page if today."""
    ref = world.start(n, frequency="monthly", method=kind.value, start=start.isoformat())
    world.pay(ref, kind, ChargeScript())
    world.come_back(world.schedule_reference(ref), ref)
    world.deliver()
    world.confirm_from_receipt(schedule_id=world.schedule_of(ref))  # R3 F6: theirs
    return world.schedule_of(ref)


def run_days(world: World, days: int, *, hours: tuple[int, ...] = (0, 6)) -> None:
    """``days`` days of the runner: each day, at each of ``hours`` hours after midday, every
    hourly job, the processor's due steps and their events (each delivered twice)."""
    for _ in range(days):
        start = world.now()
        for hour in hours:
            world.stack.clock.set(start + timedelta(hours=hour))
            world.fake().advance()
            world.hourly()
            world.deliver(EventOrder.EACH_TWICE)
        world.stack.clock.set(start + timedelta(days=1))


def gifts_of(world: World, schedule_id: str) -> list[tuple[str, str, int]]:
    rows = world.rows(
        "select due_date, status, (select count(*) from gift_attempts a where a.gift_id = g.id)"
        " from gifts g where schedule_id = %s order by due_date",
        schedule_id,
    )
    return [(d.isoformat(), str(s), int(n)) for d, s, n in rows]


def one_charge_per_date(world: World) -> None:
    facts = world.assert_money_agrees()
    unmatched = {u[0] for u in facts.unmatched}
    by_gift = Counter(p.reference for p in facts.taken() if p.ref not in unmatched)
    assert all(n == 1 for n in by_gift.values()), by_gift


def attempt_days(world: World, schedule_id: str, due: str) -> list[str]:
    rows = world.rows(
        "select a.started_at from gift_attempts a join gifts g on g.id = a.gift_id"
        " where g.schedule_id = %s and g.due_date = %s order by a.attempt_no",
        schedule_id,
        date.fromisoformat(due),
    )
    return [r[0].astimezone(UTC).date().isoformat() for r in rows]


@dataclass
class SkewedClock:
    """The processor's clock: ours plus ``offset``."""

    base: Any
    offset: timedelta

    def now(self) -> datetime:
        now: datetime = self.base.now() + self.offset
        return now


# --- Month ends and the leap day ---------------------------------------------------------------


@pytest.mark.long
def test_a_gift_on_the_31st_falls_on_each_months_last_day_and_the_leap_day(
    real_stack: RealStack,
) -> None:
    world = world_on(real_stack, date(2028, 1, 30))
    schedule_id = monthly(world, date(2028, 1, 31))
    assert gifts_of(world, schedule_id) == []  # a set-up page takes no money
    run_days(world, 95)
    assert [g[0] for g in gifts_of(world, schedule_id)] == [
        "2028-01-31",
        "2028-02-29",
        "2028-03-31",
        "2028-04-30",
    ]
    assert all(g[1:] == ("succeeded", 1) for g in gifts_of(world, schedule_id))
    one_charge_per_date(world)


@pytest.mark.long
def test_a_gift_on_the_29th_in_a_year_without_a_leap_day(real_stack: RealStack) -> None:
    world = world_on(real_stack, date(2027, 1, 28))
    schedule_id = monthly(world, date(2027, 1, 29), MethodKind.BANK)
    run_days(world, 64)
    assert [g[0] for g in gifts_of(world, schedule_id)] == [
        "2027-01-29",
        "2027-02-28",
        "2027-03-29",
    ]
    one_charge_per_date(world)


# --- A failed charge and its retries to the cap -----------------------------------------------


@pytest.mark.long
def test_a_declined_card_is_retried_on_days_1_4_9_and_then_stops_before_day_10(
    real_stack: RealStack,
) -> None:
    world = world_on(real_stack, date(2027, 3, 1))
    schedule_id = monthly(world, date(2027, 3, 1))
    decline = ChargeScript(scenario=Scenario.DECLINE, failure_code=FailureCode.INSUFFICIENT_FUNDS)
    world.fake().script_charges(*[decline] * 10)
    world.stack.clock.set(at(date(2027, 3, 31)))
    run_days(world, 16)
    world.fake()._scripts.clear()  # the card works again: the next month is charged
    assert attempt_days(world, schedule_id, "2027-04-01") == [
        "2027-04-01",
        "2027-04-02",
        "2027-04-05",
        "2027-04-10",
    ]
    april = [g for g in gifts_of(world, schedule_id) if g[0] == "2027-04-01"]
    assert april[0][1] in {"failed", "cancelled"}
    ((next_try,),) = world.rows(
        "select next_attempt_on from gifts where schedule_id = %s and due_date = '2027-04-01'",
        schedule_id,
    )
    assert next_try is None  # nothing more is planned
    run_days(world, 20)
    assert [g[0] for g in gifts_of(world, schedule_id)][-1] == "2027-05-01"
    assert gifts_of(world, schedule_id)[-1][1] == "succeeded"
    one_charge_per_date(world)
    world.jobs("outbox")
    sent = world.stack.sent.getvalue()
    assert sent.count("gift_failed") >= 1 or "did not go through" in sent


# --- A timed-out charge: never charged again by itself -----------------------------------------


@pytest.mark.long
@pytest.mark.parametrize(
    "scenario", [Scenario.TIMEOUT_AFTER_CHARGE, Scenario.TIMEOUT_NO_CHARGE, Scenario.SLOW_ANSWER]
)
def test_a_charge_whose_answer_was_lost_is_charged_at_most_once(
    real_stack: RealStack, scenario: Scenario
) -> None:
    world = world_on(real_stack, date(2027, 6, 1))
    schedule_id = monthly(world, date(2027, 6, 1))
    world.stack.clock.set(at(date(2027, 6, 30)))
    world.fake().script_charges(ChargeScript(scenario=scenario, delay=timedelta(hours=3)))
    run_days(world, 4, hours=tuple(range(0, 24, 2)))
    july = [g for g in gifts_of(world, schedule_id) if g[0] == "2027-07-01"]
    assert len(july) == 1
    one_charge_per_date(world)
    taken = [p for p in world.fake()._payments.values() if p.status in MONEY_TAKEN]
    assert len(taken) == 2  # June on the page and July once


@pytest.mark.long
def test_a_lost_answer_never_found_is_failed_and_never_retried(real_stack: RealStack) -> None:
    """Decision 2: replayed for 20 hours with the same key, then looked up; not found, the
    gift fails for good, is never charged again by itself, and the next month goes on."""
    world = world_on(real_stack, date(2027, 6, 1))
    schedule_id = monthly(world, date(2027, 6, 1))
    world.stack.clock.set(at(date(2027, 6, 30)))
    world.fake().script_charges(
        ChargeScript(scenario=Scenario.TIMEOUT_NO_CHARGE),
        *[ChargeScript(scenario=Scenario.UNAVAILABLE)] * 200,
    )
    run_days(world, 4, hours=tuple(range(0, 24, 1)))
    world.fake()._scripts.clear()
    run_days(world, 34)
    july = [g for g in gifts_of(world, schedule_id) if g[0] == "2027-07-01"]
    assert july[0][1] == "failed", july
    assert attempt_days(world, schedule_id, "2027-07-01") == ["2027-07-01"]
    assert gifts_of(world, schedule_id)[-1][:2] == ("2027-08-01", "succeeded")
    one_charge_per_date(world)


# --- A charge that needs the giver: held, not retried ------------------------------------------


@pytest.mark.long
def test_a_charge_needing_the_giver_is_held_then_recorded_once_when_confirmed(
    real_stack: RealStack,
) -> None:
    world = world_on(real_stack, date(2027, 9, 1))
    schedule_id = monthly(world, date(2027, 9, 1))
    world.stack.clock.set(at(date(2027, 9, 30)))
    world.fake().script_charges(ChargeScript(scenario=Scenario.REQUIRES_ACTION))
    run_days(world, 3)
    october = [g for g in gifts_of(world, schedule_id) if g[0] == "2027-10-01"]
    assert [g[2] for g in october] == [1], october  # one attempt, not retried
    held = [p for p in world.fake()._payments.values() if p.status is PaymentStatus.REQUIRES_ACTION]
    assert len(held) == 1
    world.fake().confirm_later(held[0].ref)  # the giver finishes the step from the email
    run_days(world, 2)
    assert next(g for g in gifts_of(world, schedule_id) if g[0] == "2027-10-01")[1] == "succeeded"
    one_charge_per_date(world)


# --- Switched off, and missed runs -----------------------------------------------------------


@pytest.mark.long
def test_a_day_switched_off_is_skipped_and_never_caught_up(real_stack: RealStack) -> None:
    world = world_on(real_stack, date(2027, 10, 1))
    schedule_id = monthly(world, date(2027, 10, 1))
    world.stack.clock.set(at(date(2027, 10, 31)))
    church = world.site.church
    with world.site.tx() as conn:
        world.stack.church_admin.set_church_switches(
            conn, church.officer_principal(), at=world.now(), giving_enabled=False
        )
    run_days(world, 2)  # 1 November passes switched off
    with world.site.tx() as conn:
        world.stack.church_admin.set_church_switches(
            conn, church.officer_principal(), at=world.now(), giving_enabled=True
        )
    run_days(world, 5)
    november = [g for g in gifts_of(world, schedule_id) if g[0] == "2027-11-01"]
    assert all(g[1] != "succeeded" for g in november), november
    assert len(world.assert_money_agrees().taken()) == 1
    run_days(world, 28)
    assert gifts_of(world, schedule_id)[-1][:2] == ("2027-12-01", "succeeded")
    one_charge_per_date(world)


@pytest.mark.parametrize(("missed", "charged"), [(2, True), (5, False)])
def test_a_run_missed_for_days_is_charged_late_only_within_three_days(
    real_stack: RealStack, missed: int, charged: bool
) -> None:
    world = world_on(real_stack, date(2027, 2, 1))
    schedule_id = monthly(world, date(2027, 2, 1))
    world.stack.clock.set(at(date(2027, 3, 1) + timedelta(days=missed)))  # the runner was down
    run_days(world, 2)
    march = [g for g in gifts_of(world, schedule_id) if g[0] == "2027-03-01"]
    assert bool(march and march[0][1] == "succeeded") == charged, march
    one_charge_per_date(world)


# --- Two clocks ------------------------------------------------------------------------------


@pytest.mark.long
@pytest.mark.parametrize("skew", [timedelta(hours=-7), timedelta(hours=7), timedelta(hours=30)])
def test_a_processor_clock_ahead_or_behind_ours_never_makes_a_second_charge(
    real_stack: RealStack, skew: timedelta
) -> None:
    world = world_on(real_stack, date(2027, 4, 1))
    schedule_id = monthly(world, date(2027, 4, 1))
    world.fake()._clock = SkewedClock(world.stack.clock, skew)
    world.fake()._keys._clock = world.fake()._clock
    world.stack.clock.set(at(date(2027, 4, 30)))
    world.fake().script_charges(ChargeScript(scenario=Scenario.TIMEOUT_AFTER_CHARGE))
    run_days(world, 3, hours=tuple(range(0, 24, 2)))
    may = [g for g in gifts_of(world, schedule_id) if g[0] == "2027-05-01"]
    assert len(may) == 1
    assert may[0][1] == "succeeded", may
    one_charge_per_date(world)


# --- Daylight saving, a change on the due day, two runners at once ---------------------------


@pytest.mark.long
@pytest.mark.parametrize("due", [date(2027, 3, 14), date(2027, 11, 7)], ids=["spring", "autumn"])
def test_a_gift_due_on_the_day_the_clocks_change_is_charged_once(
    real_stack: RealStack, due: date
) -> None:
    first = due.replace(month=due.month - 1)
    world = world_on(real_stack, first)
    schedule_id = monthly(world, first)
    world.stack.clock.set(at(due - timedelta(days=2)))
    run_days(world, 4, hours=tuple(range(0, 24, 1)))
    dated = [g for g in gifts_of(world, schedule_id) if g[0] == due.isoformat()]
    assert len(dated) == 1, gifts_of(world, schedule_id)
    assert dated[0][1:] == ("succeeded", 1), gifts_of(world, schedule_id)
    one_charge_per_date(world)


def test_a_change_made_on_the_due_day_before_the_run_is_what_is_charged(
    real_stack: RealStack,
) -> None:
    from tests.e2e.test_repeating_and_manage import change

    world = world_on(real_stack, date(2027, 5, 1))
    schedule_id = monthly(world, date(2027, 5, 1))
    world.stack.clock.set(datetime(2027, 6, 1, 4, 30, tzinfo=UTC))  # 00:30 in New York
    world.site.sign_in_giver(1)
    change(world, schedule_id, amount="61.17")
    world.hourly()
    world.deliver()
    june = [g for g in world.assert_money_agrees().gifts if g[5] == date(2027, 6, 1)]
    assert [(g[1], g[2]) for g in june] == [("succeeded", 6117)]


def test_two_runners_at_once_charge_each_gift_once(real_stack: RealStack) -> None:
    from concurrent.futures import ThreadPoolExecutor

    world = world_on(real_stack, date(2027, 7, 1))
    schedules = [monthly(world, date(2027, 7, 1), n=n) for n in (1, 2, 3)]
    world.stack.clock.set(at(date(2027, 8, 1)))
    with ThreadPoolExecutor(max_workers=4) as pool:
        reports = list(
            pool.map(lambda _: world.runner.run("daily_run", only=world.tenant_id), range(4))
        )
    assert any(not r.locked for r in reports)
    world.deliver()
    for schedule_id in schedules:
        august = [g for g in gifts_of(world, schedule_id) if g[0] == "2027-08-01"]
        assert [g[1:] for g in august] == [("succeeded", 1)]
    one_charge_per_date(world)
