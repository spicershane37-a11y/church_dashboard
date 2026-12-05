# SPDX-License-Identifier: AGPL-3.0-or-later
"""The daily run: write the gift and attempt, then charge; once per schedule and date; only
for today; the daily ceiling; the off switches; no catching up, and every skipped date told
(PLAN 4.2 and 6.4; DECISIONS-AFTER-REVIEW 1, 3, 6, 35)."""

from __future__ import annotations

import dataclasses
from datetime import date, timedelta

import pytest

from giving.contracts.email import RecipientKind, TemplateKind
from giving.contracts.ledger import Cadence, idempotency_key_for
from giving.contracts.provider import ProviderError, saved_charge_description
from giving.core.errors import InvalidInput
from giving.core.money import Cents
from giving.scheduler import Outcome
from tests.integration.scheduler.harness import World, make_world

D = date(2026, 12, 1)


def _charges(world: World) -> list[str]:
    return [c for c in world.provider.calls if c.startswith("charge_saved:")]


def _skipped(world: World) -> set[tuple[str, str]]:
    return {
        (str(q.params["schedule_id"]), str(q.params["day"]))
        for q in world.outbox.of(TemplateKind.GIFT_SKIPPED)
    }


def _alerts(world: World, code: str) -> set[tuple[str, str]]:
    return {
        (str(q.params["subject_id"]), str(q.params["day"]))
        for q in world.outbox.of(TemplateKind.OFFICER_ALERT)
        if q.params["alert"] == code
    }


def test_a_due_schedule_is_charged_once_with_the_attempts_own_label(world: World) -> None:
    sids = [world.schedule(start=D, amount=1000 + n) for n in range(3)]
    report = world.run()
    assert report.outcome is Outcome.COMPLETED
    for sid in sids:
        assert world.gifts(sid) == [(D, "succeeded")]
    # Every charge carried the derived label and the identical description.
    keys = {c.removeprefix("charge_saved:") for c in _charges(world)}
    gift_ids = [world.gift_ids(sid)[0] for sid in sids]
    assert keys == {idempotency_key_for(g, 1) for g in gift_ids}
    for p in world.provider.payments:
        assert p.request.description == saved_charge_description(p.request.reference)
        assert p.request.amount_cents in {1000, 1001, 1002}
    assert len(world.outbox.of(TemplateKind.GIFT_RECEIPT)) == 3
    # The run row says what happened.
    assert world.one(
        "select outcome, gifts_due, gifts_charged, total_cents from scheduler_runs"
    ) == ("completed", 3, 3, 3003)
    # The next due dates moved on one month.
    for sid in sids:
        assert world.one("select next_due_date from schedules where id = %s", sid) == date(
            2027, 1, 1
        )


def test_a_gift_is_dated_and_valued_by_the_processor_never_by_our_clock(world: World) -> None:
    """Decisions 1 and 6, review L6: a synchronous success carries no time or amount, so the
    payment is read back and its own times and amount are what the ledger is given."""
    sids = [world.schedule(start=D) for _ in range(2)]
    world.provider.processor_skew = timedelta(hours=-5)  # the processor's clock is hours behind
    world.run()
    assert len(world.ledger.facts) == 2
    for facts in world.ledger.facts:
        (payment,) = [p for p in world.provider.payments if p.ref == facts.payment_ref]
        state = payment.state()
        assert facts.payment_created_at == state.created_at
        assert facts.succeeded_at == state.succeeded_at
        assert facts.succeeded_at != world.clock.now()
        assert facts.amount_cents == state.amount_cents == 5000
    assert {c.split(":")[0] for c in world.provider.calls} == {"charge_saved", "fetch_payment"}
    assert all(world.gifts(s) == [(D, "succeeded")] for s in sids)


@pytest.mark.xfail(strict=True, reason="needs ledger fix: succeeded_at from PaymentFacts")
def test_the_ledger_stores_the_processors_time_of_success(world: World) -> None:
    sid = world.schedule(start=D)
    world.provider.processor_skew = timedelta(hours=-5)
    world.run()
    (payment,) = world.provider.payments
    stored = world.one("select succeeded_at from gifts where schedule_id = %s", sid)
    assert stored == payment.state().succeeded_at


def test_a_payment_read_back_that_is_not_the_one_asked_for_goes_to_a_person(
    world: World,
) -> None:
    """Decision 6, review L6: a success whose payment does not match (another amount here)
    is never applied: the attempt stays unknown and a person decides. The other schedule in
    the run is charged as usual."""
    sids = [world.schedule(start=D) for _ in range(2)]
    world.provider.fetches.append(lambda s: dataclasses.replace(s, amount_cents=Cents(1)))
    world.run()
    assert sorted(world.gifts(s)[0][1] for s in sids) == ["succeeded", "unknown"]
    flagged = world.rows("select needs_person, status from gift_attempts where needs_person")
    assert flagged == [(True, "unknown")]
    assert len(_alerts(world, "unknown_needs_person")) == 1
    world.assert_never_charged_twice()


def test_a_payment_that_cannot_be_read_back_is_left_unknown_for_the_resolver(
    world: World,
) -> None:
    sids = [world.schedule(start=D) for _ in range(2)]
    world.provider.fetches.append(ProviderError)
    world.run()
    assert sorted(world.gifts(s)[0][1] for s in sids) == ["succeeded", "unknown"]
    world.clock.advance(timedelta(minutes=10))
    assert world.resolve().resolved == 1  # the replay returns the first answer, read again
    assert all(world.gifts(s) == [(D, "succeeded")] for s in sids)
    assert len(_charges(world)) == 3  # two charges and one replay of the same key
    world.assert_never_charged_twice()


def test_running_the_same_day_twice_charges_once(world: World) -> None:
    sid = world.schedule(start=D)
    world.run()
    world.clock.advance(timedelta(hours=2))
    assert world.run().outcome is Outcome.COMPLETED
    assert world.gifts(sid) == [(D, "succeeded")]
    assert len(world.provider.payments) == 1


@pytest.mark.parametrize("offset", [-21, -1, 1])
def test_a_run_is_for_the_churchs_today_only(world: World, offset: int) -> None:
    """Decision 3, review H1: a past date (an integrator "running the missed days") or a
    future one is refused, before anything is written."""
    sids = [world.schedule(start=D, cadence=Cadence.WEEKLY) for _ in range(2)]
    world.go_to(D + timedelta(days=21))
    with pytest.raises(InvalidInput):
        world.run(world.today() + timedelta(days=offset))
    assert world.rows("select 1 from scheduler_runs") == []
    assert all(world.gifts(s) == [] for s in sids)


def test_three_weeks_without_a_run_charge_only_the_latest_date(world: World) -> None:
    """Review H1's demonstration: after three weeks with no run, the only gift is today's;
    the three dates in between are skipped and told, never caught up."""
    sids = [world.schedule(start=D, cadence=Cadence.WEEKLY) for _ in range(2)]
    world.go_to(D + timedelta(days=21))
    world.run()
    for sid in sids:
        assert world.gifts(sid) == [(D + timedelta(days=21), "succeeded")]
    missed = {(D + timedelta(days=7 * n)).isoformat() for n in range(3)}
    assert _skipped(world) == {(str(s), d) for s in sids for d in missed}
    assert _alerts(world, "gift_skipped") == _skipped(world)


def test_nothing_is_charged_before_its_day(world: World) -> None:
    sid = world.schedule(start=D + timedelta(days=1))
    world.run()
    assert world.gifts(sid) == []
    assert world.provider.calls == []


def test_a_pending_or_paused_schedule_is_never_charged(world: World) -> None:
    from giving.contracts.scheduler import NewSchedule
    from giving.core.money import Cents

    giver_id, _ = world.new_giver()
    with world.tx() as conn:
        pending = world.scheduler.create_pending_schedule(
            conn,
            NewSchedule(giver_id=giver_id, fund_id=world.fund_id, amount_cents=Cents(500),
                        cadence=Cadence.MONTHLY, start_date=D, anchor_day_1=1),
            at=world.clock.now(),
        )  # fmt: skip
    paused = world.schedule(start=D)
    with world.tx() as conn:
        world.scheduler.pause_schedule(conn, paused, at=world.clock.now())
    world.run()
    assert world.gifts(pending) == []
    assert world.gifts(paused) == []
    assert world.provider.calls == []


def test_a_first_gift_taken_at_checkout_is_not_charged_again(world: World) -> None:
    sid = world.schedule(start=D, first_gift_taken=True)
    assert world.one("select next_due_date from schedules where id = %s", sid) == date(2027, 1, 1)
    world.run()
    assert world.gifts(sid) == []


def test_a_missed_day_is_charged_late_once_but_older_dates_are_skipped(world: World) -> None:
    weekly = world.schedule(cadence=Cadence.WEEKLY, start=D)
    monthly = world.schedule(start=D)
    # No run for two days (the server was down): one gift each, on the third day.
    world.go_to(D + timedelta(days=2))
    world.run()
    assert world.gifts(weekly) == [(D, "succeeded")]
    assert world.gifts(monthly) == [(D, "succeeded")]
    assert _skipped(world) == set()
    # Then nothing for five weeks: the weekly dates in between are not caught up; only the
    # one within the last three days is charged.
    world.go_to(date(2027, 1, 7))
    world.run()
    assert world.gifts(weekly) == [(D, "succeeded"), (date(2027, 1, 5), "succeeded")]
    # The monthly one was due on January 1st, six days ago: skipped.
    assert world.gifts(monthly) == [(D, "succeeded")]
    assert world.one("select next_due_date from schedules where id = %s", monthly) == date(
        2027, 2, 1
    )
    # Every date passed over is told to the giver and the officers (decision 3).
    weekly_missed = {date(2026, 12, 8), date(2026, 12, 15), date(2026, 12, 22), date(2026, 12, 29)}
    want = {(str(weekly), d.isoformat()) for d in weekly_missed} | {(str(monthly), "2027-01-01")}
    assert _skipped(world) == want
    assert _alerts(world, "gift_skipped") == want


def test_the_daily_ceiling_stops_the_run_cancels_the_rest_and_alerts_once(
    world: World,
) -> None:
    w = make_world(world.pool, world.clock, ceiling_cents=12_000)
    sids = [w.schedule(start=D, amount=5000) for _ in range(4)]
    report = w.run()
    assert report.outcome is Outcome.STOPPED_CEILING
    statuses = [w.gifts(s)[0][1] for s in sids]
    assert sorted(statuses) == ["cancelled", "cancelled", "succeeded", "succeeded"]
    reasons = w.rows("select reason_code from gift_events where to_status = 'cancelled'")
    assert {r[0] for r in reasons} == {"over_daily_ceiling"}
    ceiling = [q for q in w.outbox.of(TemplateKind.OFFICER_ALERT)
               if q.params["alert"] == "daily_ceiling_reached"]  # fmt: skip
    assert len(ceiling) == 1
    assert ceiling[0].recipient.kind is RecipientKind.OFFICERS
    # The two givers whose gifts were cancelled are told, and the officers per gift.
    cancelled = {str(s) for s, st in zip(sids, statuses, strict=True) if st == "cancelled"}
    assert _skipped(w) == {(s, D.isoformat()) for s in cancelled}
    # A second run the same day does not charge them later: they were skipped.
    w.clock.advance(timedelta(hours=1))
    w.run()
    assert [w.gifts(s)[0][1] for s in sids] == statuses
    assert len(w.provider.payments) == 2


def test_the_ceiling_is_per_real_day_across_every_run_of_the_day(world: World) -> None:
    """Contract-gaps 28: the day's total is every run's asks that day; a run later the same
    day gets no fresh ceiling."""
    w = make_world(world.pool, world.clock, ceiling_cents=10_000)
    first = [w.schedule(start=D, amount=5000) for _ in range(2)]
    w.run()
    late = w.schedule(start=D, amount=5000)
    w.clock.advance(timedelta(hours=3))
    assert w.run().outcome is Outcome.STOPPED_CEILING
    assert [w.gifts(s)[0][1] for s in first] == ["succeeded", "succeeded"]
    assert w.gifts(late) == [(D, "cancelled")]


@pytest.mark.parametrize(
    "switch",
    ["all_giving", "recurring_runs", "giving_enabled", "recurring_paused"],
)
def test_an_off_switch_skips_the_day_and_nothing_is_caught_up(world: World, switch: str) -> None:
    sids = [world.schedule(start=D, cadence=Cadence.WEEKLY) for _ in range(2)]
    if switch == "all_giving":
        world.set_switch(all_giving=True)
    elif switch == "recurring_runs":
        world.set_switch(recurring=True)
    elif switch == "giving_enabled":
        world.set_church(giving_enabled=False)
    else:
        world.set_church(recurring_paused=True)
    assert world.run().outcome is Outcome.STOPPED_SWITCH
    assert all(world.gifts(s) == [] for s in sids)
    assert world.provider.calls == []
    # Decision 35: the day is skipped for good, and the givers and officers are told.
    assert _skipped(world) == {(str(s), D.isoformat()) for s in sids}
    assert _alerts(world, "gift_skipped") == _skipped(world)
    # Switched back on the next day: yesterday's gift is not charged late.
    world.set_switch(all_giving=False, recurring=False)
    world.set_church(giving_enabled=True, recurring_paused=False)
    world.go_to(D + timedelta(days=1))
    world.run()
    assert all(world.gifts(s) == [] for s in sids)
    world.go_to(D + timedelta(days=7))
    world.run()
    assert all(world.gifts(s) == [(D + timedelta(days=7), "succeeded")] for s in sids)


def test_a_church_with_no_active_processor_account_is_switched_off(world: World) -> None:
    sid = world.schedule(start=D)
    original = world.factory.provider_for

    def none_active(tenant_id: object, conn: object) -> object:
        from giving.core.errors import SwitchedOff

        raise SwitchedOff("no active account")

    world.factory.provider_for = none_active  # type: ignore[method-assign,assignment]
    assert world.run().outcome is Outcome.STOPPED_SWITCH
    world.factory.provider_for = original  # type: ignore[method-assign]
    assert world.gifts(sid) == []


def test_a_switch_turned_off_during_the_run_stops_it_and_skips_the_rest(world: World) -> None:
    sids = [world.schedule(start=D) for _ in range(3)]
    calls = 0

    def turn_off_after_first() -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            world.set_switch(recurring=True)

    world.provider.before_call = turn_off_after_first
    assert world.run().outcome is Outcome.STOPPED_SWITCH
    assert sorted(len(world.gifts(s)) for s in sids) == [0, 0, 1]
    for sid in [s for s in sids if not world.gifts(s)]:
        assert world.one("select next_due_date from schedules where id = %s", sid) == date(
            2027, 1, 1
        )
    assert _skipped(world) == {(str(s), D.isoformat()) for s in sids if not world.gifts(s)}


def test_a_date_already_given_is_never_given_again(world: World) -> None:
    """Even if a schedule's next date were set back (a bug elsewhere, a restored backup),
    a date that already has its gift is not charged again; the database would refuse a
    second gift too, but the run checks first and carries on."""
    sids = [world.schedule(start=D) for _ in range(2)]
    world.run()
    with world.tx() as conn:
        conn.execute("update schedules set next_due_date = %s", (D,))
    world.clock.advance(timedelta(hours=1))
    assert world.run().outcome is Outcome.COMPLETED
    for sid in sids:
        assert world.gifts(sid) == [(D, "succeeded")]
        assert world.one("select next_due_date from schedules where id = %s", sid) == date(
            2027, 1, 1
        )
    assert len(world.provider.payments) == 2
    assert _skipped(world) == set()
