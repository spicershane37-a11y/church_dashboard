# SPDX-License-Identifier: AGPL-3.0-or-later
"""The catch-up job: a missed day of events filled in from the processor's list, one worker
per church, the cursor kept with each event (BUILD.md P07; review M5)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from giving.contracts.provider import (
    MethodKind,
    PaymentStatus,
    ProviderEvent,
    ProviderObject,
    ProviderObjectKind,
)
from giving.contracts.scheduler import ADVISORY_TRY_LOCK, LockName, lock_text
from tests.integration.webhooks.conftest import World, new_gift_id
from tests.integration.webhooks.fakes import payment_obj, ref

pytestmark = pytest.mark.db


def _cursor(world: World, account_id: object = None) -> tuple[str | None, object]:
    row = world.one(
        "select events_cursor, events_caught_up_at from provider_accounts where id = %s",
        account_id or world.account_id,
    )
    return row[0], row[1]


def _a_day_of_gifts(world: World, n: int = 3, step: timedelta = timedelta(hours=1)) -> list[object]:
    """``n`` recurring bank gifts settle while our webhook address is down."""
    gifts = []
    for _ in range(n):
        gift = world.charged_gift(method=MethodKind.BANK)
        world.processor.emit("payment_intent.succeeded", payment_obj(
            ref("pi"), status=PaymentStatus.SUCCEEDED, amount=5000, gift_id=gift.id,
            attempt_id=gift.attempt_id, created_at=world.clock.now(),
            method_kind=MethodKind.BANK))  # fmt: skip
        world.clock.advance(step)
        gifts.append(gift.id)
    return gifts


def test_a_missed_day_is_filled_in(world: World) -> None:
    gifts = _a_day_of_gifts(world)
    world.processor.emit("customer.updated", ProviderObject(kind=ProviderObjectKind.OTHER,
                                                            ref=ref("cus")))  # fmt: skip
    world.clock.advance(timedelta(days=1))
    assert world.service.catch_up(world.tenant_id) == 3
    assert [world.gift_status(g) for g in gifts] == ["succeeded"] * 3  # type: ignore[arg-type]
    assert _cursor(world) == (world.processor.events[-1].event_id, world.clock.now())
    assert world.outbox.kinds() == ["gift_receipt"] * 3
    # Nothing new: a second run applies nothing and reads only after the cursor.
    world.clock.advance(timedelta(hours=1))
    assert world.service.catch_up(world.tenant_id) == 0
    assert _cursor(world)[1] == world.clock.now()


def test_events_that_did_arrive_are_not_applied_again(world: World) -> None:
    _a_day_of_gifts(world)
    delivered = world.processor.deliver(world.processor.events[1])
    assert world.receive(delivered).outcome == "applied"
    assert world.service.catch_up(world.tenant_id) == 2
    assert world.ledger.calls.count("move_gift:succeeded") == 3
    assert world.all("select distinct outcome from provider_events") == ["applied"]


def test_catch_up_stops_at_an_event_that_must_wait_and_resumes_there(world: World) -> None:
    gifts = _a_day_of_gifts(world, n=1, step=timedelta(minutes=5))
    waiting_id = new_gift_id()
    world.processor.emit("payment_intent.succeeded", payment_obj(
        ref("pi"), status=PaymentStatus.SUCCEEDED, amount=5000, gift_id=waiting_id,
        attempt_id=None, created_at=world.clock.now()))  # fmt: skip
    waiting_event = world.processor.events[-1]
    later = _a_day_of_gifts(world, n=1, step=timedelta(minutes=5))
    assert world.service.catch_up(world.tenant_id) == 1
    assert _cursor(world) == (world.processor.events[0].event_id, None)
    assert world.gift_status(later[0]) == "processing"  # type: ignore[arg-type]
    assert world.event_row(waiting_event.event_id) == ("retry_later", 1, False)
    # Our gift appears; the next run resumes at the waiting event.
    gift = world.charged_gift(method=MethodKind.CARD, gift_id=waiting_id)
    obj = world.processor.objects[waiting_event.object_ref]
    from tests.integration.webhooks.fakes import with_payment

    world.processor.put(with_payment(obj, attempt_reference=str(gift.attempt_id)))
    assert world.service.catch_up(world.tenant_id) == 2
    assert world.gift_status(waiting_id) == "succeeded"
    assert world.gift_status(later[0]) == "succeeded"  # type: ignore[arg-type]
    assert world.gift_status(gifts[0]) == "succeeded"  # type: ignore[arg-type]
    assert _cursor(world)[0] == world.processor.events[-1].event_id


def test_only_one_catch_up_runs_per_church(world: World, other_world: World) -> None:
    _a_day_of_gifts(world, n=1)
    _a_day_of_gifts(other_world, n=1)
    with world.pool.connection() as holder:
        name = lock_text(LockName.EVENTS_CATCH_UP, world.tenant_id)
        assert holder.execute(ADVISORY_TRY_LOCK, (name,)).fetchone() == (True,)
        try:
            assert world.service.catch_up(world.tenant_id) == 0
            assert world.processor.fetches == []
            assert other_world.service.catch_up(other_world.tenant_id) == 1  # per church
        finally:
            holder.execute("select pg_advisory_unlock(hashtextextended(%s, 0))", (name,))
    assert world.service.catch_up(world.tenant_id) == 1
    with world.pool.connection() as probe:  # the job gave its lock back
        assert probe.execute(ADVISORY_TRY_LOCK, (name,)).fetchone() == (True,)
        probe.execute("select pg_advisory_unlock(hashtextextended(%s, 0))", (name,))


def test_every_account_of_the_church_is_caught_up_and_a_failing_one_does_not_stop_the_rest(
    world: World,
) -> None:
    second = world.second_account()
    other = world.factory.processors[second]
    other.emit("customer.updated", ProviderObject(kind=ProviderObjectKind.OTHER, ref=ref("c")))
    _a_day_of_gifts(world, n=1)
    other.listing_fails = True
    assert world.service.catch_up(world.tenant_id) == 1
    assert _cursor(world, second) == (None, None)
    other.listing_fails = False
    assert world.service.catch_up(world.tenant_id) == 0  # ignored events are not "applied"
    assert _cursor(world, second)[0] == other.events[-1].event_id


def test_events_of_the_wrong_mode_or_shape_are_passed_over(world: World) -> None:
    p = world.processor
    p.emit("customer.updated", ProviderObject(kind=ProviderObjectKind.OTHER, ref=ref("c")),
           livemode=True)  # fmt: skip
    p.emit("Customer.Updated", ProviderObject(kind=ProviderObjectKind.OTHER, ref=ref("c")))
    _a_day_of_gifts(world, n=1)
    assert world.service.catch_up(world.tenant_id) == 1
    assert world.one("select count(*) from provider_events") == 1
    assert _cursor(world)[0] == p.events[-1].event_id


def test_an_event_id_too_long_to_keep_stops_the_account_without_moving_its_cursor(
    world: World,
) -> None:
    _a_day_of_gifts(world, n=1)
    long = ProviderEvent(event_id="evt_" + "x" * 300, type="customer.updated",
                         object_kind=ProviderObjectKind.OTHER, object_ref="c",
                         livemode=False, created_at=world.clock.now())  # fmt: skip
    world.processor.events.append(long)
    _a_day_of_gifts(world, n=1)
    assert world.service.catch_up(world.tenant_id) == 1
    assert _cursor(world) == (world.processor.events[0].event_id, None)
