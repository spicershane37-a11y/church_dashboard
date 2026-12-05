# SPDX-License-Identifier: AGPL-3.0-or-later
"""The crash suite (BUILD.md P06; ENGINEERING-STANDARDS section 4 "Crash at every step";
PLAN 6.4).

The program is killed at each step of charging a gift: before the attempt row, after it
(before the request leaves), during the call (the processor charged), after the call before
the answer is written, and half way through writing it; in the daily run and in the
resolver; for a gift due today and for a retry; restarting the same day, the next day, and
after the replay window. On restart no gift is charged twice and none is lost. Several
schedules in every run, never just one.

A kill is ``SimulatedCrash``, a ``BaseException`` nothing in the program catches: every open
transaction rolls back and the connections go back to the pool, as when a process dies.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta

import pytest

from giving.contracts.email import TemplateKind
from giving.contracts.ledger import Cadence
from giving.contracts.provider import DEFAULT_REPLAY_WINDOW, FailureCode
from giving.scheduler import Outcome
from giving.scheduler.charging import FIRST_UNKNOWN_CHECK
from giving.scheduler.runner import STALE_RUN_AFTER
from tests.integration.scheduler.harness import Scripted, SimulatedCrash, Step, World

D = date(2026, 12, 1)
SCHEDULES = 3


def _crash_before_attempt_row(world: World) -> None:
    world.ledger.crash_on["start_attempt"] = 2


def _crash_after_attempt_row_inside_its_transaction(world: World) -> None:
    world.ledger.crash_on["after_start_attempt"] = 2


def _crash_before_the_request_leaves(world: World) -> None:
    world.provider.queue(Step.SUCCEED, Step.CRASH_BEFORE_SEND)


def _crash_during_the_call(world: World) -> None:
    world.provider.queue(Step.SUCCEED, Step.CRASH_DURING_CALL)


def _crash_after_the_call_before_recording(world: World) -> None:
    world.ledger.crash_on["finish_attempt"] = 2


def _crash_half_way_through_recording(world: World) -> None:
    world.ledger.crash_on["move_gift"] = 2


def _crash_after_the_gift_before_its_attempt(world: World) -> None:
    world.ledger.crash_on["create_gift"] = 2


STEPS: dict[str, Callable[[World], None]] = {
    "before_attempt_row": _crash_before_attempt_row,
    "after_gift_before_attempt": _crash_after_the_gift_before_its_attempt,
    "after_attempt_row_uncommitted": _crash_after_attempt_row_inside_its_transaction,
    "after_attempt_row_before_send": _crash_before_the_request_leaves,
    "during_the_call": _crash_during_the_call,
    "after_call_before_recording": _crash_after_the_call_before_recording,
    "half_way_through_recording": _crash_half_way_through_recording,
}

RESTARTS = {
    "same_day": timedelta(0),
    "next_day": timedelta(days=1),
    "after_the_replay_window": DEFAULT_REPLAY_WINDOW + timedelta(hours=2),
}


def restart_until_settled(world: World, after: timedelta) -> None:
    """Start again as an operator would: the next run (an hour later at the earliest, so
    the dead run's row is old enough to close), then the resolver, until nothing is
    unknown. Then once more for any retry the resolver scheduled."""
    world.clock.advance(max(after, STALE_RUN_AFTER + timedelta(minutes=1)))
    assert world.run().outcome in {Outcome.COMPLETED}
    for _ in range(10):
        if not world.rows("select 1 from gift_attempts where status = 'unknown'"):
            break
        world.clock.advance(FIRST_UNKNOWN_CHECK)
        world.resolve()
    world.go_to(world.today() + timedelta(days=1))
    world.run()


def _assert_every_gift_once(world: World, sids: list[object], due: date) -> None:
    """Each gift was charged exactly once, or (decision 2, R3) its charge could not be
    confirmed after the window and it was never charged at all: then it failed with
    ``outcome_never_confirmed``, and the giver and the officers were told. Never twice."""
    told = {str(q.params["gift_id"]) for q in world.outbox.of(TemplateKind.GIFT_NOT_CONFIRMED)}
    alerted = set(world.outbox.alerts())
    succeeded = 0
    for sid in sids:
        ((gift_due, status),) = world.gifts(sid)
        (gift,) = world.gift_ids(sid)
        assert gift_due == due, sid
        if status == "failed":
            assert world.last_reason(gift) == "outcome_never_confirmed", sid
            assert world.provider.money_taken(gift) == [], sid
            assert str(gift) in told
            assert "outcome_never_confirmed" in alerted
        else:
            assert status == "succeeded", sid
            assert len(world.provider.money_taken(gift)) == 1, sid
            succeeded += 1
    world.assert_never_charged_twice()
    assert sum(len(world.provider.money_taken(g)) for s in sids for g in world.gift_ids(s)) == (
        succeeded
    )


@pytest.mark.parametrize("restart", list(RESTARTS), ids=list(RESTARTS))
@pytest.mark.parametrize("step", list(STEPS), ids=list(STEPS))
def test_a_run_killed_at_any_step_charges_each_gift_once(
    world: World, step: str, restart: str
) -> None:
    sids = [world.schedule(start=D, cadence=Cadence.WEEKLY) for _ in range(SCHEDULES)]
    STEPS[step](world)
    with pytest.raises(SimulatedCrash):
        world.run()
    # The dead run's row stays "running"; a run straight after stops quietly.
    assert world.one("select outcome from scheduler_runs") == "running"
    assert world.run().outcome is Outcome.BUSY
    restart_until_settled(world, RESTARTS[restart])
    _assert_every_gift_once(world, sids, D)
    assert "abandoned" in {r[0] for r in world.rows("select error_code from scheduler_runs")}
    # Only a charge that never left can end unconfirmed, and only once the window has passed
    # before anyone looked; a charge that was made is always found and recorded.
    failed = [s for s in sids if world.gifts(s)[0][1] == "failed"]
    if step != "after_attempt_row_before_send" or restart == "same_day":
        assert failed == []
    else:
        assert len(failed) == 1


def test_a_charge_that_never_left_is_replayed_when_the_resolver_finds_it_in_time(
    world: World,
) -> None:
    """With the resolver running as I1 runs it (every ten minutes, review L2), the attempt a
    dead run left is found within the replay window and the gift is charged once."""
    sids = [world.schedule(start=D, cadence=Cadence.WEEKLY) for _ in range(SCHEDULES)]
    _crash_before_the_request_leaves(world)
    with pytest.raises(SimulatedCrash):
        world.run()
    for _ in range(12):
        world.clock.advance(timedelta(minutes=10))
        world.resolve()
    assert world.run().outcome is Outcome.COMPLETED  # the rest of the day's schedules
    _assert_every_gift_once(world, sids, D)
    assert all(world.gifts(s)[0][1] == "succeeded" for s in sids)


@pytest.mark.parametrize("step", ["after_attempt_row_before_send", "during_the_call",
                                  "after_call_before_recording"])  # fmt: skip
def test_a_retry_killed_at_any_step_charges_once(world: World, step: str) -> None:
    sids = [world.schedule(start=D) for _ in range(SCHEDULES)]
    world.provider.queue(*[Scripted(Step.DECLINE, FailureCode.INSUFFICIENT_FUNDS)] * SCHEDULES)
    world.run()
    world.go_to(D + timedelta(days=1))
    STEPS[step](world)
    with pytest.raises(SimulatedCrash):
        world.run()
    restart_until_settled(world, timedelta(0))
    _assert_every_gift_once(world, sids, D)


@pytest.mark.parametrize("where", ["during_the_replay", "while_writing_its_answer"])
def test_the_resolver_killed_mid_replay_charges_once(world: World, where: str) -> None:
    sids = [world.schedule(start=D) for _ in range(SCHEDULES)]
    world.provider.queue(*[Step.TIMEOUT_NO_CHARGE] * SCHEDULES)
    world.run()
    world.clock.advance(FIRST_UNKNOWN_CHECK)
    if where == "during_the_replay":
        world.provider.queue(Step.SUCCEED, Step.CRASH_DURING_CALL)
    else:
        world.ledger.crash_on["finish_attempt"] = 2
    with pytest.raises(SimulatedCrash):
        world.resolve()
    restart_until_settled(world, timedelta(0))
    _assert_every_gift_once(world, sids, D)


def test_killed_between_the_last_gift_and_closing_the_run(world: World) -> None:
    sids = [world.schedule(start=D) for _ in range(SCHEDULES)]
    from giving.scheduler import runner

    original = runner._Run._close

    def die(self: object, outcome: object, error: object) -> None:
        raise SimulatedCrash("before the run was closed")

    runner._Run._close = die  # type: ignore[method-assign,assignment]
    try:
        with pytest.raises(SimulatedCrash):
            world.run()
    finally:
        runner._Run._close = original  # type: ignore[method-assign]
    assert world.run().outcome is Outcome.BUSY
    restart_until_settled(world, timedelta(0))
    _assert_every_gift_once(world, sids, D)


def test_killed_twice_in_a_row(world: World) -> None:
    sids = [world.schedule(start=D) for _ in range(SCHEDULES)]
    world.provider.queue(Step.CRASH_DURING_CALL)
    with pytest.raises(SimulatedCrash):
        world.run()
    world.clock.advance(STALE_RUN_AFTER + timedelta(minutes=1))
    world.provider.queue(Step.CRASH_BEFORE_SEND)
    with pytest.raises(SimulatedCrash):
        world.run()
    restart_until_settled(world, timedelta(0))
    _assert_every_gift_once(world, sids, D)
