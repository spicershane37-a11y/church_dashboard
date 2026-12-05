# SPDX-License-Identifier: AGPL-3.0-or-later
"""The rules added after the Phase 1 review of the scheduler (reviews/scheduler.md; decisions
2, 3, 4; R1, R2): retries that expire, a live run that lost its lock, items set aside, and
each protection the review found untested on its own (removals M6, M7, M12). Several
schedules in every run."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from giving.contracts.email import TemplateKind
from giving.contracts.ledger import AttemptKind, Cadence
from giving.contracts.provider import FailureCode
from giving.contracts.stuck import SET_ASIDE_AFTER_TRIES
from giving.core.errors import Conflict
from giving.scheduler import Outcome, runner
from giving.scheduler import repository as repo
from giving.scheduler.charging import NotWanted, check_wanted
from giving.scheduler.runner import STALE_RUN_AFTER
from tests.fixtures.factories import insert_gift
from tests.integration.scheduler.harness import Scripted, SimulatedCrash, Step, World

D = date(2026, 12, 1)


def _alerts(world: World, code: str) -> list[str]:
    return [
        str(q.params["subject_id"])
        for q in world.outbox.of(TemplateKind.OFFICER_ALERT)
        if q.params["alert"] == code
    ]


def _next_attempt(world: World, gift: object) -> object:
    return world.one("select next_attempt_on from gifts where id = %s", gift)


def _decline(code: FailureCode = FailureCode.INSUFFICIENT_FUNDS) -> Scripted:
    return Scripted(Step.DECLINE, code)


# --- Retries expire (decision 4, review M1) ---------------------------------------------------


def test_a_retry_is_never_charged_a_month_late_after_a_switch_off(world: World) -> None:
    """Review M1's demonstration: a Dec 1 soft decline, then thirty days with recurring runs
    switched off. The retry expired ten days after its due date (giver and officers told);
    on Jan 1 only Jan 1's gift is charged."""
    sid = world.schedule(start=D)
    other = world.schedule(start=D)
    world.script(sid, _decline())
    world.run()
    (gift,) = world.gift_ids(sid)
    assert _next_attempt(world, gift) == D + timedelta(days=1)
    world.set_switch(recurring=True)
    for offset in range(1, 31):
        world.go_to(D + timedelta(days=offset))
        assert world.run().outcome is Outcome.STOPPED_SWITCH
        if offset == 10:
            assert world.gifts(sid) == [(D, "failed")]  # not yet: ten days is allowed
    assert world.gifts(sid) == [(D, "cancelled")]
    assert world.last_reason(gift) == "retry_expired"
    assert [q.params["day"] for q in world.outbox.of(TemplateKind.GIFT_SKIPPED)] == [D.isoformat()]
    assert _alerts(world, "gift_failed_final") == [str(gift)]
    world.set_switch(recurring=False)
    world.go_to(date(2027, 1, 1))
    world.run()
    assert world.gifts(sid) == [(D, "cancelled"), (date(2027, 1, 1), "succeeded")]
    assert world.gifts(other) == [(D, "succeeded"), (date(2027, 1, 1), "succeeded")]
    assert len(world.provider.money_taken(gift)) == 0


def test_a_retry_date_is_never_set_past_the_limit(world: World) -> None:
    """Decision 4: a card declined on Dec 1 and again on Dec 4 (the run was down on the
    2nd and 3rd) would next be tried on Dec 7, then Dec 12: past Dec 11, so the third
    failure is final and the officers told."""
    sid = world.schedule(start=D)
    world.schedule(start=D)
    world.script(sid, _decline(), _decline(), _decline())
    world.run()
    (gift,) = world.gift_ids(sid)
    world.go_to(D + timedelta(days=3))
    world.run()
    assert _next_attempt(world, gift) == D + timedelta(days=6)
    world.go_to(D + timedelta(days=6))
    world.run()
    assert _next_attempt(world, gift) is None
    assert world.gifts(sid) == [(D, "failed")]
    assert _alerts(world, "gift_failed_final") == [str(gift)]


def test_a_retry_refused_unsent_past_the_limit_is_final(world: World) -> None:
    """A retry refused unsent is tried tomorrow, but never past its limit."""
    sid = world.schedule(start=D)
    world.schedule(start=D)
    world.script(sid, _decline(), _decline(), _decline(), Step.REFUSED, Step.REFUSED)
    world.run()
    (gift,) = world.gift_ids(sid)
    for day in (1, 4, 9):
        world.go_to(D + timedelta(days=day))
        world.run()
    assert _next_attempt(world, gift) == D + timedelta(days=10)
    world.go_to(D + timedelta(days=10))
    world.run()
    assert _next_attempt(world, gift) is None
    assert _alerts(world, "gift_failed_final") == [str(gift)]
    assert world.provider.money_taken(gift) == []


# --- A live run that lost its lock (review M2) ------------------------------------------------


@pytest.mark.parametrize("step", [Step.SUCCEED, Step.TIMEOUT_NO_CHARGE, Step.REFUSED])
def test_a_live_run_whose_row_is_closed_under_it_writes_nothing_more(
    world: World, step: Step
) -> None:
    """Review M2's demonstration: run 1 loses its lock session mid-call and runs longer than
    STALE_RUN_AFTER; run 2 closes run 1's row and marks its in-flight attempt unknown. Run 1
    then writes no answer over the resolver's attempt, starts no further item and does not
    reopen its row. The resolver settles the attempt with the same key: every gift once."""
    sids = [world.schedule(start=D) for _ in range(3)]
    for sid in sids:
        world.script(sid, step)
    second: list[runner.RunReport] = []

    def lose_the_lock() -> None:
        if second:
            return
        second.append(runner.RunReport(Outcome.BUSY))  # once only
        world.clock.advance(STALE_RUN_AFTER + timedelta(minutes=1))
        second[0] = runner._Run(world.scheduler.deps, world.tenant_id, world.today()).go()

    world.provider.before_call = lose_the_lock
    first = world.run()
    world.provider.before_call = None
    assert (first.outcome, first.error_code) == (Outcome.FAILED, "abandoned")
    assert second[0].outcome in {Outcome.COMPLETED}
    runs = world.rows("select outcome, error_code from scheduler_runs order by started_at")
    assert runs == [("failed", "abandoned"), ("completed", None)]
    # Run 1's attempt is the resolver's now, whatever run 1 heard back.
    unknown = world.rows("select status from gift_attempts where status = 'unknown'")
    assert len(unknown) >= 1
    for _ in range(3):
        world.clock.advance(timedelta(minutes=30))
        world.resolve()
    world.clock.advance(timedelta(hours=2))
    world.run()
    assert all(world.gifts(s) == [(D, "succeeded")] for s in sids)
    world.assert_never_charged_twice()


@pytest.mark.parametrize("where", ["orphans", "expired", "due", "switched_off"])
def test_every_kind_of_item_checks_the_run_is_still_open(world: World, where: str) -> None:
    """Review M2: each loop's items lock the run's row first and stop the run if a later run
    closed it, writing nothing."""
    sids = [world.schedule(start=D) for _ in range(2)]
    if where == "orphans":
        world.provider.queue(Step.CRASH_BEFORE_SEND)
        with pytest.raises(SimulatedCrash):
            world.run()
        world.clock.advance(STALE_RUN_AFTER + timedelta(minutes=1))
    elif where == "expired":
        world.provider.queue(_decline(), _decline())
        world.run()
        world.go_to(D + timedelta(days=11))
    elif where == "switched_off":
        world.set_switch(recurring=True)
    before = world.rows("select id, status from gifts order by id")
    events = world.one("select count(*) from gift_events")
    run = runner._Run(world.scheduler.deps, world.tenant_id, world.today())
    assert run._open()
    with world.tx() as conn:
        conn.execute(
            "update scheduler_runs set outcome = 'failed', finished_at = %s,"
            " error_code = 'abandoned' where id = %s",
            (world.clock.now(), run.run_id),
        )
    assert run._work() == (Outcome.FAILED, "abandoned")
    run._close(Outcome.COMPLETED, None)  # never reopens a row a later run closed
    assert world.one("select outcome from scheduler_runs where id = %s", run.run_id) == "failed"
    assert world.rows("select id, status from gifts order by id") == before
    assert world.one("select count(*) from gift_events") == events
    assert all(len(world.gifts(s)) <= 1 for s in sids)


# --- R2: one stuck item never blocks the ones behind it ---------------------------------------


def test_a_schedule_that_keeps_failing_is_set_aside_and_alerted_once(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad = world.schedule(start=D)
    good = world.schedule(start=D)
    original = world.ledger.real.create_gift

    def refuse_bad(conn: object, gift: object, *, at: object) -> object:
        if gift.schedule_id == bad:  # type: ignore[attr-defined]
            raise Conflict("refused")
        return original(conn, gift, at=at)  # type: ignore[arg-type]

    monkeypatch.setattr(world.ledger.real, "create_gift", refuse_bad)
    outcomes = []
    for hour in range(SET_ASIDE_AFTER_TRIES + 1):
        world.go_to(D, 9 + hour)
        outcomes.append(world.run().outcome)
    assert outcomes == [Outcome.FAILED] * SET_ASIDE_AFTER_TRIES + [Outcome.COMPLETED]
    assert _alerts(world, "item_set_aside") == [str(bad)]
    assert world.gifts(good) == [(D, "succeeded")]
    assert world.gifts(bad) == []


def test_a_database_refusal_in_one_item_is_isolated(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R2: a raw database error in one item (here a rule the schema enforces) is counted and
    the run goes on with the rest."""
    from psycopg import errors

    sids = [world.schedule(start=D) for _ in range(3)]
    original = repo.set_next_due
    calls = []

    def refuse_once(conn: object, schedule_id: object, next_due: object, *, at: object) -> None:
        calls.append(schedule_id)
        if len(calls) == 1:
            raise errors.CheckViolation("a rule refused it")
        original(conn, schedule_id, next_due, at=at)  # type: ignore[arg-type]

    monkeypatch.setattr(repo, "set_next_due", refuse_once)
    report = world.run()
    assert (report.outcome, report.error_code) == (Outcome.FAILED, "item_failed")
    assert sorted(len(world.gifts(s)) for s in sids) == [0, 1, 1]
    assert world.rows("select kind, subject_id, last_error_code from stuck_items") == [
        ("scheduled_gift", str(calls[0]), "error.checkviolation")
    ]


# --- Listings that went stale before their item was handled -----------------------------------


def test_items_settled_between_listing_and_handling_are_left_alone(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    sids = [world.schedule(start=D) for _ in range(2)]
    paused = world.schedule(start=D + timedelta(days=3))
    with world.tx() as conn:
        world.scheduler.pause_schedule(conn, paused, at=world.clock.now())
    world.run()
    gift = world.gift_ids(sids[0])[0]
    attempt = world.one("select id from gift_attempts where gift_id = %s", gift)
    monkeypatch.setattr(repo, "orphaned_attempts", lambda conn, **_: [(attempt, gift)])
    monkeypatch.setattr(repo, "expired_retries", lambda conn, day: [gift])
    world.clock.advance(timedelta(hours=2))
    assert world.run().outcome is Outcome.COMPLETED  # an orphan and an expiry no longer so
    assert world.resolve().orphans == 0
    world.set_switch(recurring=True)
    monkeypatch.setattr(repo, "due_schedules", lambda conn, day: [paused])
    world.clock.advance(timedelta(hours=2))
    assert world.run().outcome is Outcome.STOPPED_SWITCH  # a schedule no longer due
    assert world.gifts(paused) == []
    assert all(world.gifts(s) == [(D, "succeeded")] for s in sids)
    assert world.outbox.of(TemplateKind.GIFT_SKIPPED) == []


# --- Each protection on its own (review removals M6, M7, M12) ---------------------------------


def test_a_waiting_gift_with_an_attempt_open_is_not_listed(world: World) -> None:
    """Removal M6: ``waiting_gifts`` leaves out a gift with an open attempt, on its own (the
    ledger's one-open-attempt rule is the other layer)."""
    sids = [world.schedule(start=D) for _ in range(2)]
    world.script(sids[0], Step.REFUSED)
    world.run()
    (gift,) = world.gift_ids(sids[0])
    with world.tx() as conn:
        assert repo.waiting_gifts(conn) == [gift]
        world.ledger.real.start_attempt(
            conn, gift, kind=AttemptKind.SAVED_CHARGE, at=world.clock.now()
        )
        assert repo.waiting_gifts(conn) == []
        assert repo.gifts_waiting_on_schedule(conn, sids[0]) == []


def test_the_recheck_refuses_a_gift_whose_covered_fee_changed(world: World) -> None:
    """Removal M7: ``check_wanted`` compares the covered fee on its own (a change's
    ``cancel_waiting`` is the other layer)."""
    sid = world.schedule(start=D, fee_cover=176)
    world.schedule(start=D)
    world.script(sid, _decline())
    world.run()
    (gift_id,) = world.gift_ids(sid)
    with world.tx() as conn:
        gift = world.ledger.get_gift(conn, gift_id)
        assert not isinstance(
            check_wanted(world.scheduler.deps, conn, repo.lock_schedule(conn, sid), gift),
            NotWanted,
        )
        conn.execute("update schedules set fee_cover_cents = 175 where id = %s", (sid,))
        assert (
            check_wanted(world.scheduler.deps, conn, repo.lock_schedule(conn, sid), gift)
            is NotWanted.TERMS_CHANGED
        )


def test_blocking_cancels_a_waiting_retry_at_once(world: World) -> None:
    """Removal M12: ``block_schedules_using`` cancels the gifts waiting on the method there
    and then, on its own (the run's re-check at charge time is the other layer)."""
    giver = world.new_giver()
    sid = world.schedule(start=D, giver=giver)
    other = world.schedule(start=D)
    world.script(sid, _decline())
    world.run()
    (gift,) = world.gift_ids(sid)
    with world.tx() as conn:
        world.scheduler.block_schedules_using(conn, giver[1], at=world.clock.now())
    assert world.gifts(sid) == [(D, "cancelled")]
    assert world.last_reason(gift) == "payment_method_blocked"
    assert world.gifts(other) == [(D, "succeeded")]


def test_a_late_blocking_failure_of_a_gift_with_no_method_is_told(world: World) -> None:
    giver_id, _ = world.new_giver()
    with world.tx() as conn:
        gift = insert_gift(conn, world.tenant_id, giver_id, world.fund_id, world.clock)
        conn.execute("update gifts set payment_method_id = null where id = %s", (gift,))
        world.scheduler.record_failure(
            conn, gift, _attempt_for(conn, world, gift), FailureCode.ACCOUNT_CLOSED,
            at=world.clock.now(),
        )  # fmt: skip
    assert _alerts(world, "gift_failed_final") == [str(gift)]
    assert world.outbox.of(TemplateKind.PAYMENT_METHOD_BLOCKED) == []


def _attempt_for(conn: object, world: World, gift: object) -> object:
    from tests.fixtures.factories import insert_attempt

    return insert_attempt(conn, world.tenant_id, gift, world.clock)  # type: ignore[arg-type]


def test_weekly_dates_missed_while_switched_off_are_each_told_once(world: World) -> None:
    """Decision 35 over several days: each day's run while switched off skips that day's
    dates and tells each once."""
    sids = [world.schedule(start=D, cadence=Cadence.WEEKLY) for _ in range(2)]
    world.set_switch(all_giving=True)
    for offset in range(15):
        world.go_to(D + timedelta(days=offset))
        world.run()
    days = {(D + timedelta(days=n)).isoformat() for n in (0, 7, 14)}
    told = [(str(q.params["schedule_id"]), q.params["day"])
            for q in world.outbox.of(TemplateKind.GIFT_SKIPPED)]  # fmt: skip
    assert sorted(told) == sorted((str(s), d) for s in sids for d in days)
