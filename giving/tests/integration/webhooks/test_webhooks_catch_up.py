# SPDX-License-Identifier: AGPL-3.0-or-later
"""The catch-up job: a missed day of events filled in from the processor's list, one worker
per church, the cursor kept with each event (BUILD.md P07; review M5)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from giving.contracts.provider import (
    MethodKind,
    PaymentStatus,
    ProviderEvent,
    ProviderObject,
    ProviderObjectKind,
)
from giving.contracts.scheduler import ADVISORY_TRY_LOCK, LockName, lock_text
from giving.contracts.stuck import SET_ASIDE_AFTER_TRIES
from giving.contracts.webhooks import EVENT_SET_ASIDE_AFTER_TRIES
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


def _stuck(world: World, subject: object) -> Any:
    return world.one(
        "select status, tries, last_error_code from stuck_items where kind = 'events_catch_up'"
        " and subject_id = %s",
        str(subject),
    )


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
    assert _stuck(world, second) == ("failing", 1, "providerunavailable")  # counted (R2)
    other.listing_fails = False
    assert world.service.catch_up(world.tenant_id) == 0  # skipped events are not "applied"
    assert _cursor(world, second)[0] == other.events[-1].event_id
    assert _stuck(world, second)[0] == "resolved"


def test_an_account_that_cannot_be_opened_does_not_stop_the_others(world: World) -> None:
    """Review F4: the bind is inside the account's own isolation."""
    second = world.second_account()
    other = world.factory.processors[second]
    other.emit("customer.updated", ProviderObject(kind=ProviderObjectKind.OTHER, ref=ref("c")))
    world.factory.broken.add(world.account_id)  # the first account visited
    assert world.service.catch_up(world.tenant_id) == 0
    assert _cursor(world, second)[0] == other.events[-1].event_id
    assert _stuck(world, world.account_id) == ("failing", 1, "configerror")


def test_an_account_that_keeps_failing_is_set_aside_and_alerted_once(world: World) -> None:
    world.factory.broken.add(world.account_id)
    for _ in range(SET_ASIDE_AFTER_TRIES - 1):
        world.service.catch_up(world.tenant_id)
        world.clock.advance(timedelta(days=1))
    assert world.outbox.alerts() == []
    world.service.catch_up(world.tenant_id)
    assert world.outbox.alerts() == [("item_set_aside", str(world.account_id))]
    assert _stuck(world, world.account_id)[0] == "set_aside"
    world.clock.advance(timedelta(days=1))
    world.service.catch_up(world.tenant_id)  # still failing: no second alert
    assert world.outbox.alerts() == [("item_set_aside", str(world.account_id))]


def test_a_pending_account_is_not_visited(world: World) -> None:
    pending = world.second_account(status="pending")
    other = world.factory.processors[pending]
    other.emit("customer.updated", ProviderObject(kind=ProviderObjectKind.OTHER, ref=ref("c")))
    assert world.service.catch_up(world.tenant_id) == 0
    assert _cursor(world, pending) == (None, None)
    assert pending not in world.factory.opened


def test_events_of_the_wrong_mode_or_shape_are_passed_over(world: World) -> None:
    p = world.processor
    p.emit("customer.updated", ProviderObject(kind=ProviderObjectKind.OTHER, ref=ref("c")),
           livemode=True)  # fmt: skip
    p.emit("Customer.Updated", ProviderObject(kind=ProviderObjectKind.OTHER, ref=ref("c")))
    _a_day_of_gifts(world, n=1)
    assert world.service.catch_up(world.tenant_id) == 1
    assert world.one("select count(*) from provider_events") == 1
    assert _cursor(world)[0] == p.events[-1].event_id


def test_an_event_id_too_long_to_keep_is_passed_over_and_alerted(world: World) -> None:
    """It cannot be recorded or be our cursor; it never stops the events after it (R2)."""
    _a_day_of_gifts(world, n=1)
    long = ProviderEvent(event_id="evt_" + "x" * 300, type="customer.updated",
                         object_kind=ProviderObjectKind.OTHER, object_ref="c",
                         livemode=False, created_at=world.clock.now())  # fmt: skip
    world.processor.events.append(long)
    _a_day_of_gifts(world, n=1)
    assert world.service.catch_up(world.tenant_id) == 2
    assert _cursor(world)[0] == world.processor.events[-1].event_id
    assert world.outbox.alerts() == [("event_failed", str(world.account_id))]


def test_an_expired_cursor_is_reset_read_again_and_alerted(world: World) -> None:
    gifts = _a_day_of_gifts(world, n=1)
    assert world.service.catch_up(world.tenant_id) == 1
    world.processor.cursor_expired = True  # thirty days on, the processor forgot our place
    world.processor.events.clear()
    later = _a_day_of_gifts(world, n=1)
    world.processor.cursor_expired = False
    assert world.service.catch_up(world.tenant_id) == 1
    assert [world.gift_status(g) for g in gifts + later] == ["succeeded"] * 2  # type: ignore[arg-type]
    assert _cursor(world)[0] == world.processor.events[-1].event_id
    assert ("event_failed", str(world.account_id)) in world.outbox.alerts()


def test_an_object_the_processor_no_longer_has_fails_at_once_and_catch_up_moves_on(
    world: World,
) -> None:
    """Review F2: a permanent "no such object" never pins the cursor."""
    gone = world.processor.announce("payment_intent.succeeded", ProviderObjectKind.PAYMENT,
                                    ref("pi"))  # fmt: skip
    later = _a_day_of_gifts(world, n=1)
    assert world.service.catch_up(world.tenant_id) == 1
    assert world.event_row(gone.event_id) == ("failed", 1, True)
    assert world.outbox.alerts() == [("event_failed", gone.event_id)]
    assert world.gift_status(later[0]) == "succeeded"  # type: ignore[arg-type]
    assert _cursor(world)[0] == world.processor.events[-1].event_id


def test_an_event_that_keeps_waiting_is_set_aside_after_its_tries(world: World) -> None:
    """Review F2: a transient failure holds the cursor only for a bounded number of tries,
    then the event is finished ``failed``, alerted, and catch-up moves past it."""
    stuck = world.processor.emit("payment_intent.succeeded", payment_obj(
        ref("pi"), status=PaymentStatus.SUCCEEDED, amount=5000, gift_id=None, attempt_id=None,
        created_at=world.clock.now()))  # fmt: skip
    world.processor.unreachable.add(world.processor.events[-1].object_ref)
    later = _a_day_of_gifts(world, n=1)
    for tries in range(1, EVENT_SET_ASIDE_AFTER_TRIES):
        assert world.service.catch_up(world.tenant_id) == 0
        assert world.event_row(stuck.event_id) == ("retry_later", tries, False)
        assert world.gift_status(later[0]) == "processing"  # type: ignore[arg-type]
    assert world.outbox.alerts() == []
    assert world.service.catch_up(world.tenant_id) == 1
    assert world.event_row(stuck.event_id) == ("failed", EVENT_SET_ASIDE_AFTER_TRIES, True)
    assert world.outbox.alerts() == [("event_failed", stuck.event_id)]
    assert world.gift_status(later[0]) == "succeeded"  # type: ignore[arg-type]
