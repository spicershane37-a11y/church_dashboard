# SPDX-License-Identifier: AGPL-3.0-or-later
"""Months of runs against a processor that fails in every way it can, at random (fixed
seeds), with the program killed now and then, in the run and in the resolver. At the end:
every due date has its one gift, no gift was charged twice, and every payment that took
money is recorded on its gift (none lost, none unexplained)."""

from __future__ import annotations

import contextlib
import random
from datetime import date, timedelta

import pytest

from giving.contracts.ledger import Cadence
from giving.contracts.provider import FailureCode, PaymentStatus
from giving.scheduler.charging import FIRST_UNKNOWN_CHECK
from giving.scheduler.runner import STALE_RUN_AFTER
from tests.integration.scheduler.harness import Scripted, SimulatedCrash, Step, World

START = date(2026, 12, 1)
DAYS = 150

WEIGHTS: list[tuple[Scripted, int]] = [
    (Scripted(Step.SUCCEED), 50),
    (Scripted(Step.PROCESSING), 4),
    (Scripted(Step.DECLINE, FailureCode.INSUFFICIENT_FUNDS), 6),
    (Scripted(Step.DECLINE, FailureCode.GENERIC_DECLINE), 3),
    (Scripted(Step.REQUIRES_ACTION), 2),
    (Scripted(Step.TIMEOUT_AFTER_CHARGE), 6),
    (Scripted(Step.TIMEOUT_NO_CHARGE), 6),
    (Scripted(Step.SLOW), 4),
    (Scripted(Step.UNAVAILABLE), 4),
    (Scripted(Step.REFUSED), 3),
    (Scripted(Step.CRASH_BEFORE_SEND), 4),
    (Scripted(Step.CRASH_DURING_CALL), 4),
]


def _survive(work: object) -> None:
    with contextlib.suppress(SimulatedCrash):
        work()  # type: ignore[operator]


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_months_of_failures_and_crashes_lose_nothing_and_double_nothing(
    world: World, seed: int
) -> None:
    rng = random.Random(seed)  # noqa: S311 - a fixed test seed, not security
    plans = [
        (Cadence.WEEKLY, START, None, None, "card"),
        (Cadence.WEEKLY, START + timedelta(days=2), None, None, "bank"),
        (Cadence.BIWEEKLY, START + timedelta(days=1), None, None, "card"),
        (Cadence.SEMIMONTHLY, START, 1, 15, "card"),
        (Cadence.MONTHLY, START + timedelta(days=29), 30, None, "card"),
        (Cadence.MONTHLY, START + timedelta(days=30), 31, None, "bank"),
    ]
    sids = [
        world.schedule(cadence=c, start=s, day_1=d1, day_2=d2, kind=k) for c, s, d1, d2, k in plans
    ]
    steps, weights = zip(*WEIGHTS, strict=True)
    world.provider.queue(*rng.choices(steps, weights, k=4000))

    for offset in range(DAYS):
        day = START + timedelta(days=offset)
        world.go_to(day, 9)
        _survive(world.run)
        world.clock.advance(STALE_RUN_AFTER + timedelta(minutes=1))
        _survive(world.run)  # after a crash, the operator's restart
        for _ in range(3):
            world.clock.advance(FIRST_UNKNOWN_CHECK + timedelta(minutes=20))
            _survive(world.resolve)

    # Let everything still unknown settle: the processor behaves from now on.
    world.provider.script.clear()
    for _ in range(4):
        world.clock.advance(timedelta(hours=12))
        _survive(world.resolve)

    # No gift charged twice; every payment that took money is its gift's recorded payment.
    world.assert_never_charged_twice()
    recorded = {
        r[0]: r[1]
        for r in world.rows("select payment_ref, status from gifts where payment_ref is not null")
    }
    attempts = {
        r[0]: r[1]
        for r in world.rows(
            "select payment_ref, status from gift_attempts where payment_ref is not null"
        )
    }
    for p in world.provider.payments:
        if p.status in {PaymentStatus.SUCCEEDED, PaymentStatus.PROCESSING}:
            assert p.ref in attempts, "a payment took money and no attempt knows it"
            assert attempts[p.ref] in {"succeeded", "processing"}
    assert world.rows("select 1 from gift_attempts where status in ('started', 'unknown')") == []
    assert set(recorded.values()) <= {"succeeded"}
    # Every due date in the period has its gift, exactly one.
    from giving.scheduler.calendar import due_dates

    last_day = START + timedelta(days=DAYS - 1)
    for sid, (cadence, start, d1, d2, _) in zip(sids, plans, strict=True):
        want = list(
            due_dates(
                cadence,
                start_date=start,
                anchor_weekday=start.isoweekday() if d1 is None else None,
                anchor_day_1=d1,
                anchor_day_2=d2,
                first_after=start - timedelta(days=1),
                through=last_day - timedelta(days=1),
            )
        )
        got = [g[0] for g in world.gifts(sid)]
        assert got[: len(want)] == want, sid
        assert len(got) == len(set(got))
    # The run met every kind of trouble it was meant to.
    events = {r[0] for r in world.rows("select distinct reason_code from gift_events")}
    assert {"outcome_unknown", "resolver_found_payment", "payment_failed"} <= events
    outcomes = {r[0] for r in world.rows("select distinct error_code from scheduler_runs")}
    assert {"abandoned", "provider_unavailable"} <= outcomes
