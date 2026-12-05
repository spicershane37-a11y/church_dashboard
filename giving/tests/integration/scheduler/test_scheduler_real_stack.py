# SPDX-License-Identifier: AGPL-3.0-or-later
"""The scheduler wired exactly as ``tests/fixtures/real_stack`` wires it (R6): the real
``DefaultProviderFactory`` opening the church's key, the real P04 ``FakeProvider`` behind it,
the real ledger, givers, tenancy and outbox, with no stand-in at all. Two schedules in every
run. Tests that need a neighbour's fix-phase work are marked ``xfail(strict=True)``; the
integrator removes the marks after the merge."""

from __future__ import annotations

import dataclasses
from datetime import date, timedelta

import pytest

from giving.contracts.fake_provider import ChargeScript, Scenario
from giving.contracts.provider import DEFAULT_REPLAY_WINDOW, FailureCode
from giving.providers.fake import FakeProvider
from giving.scheduler import Outcome, Scheduler
from giving.scheduler.charging import FIRST_UNKNOWN_CHECK
from tests.integration.scheduler.harness import World

D = date(2026, 12, 1)


def _real(world: World) -> tuple[Scheduler, FakeProvider]:
    """The world's scheduler rebuilt on the real factory, ledger and outbox."""
    stack = world.stack
    deps = dataclasses.replace(
        world.scheduler.deps,
        providers=stack.factory,
        ledger=stack.ledger,
        enqueue_email=stack.outbox,
    )
    with world.tx() as conn:  # the program makes the church's Fake on first use
        stack.factory.provider_for(world.tenant_id, conn)
    return Scheduler(deps), stack.fakes.get(world.tenant_id, world.account_id)


def _outbox(world: World) -> list[str]:
    return sorted(
        str(r[0]).split(":")[0] + ":" + str(r[0]).split(":")[1]
        for r in world.rows("select dedupe_key from outbox_emails")
    )


def test_a_due_schedule_is_charged_once_through_the_real_factory(world: World) -> None:
    sids = [world.schedule(start=D) for _ in range(2)]
    scheduler, fake = _real(world)
    assert scheduler.run(world.tenant_id, run_date=D).outcome is Outcome.COMPLETED
    assert all(world.gifts(s) == [(D, "succeeded")] for s in sids)
    assert fake.calls.count("charge_saved") == 2
    assert fake.calls.count("fetch_payment") == 2  # each success read back (decision 1)
    assert [k for k in _outbox(world) if k.startswith("gift_receipt")] != []
    actions = [r[0] for r in world.rows("select action from audit_log order by seq")]
    assert "provider.key_opened" in actions


def test_a_decline_is_retried_through_the_real_factory(world: World) -> None:
    sids = [world.schedule(start=D) for _ in range(2)]
    scheduler, fake = _real(world)
    fake.script_charges(
        ChargeScript(Scenario.DECLINE, failure_code=FailureCode.INSUFFICIENT_FUNDS),
        ChargeScript(Scenario.DECLINE, failure_code=FailureCode.INSUFFICIENT_FUNDS),
    )
    scheduler.run(world.tenant_id, run_date=D)
    assert all(world.gifts(s) == [(D, "failed")] for s in sids)
    world.go_to(D + timedelta(days=1))
    scheduler.run(world.tenant_id, run_date=world.today())
    assert all(world.gifts(s) == [(D, "succeeded")] for s in sids)


def test_a_lost_answer_is_replayed_once_through_the_real_factory(world: World) -> None:
    sids = [world.schedule(start=D) for _ in range(2)]
    scheduler, fake = _real(world)
    fake.script_charges(ChargeScript(Scenario.TIMEOUT_AFTER_CHARGE))
    scheduler.run(world.tenant_id, run_date=D)
    assert sorted(world.gifts(s)[0][1] for s in sids) == ["succeeded", "unknown"]
    world.clock.advance(FIRST_UNKNOWN_CHECK)
    assert scheduler.resolve(world.tenant_id).resolved == 1
    assert all(world.gifts(s) == [(D, "succeeded")] for s in sids)
    assert fake.calls.count("charge_saved") == 3  # two charges, one replay of the same key


@pytest.mark.xfail(strict=True, reason="needs notify fix: gift_skipped in the real outbox")
def test_a_switched_off_day_tells_the_giver_through_the_real_outbox(world: World) -> None:
    sids = [world.schedule(start=D) for _ in range(2)]
    scheduler, _ = _real(world)
    world.set_switch(recurring=True)
    assert scheduler.run(world.tenant_id, run_date=D).outcome is Outcome.STOPPED_SWITCH
    assert len([k for k in _outbox(world) if k.startswith("gift_skipped")]) == len(sids)


@pytest.mark.xfail(strict=True, reason="needs notify fix: gift_not_confirmed in the real outbox")
def test_a_charge_never_confirmed_tells_the_giver_through_the_real_outbox(world: World) -> None:
    sids = [world.schedule(start=D) for _ in range(2)]
    scheduler, fake = _real(world)
    fake.script_charges(ChargeScript(Scenario.TIMEOUT_NO_CHARGE))
    scheduler.run(world.tenant_id, run_date=D)
    world.set_switch(recurring=True)  # no replay: the lookup finds nothing
    world.clock.advance(DEFAULT_REPLAY_WINDOW + timedelta(minutes=1))
    assert scheduler.resolve(world.tenant_id).never_confirmed == 1
    assert sorted(world.gifts(s)[0][1] for s in sids) == ["failed", "succeeded"]
    assert [k for k in _outbox(world) if k.startswith("gift_not_confirmed")] != []
