# SPDX-License-Identifier: AGPL-3.0-or-later
"""Abandoned checkouts expire: only after the processor says so, never a page that was paid."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta

from giving.checkout.rules import CHECKOUT_LIFETIME, SETUP_ABANDONED_AFTER
from giving.contracts.checkout import GiftRequest
from giving.contracts.ledger import AttemptStatus, Cadence, GiftStatus, ScheduleStatus
from giving.contracts.provider import MethodKind
from giving.contracts.reasons import GiftEventReason
from giving.core.ids import new_uuid
from giving.core.money import Cents
from tests.conftest import EPOCH
from tests.unit.checkout.fakes import World, person

TODAY = date(2026, 12, 1)
AFTER = EPOCH + CHECKOUT_LIFETIME


def one_time(world: World) -> None:
    request = GiftRequest(fund_id=world.fund_id, amount_cents=Cents(5000), **person())
    world.service.start(None, request, at=EPOCH)


def monthly(world: World, start: date) -> None:
    request = GiftRequest(
        fund_id=world.fund_id, amount_cents=Cents(5000), cadence=Cadence.MONTHLY,
        start_date=start, method_kind=MethodKind.CARD, **person(),
    )  # fmt: skip
    world.service.start(None, request, at=EPOCH)


def test_an_abandoned_checkout_is_cancelled_once_the_processor_says_expired(world: World) -> None:
    one_time(world)
    (gift_id,) = world.ledger.gifts
    checkout_ref = world.provider.only_session().redirect.checkout_ref

    # Before the page's hour is up nothing is even asked.
    assert world.service.expire_abandoned(None, at=AFTER - timedelta(seconds=1)) == 0
    assert "fetch_checkout" not in world.provider.calls
    # After it, the processor is asked; a page still open is left alone.
    assert world.service.expire_abandoned(None, at=AFTER) == 0
    assert world.ledger.gifts[gift_id].status is GiftStatus.PENDING

    world.provider.expire(checkout_ref)
    assert world.service.expire_abandoned(None, at=AFTER) == 1
    assert world.ledger.gifts[gift_id].status is GiftStatus.CANCELLED
    assert world.ledger.events_of(gift_id)[-1].reason is GiftEventReason.CHECKOUT_EXPIRED
    assert world.ledger.attempts_of(gift_id)[0].status is AttemptStatus.EXPIRED
    assert world.service.expire_abandoned(None, at=AFTER) == 0


def test_a_page_found_paid_is_completed_not_cancelled(world: World) -> None:
    one_time(world)
    (gift_id,) = world.ledger.gifts
    world.provider.pay(world.provider.only_session().redirect.checkout_ref)
    assert world.service.expire_abandoned(None, at=AFTER) == 0
    assert world.ledger.gifts[gift_id].status is GiftStatus.SUCCEEDED


def test_a_processor_that_cannot_answer_is_asked_again_next_time(world: World) -> None:
    one_time(world)
    (gift_id,) = world.ledger.gifts
    world.provider.expire(world.provider.only_session().redirect.checkout_ref)
    world.provider.fail_fetch = True
    assert world.service.expire_abandoned(None, at=AFTER) == 0
    assert world.ledger.gifts[gift_id].status is GiftStatus.PENDING
    world.provider.fail_fetch = False
    assert world.service.expire_abandoned(None, at=AFTER) == 1


def test_a_page_that_names_another_gift_is_never_applied(world: World) -> None:
    one_time(world)
    (gift_id,) = world.ledger.gifts
    session = world.provider.only_session()
    world.provider.expire(session.redirect.checkout_ref)
    session.request = replace(session.request, reference=str(new_uuid()))
    assert world.service.expire_abandoned(None, at=AFTER) == 0
    assert world.ledger.gifts[gift_id].status is GiftStatus.PENDING


def test_an_abandoned_first_gift_cancels_its_schedule(world: World) -> None:
    monthly(world, TODAY)
    (schedule_id,) = world.scheduler.rows
    world.provider.expire(world.provider.only_session().redirect.checkout_ref)
    assert world.service.expire_abandoned(None, at=AFTER) == 1
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.CANCELLED


def test_an_abandoned_set_up_is_cancelled_only_after_the_waiting_time(world: World) -> None:
    monthly(world, TODAY + timedelta(days=20))
    (schedule_id,) = world.scheduler.rows
    early = EPOCH + SETUP_ABANDONED_AFTER - timedelta(seconds=1)
    assert world.service.expire_abandoned(None, at=early) == 0
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.PENDING_SETUP
    assert world.service.expire_abandoned(None, at=EPOCH + SETUP_ABANDONED_AFTER) == 1
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.CANCELLED
    assert world.service.expire_abandoned(None, at=EPOCH + SETUP_ABANDONED_AFTER) == 0


def test_a_set_up_completed_in_the_meantime_is_not_cancelled(world: World) -> None:
    monthly(world, TODAY + timedelta(days=20))
    (schedule_id,) = world.scheduler.rows
    world.reads.abandoned_setups = lambda conn, created_before: [schedule_id]  # type: ignore[method-assign]
    world.provider.pay(world.provider.only_session().redirect.checkout_ref)
    world.service.complete_checkout(
        None,
        world.provider.fetch_checkout(world.provider.only_session().redirect.checkout_ref),
        at=EPOCH,
    )
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.ACTIVE
    assert world.service.expire_abandoned(None, at=EPOCH + SETUP_ABANDONED_AFTER) == 0
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.ACTIVE
    assert world.reads.locks[-1] == str(schedule_id)
