# SPDX-License-Identifier: AGPL-3.0-or-later
"""One worker at a time (ENGINEERING-STANDARDS M6 and section 4 "Two workers at once":
exactly one charge per gift per date)."""

from __future__ import annotations

import threading
from datetime import date, timedelta
from typing import Any

import pytest

from giving.contracts.ledger import Cadence
from giving.contracts.scheduler import ADVISORY_TRY_LOCK, LockName, lock_text
from giving.scheduler import Outcome
from giving.scheduler import repository as repo
from giving.scheduler.runner import STALE_RUN_AFTER
from tests.integration.scheduler.harness import World, make_world

D = date(2026, 12, 1)


def _hold_first_call(world: World) -> tuple[threading.Event, threading.Event]:
    """Make the first charge wait, inside the processor call, until released."""
    inside, release = threading.Event(), threading.Event()
    calls = 0

    def wait_once() -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            inside.set()
            assert release.wait(30)

    world.provider.before_call = wait_once
    return inside, release


def _in_thread(work: Any) -> tuple[threading.Thread, list[Any]]:
    out: list[Any] = []
    thread = threading.Thread(target=lambda: out.append(work()))
    thread.start()
    return thread, out


def test_two_runs_at_once_give_one_charge_each(world: World) -> None:
    sids = [world.schedule(start=D) for _ in range(3)]
    inside, release = _hold_first_call(world)
    thread, first = _in_thread(world.run)
    assert inside.wait(30)
    second = world.run()  # while the first is in the middle of a charge
    release.set()
    thread.join(30)
    assert second.outcome is Outcome.BUSY
    assert first[0].outcome is Outcome.COMPLETED
    for sid in sids:
        assert world.gifts(sid) == [(D, "succeeded")]
    world.assert_never_charged_twice()
    assert len(world.provider.payments) == 3


def test_the_advisory_lock_held_elsewhere_stops_a_run(world: World) -> None:
    world.schedule(start=D)
    with world.pool.connection() as other:
        key = lock_text(LockName.SCHEDULER, world.tenant_id)
        assert other.execute(ADVISORY_TRY_LOCK, (key,)).fetchone() == (True,)
        assert world.run().outcome is Outcome.BUSY
        other.execute("select pg_advisory_unlock_all()")
    assert world.provider.calls == []
    assert world.rows("select 1 from scheduler_runs") == []


def test_a_running_row_stops_a_run_even_without_the_advisory_lock(world: World) -> None:
    """The second line of defence (review M6): if the advisory lock were lost (a pooler that
    shares sessions, for example), the church's running row still stops a second run."""
    sid = world.schedule(start=D)
    with world.tx() as conn:
        repo.start_run(conn, world.tenant_id, D, at=world.clock.now())
    world.clock.advance(STALE_RUN_AFTER - timedelta(minutes=1))
    assert world.run().outcome is Outcome.BUSY
    assert world.gifts(sid) == []
    # Once it is old enough to belong to a dead run, it is closed and the day goes on.
    world.clock.advance(timedelta(minutes=2))
    assert world.run().outcome is Outcome.COMPLETED
    assert world.rows("select outcome, error_code from scheduler_runs order by started_at") == [
        ("failed", "abandoned"),
        ("completed", None),
    ]


def test_two_runs_writing_their_row_at_the_same_moment_give_one_run(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    sid = world.schedule(start=D)
    with world.tx() as conn:
        repo.start_run(conn, world.tenant_id, D, at=world.clock.now())
    # Both looked before either wrote: the unique index on running rows decides.
    monkeypatch.setattr(repo, "running_run", lambda conn: None)
    assert world.run().outcome is Outcome.BUSY
    assert world.gifts(sid) == []


def test_two_churches_run_at_the_same_time_independently(world: World) -> None:
    other = make_world(world.pool, world.clock)
    mine = world.schedule(start=D)
    theirs = other.schedule(start=D)
    inside, release = _hold_first_call(world)
    thread, first = _in_thread(world.run)
    assert inside.wait(30)
    assert other.run().outcome is Outcome.COMPLETED
    release.set()
    thread.join(30)
    assert first[0].outcome is Outcome.COMPLETED
    assert world.gifts(mine) == [(D, "succeeded")]
    assert other.gifts(theirs) == [(D, "succeeded")]


def test_a_cancel_while_the_charge_is_in_flight_lets_it_finish_and_stops_the_rest(
    world: World,
) -> None:
    sid = world.schedule(start=D, cadence=Cadence.WEEKLY)
    inside, release = _hold_first_call(world)
    thread, _ = _in_thread(world.run)
    assert inside.wait(30)
    with world.tx() as conn:  # the giver cancels while the processor is being asked
        world.scheduler.cancel_schedule(conn, sid, at=world.clock.now())
    release.set()
    thread.join(30)
    assert world.gifts(sid) == [(D, "succeeded")]
    world.go_to(D + timedelta(days=7))
    world.run()
    assert len(world.gifts(sid)) == 1


def test_the_job_entry_points_report_nothing_and_do_the_work(world: World) -> None:
    sid = world.schedule(start=D)
    assert world.scheduler.run_day(world.tenant_id, run_date=D) is None
    assert world.scheduler.resolve_unknown(world.tenant_id) is None
    assert world.gifts(sid) == [(D, "succeeded")]
