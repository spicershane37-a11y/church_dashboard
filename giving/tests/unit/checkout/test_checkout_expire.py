# SPDX-License-Identifier: AGPL-3.0-or-later
"""The sweep (``expire_abandoned``): pages expire only after the processor says so, a page
found paid is completed, each item is settled in its own transactions and one that fails never
stops the rest (R2, review checkout F2, F11), a start that stopped before its page was named
is settled by replaying it (F4), and a set-up is cancelled only after asking (F8)."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta

import pytest

from giving.checkout.rules import CHECKOUT_LIFETIME
from giving.contracts.checkout import GiftRequest
from giving.contracts.email import AlertCode, TemplateKind
from giving.contracts.ledger import (
    AttemptKind,
    AttemptStatus,
    Cadence,
    GiftStatus,
    NewGift,
    PaymentMethodStatus,
    ScheduleStatus,
)
from giving.contracts.provider import CheckoutMode, MethodKind
from giving.contracts.reasons import GiftEventReason
from giving.contracts.stuck import SET_ASIDE_AFTER_TRIES, StuckKind
from giving.core.errors import Conflict
from giving.core.ids import GiftId, ScheduleId, new_uuid
from giving.core.money import Cents
from tests.conftest import EPOCH
from tests.unit.checkout.fakes import World, person

TODAY = date(2026, 12, 1)
AFTER = EPOCH + CHECKOUT_LIFETIME


def one_time(world: World, n: int = 1) -> GiftId:
    request = GiftRequest(fund_id=world.fund_id, amount_cents=Cents(5000), **person(n))
    world.service.start(world.tenant_id, request, at=EPOCH)
    return list(world.ledger.gifts)[-1]


def monthly(world: World, start: date, kind: MethodKind = MethodKind.CARD) -> ScheduleId:
    request = GiftRequest(
        fund_id=world.fund_id, amount_cents=Cents(5000), cadence=Cadence.MONTHLY,
        start_date=start, method_kind=kind, **person(),
    )  # fmt: skip
    world.service.start(world.tenant_id, world.shown(request), at=EPOCH)
    return list(world.scheduler.rows)[-1]


def page_of(world: World, gift_id: GiftId) -> str:
    ref = world.ledger.gifts[gift_id].checkout_ref
    assert ref is not None
    return ref


def sweep(world: World, at: object = AFTER) -> int:
    return world.service.expire_abandoned(world.tenant_id, at=at)  # type: ignore[arg-type]


# --- Pages that closed ------------------------------------------------------------------------


def test_an_abandoned_checkout_is_cancelled_once_the_processor_says_expired(world: World) -> None:
    gift_id = one_time(world)

    # Before the page's hour is up nothing is even asked.
    assert sweep(world, AFTER - timedelta(seconds=1)) == 0
    assert "fetch_checkout" not in world.provider.calls
    # After it, the processor is asked; a page still open is left alone.
    assert sweep(world) == 0
    assert world.ledger.gifts[gift_id].status is GiftStatus.PENDING

    world.provider.expire(page_of(world, gift_id))
    assert sweep(world) == 1
    assert world.ledger.gifts[gift_id].status is GiftStatus.CANCELLED
    assert world.ledger.events_of(gift_id)[-1].reason is GiftEventReason.CHECKOUT_EXPIRED
    assert world.ledger.attempts_of(gift_id)[0].status is AttemptStatus.EXPIRED
    assert sweep(world) == 0


def test_a_page_found_paid_is_completed_not_cancelled(world: World) -> None:
    gift_id = one_time(world)
    world.provider.pay(page_of(world, gift_id))
    assert sweep(world) == 0
    assert world.ledger.gifts[gift_id].status is GiftStatus.SUCCEEDED


def test_the_sweep_reads_the_processor_with_no_transaction_open(world: World) -> None:
    """R5, review F11: every processor call of the sweep is made between transactions."""
    gift_id = one_time(world)
    world.provider.pay(page_of(world, gift_id))
    seen: list[int] = []
    for name in ("fetch_checkout", "fetch_payment"):
        real = getattr(world.provider, name)

        def watch(ref: str, real: object = real) -> object:
            seen.append(world.open_transactions)
            return real(ref)  # type: ignore[operator]

        setattr(world.provider, name, watch)
    assert sweep(world) == 0
    assert seen == [0, 0]
    assert world.ledger.gifts[gift_id].status is GiftStatus.SUCCEEDED


def test_an_abandoned_first_gift_cancels_its_schedule_and_tells_the_giver(world: World) -> None:
    schedule_id = monthly(world, TODAY)
    (gift_id,) = world.ledger.gifts
    world.provider.expire(page_of(world, gift_id))
    assert sweep(world) == 1
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.CANCELLED
    (told,) = world.outbox.of(TemplateKind.SCHEDULE_CANCELLED)
    assert told.params == {"schedule_id": str(schedule_id)}


def test_a_page_that_names_another_gift_is_never_applied(world: World) -> None:
    gift_id = one_time(world)
    session = world.provider.only_session()
    world.provider.expire(session.redirect.checkout_ref)
    session.request = replace(session.request, reference=str(new_uuid()))
    assert sweep(world) == 0
    assert world.ledger.gifts[gift_id].status is GiftStatus.PENDING
    assert world.stuck.items[(StuckKind.CHECKOUT_EXPIRY, str(gift_id))]["code"] == "conflict"


def test_a_gift_not_waiting_on_a_page_is_not_swept(world: World) -> None:
    """The sweep's list holds only gifts waiting on a page (review R11)."""
    gift_id = one_time(world)
    world.ledger.gifts[gift_id] = replace(world.ledger.gifts[gift_id], status=GiftStatus.FAILED)
    world.provider.expire(page_of(world, gift_id))
    assert sweep(world) == 0
    assert "fetch_checkout" not in world.provider.calls


# --- One stuck item never blocks the others (R2, review F2) -----------------------------------


def test_one_failing_checkout_never_stops_the_others(world: World) -> None:
    first, second = one_time(world, 1), one_time(world, 2)
    world.provider.expire(page_of(world, first))
    world.provider.expire(page_of(world, second))
    real_get = world.ledger.get_gift

    def broken(conn: object, gift_id: GiftId) -> object:
        if gift_id == first and world.open_transactions:
            raise Conflict("this one is stuck")
        return real_get(conn, gift_id)

    world.ledger.get_gift = broken  # type: ignore[method-assign,assignment]
    assert sweep(world) == 1
    assert world.ledger.gifts[second].status is GiftStatus.CANCELLED
    assert world.ledger.gifts[first].status is GiftStatus.PENDING
    assert world.stuck.items[(StuckKind.CHECKOUT_EXPIRY, str(first))]["tries"] == 1


def test_a_failing_item_is_set_aside_after_its_tries_and_alerted_once(world: World) -> None:
    gift_id = one_time(world)
    world.provider.expire(page_of(world, gift_id))
    world.provider.fail_fetch = True
    for day in range(SET_ASIDE_AFTER_TRIES + 2):  # one sweep a day: the outbox keys by day
        assert sweep(world, AFTER + timedelta(days=day)) == 0
    item = world.stuck.items[(StuckKind.CHECKOUT_EXPIRY, str(gift_id))]
    assert item == {"tries": SET_ASIDE_AFTER_TRIES, "status": "set_aside", "code": "provider_error"}
    (alert,) = world.outbox.alerts()
    assert alert["alert"] == AlertCode.ITEM_SET_ASIDE.value
    assert alert["subject_id"] == str(gift_id)
    calls = world.provider.calls.count("fetch_checkout")
    assert calls == SET_ASIDE_AFTER_TRIES  # set aside: not asked about again


def test_an_item_that_recovers_is_resolved(world: World) -> None:
    gift_id = one_time(world)
    world.provider.expire(page_of(world, gift_id))
    world.provider.fail_fetch = True
    assert sweep(world) == 0
    world.provider.fail_fetch = False
    assert sweep(world) == 1
    assert world.stuck.items[(StuckKind.CHECKOUT_EXPIRY, str(gift_id))]["status"] == "resolved"


def test_a_failure_rolls_back_only_its_own_item(world: World) -> None:
    gift_id = one_time(world)
    world.provider.expire(page_of(world, gift_id))
    real_move = world.ledger.move_gift

    def refuse(*args: object, **kw: object) -> object:
        if kw.get("reason") is GiftEventReason.CHECKOUT_EXPIRED:
            raise Conflict("refused")
        return real_move(*args, **kw)  # type: ignore[arg-type]

    world.ledger.move_gift = refuse  # type: ignore[method-assign,assignment]
    assert sweep(world) == 0
    # The attempt was finished before the refusal; the rollback put it back.
    assert world.ledger.attempts_of(gift_id)[0].status is AttemptStatus.STARTED


# --- A start that stopped before its page was named (review F4) --------------------------------


def orphan(world: World) -> GiftId:
    """A gift and attempt committed by ``start``'s first transaction, then a crash."""
    giver = world.givers.find_or_create_by_email(
        None, email=person()["email"], name=person()["name"], vault=None, at=EPOCH
    )
    gift = world.ledger.create_gift(
        None,
        NewGift(
            giver_id=giver.id, fund_id=world.fund_id, provider_account_id=world.factory.account_id,
            amount_cents=Cents(5000),
        ),
        at=EPOCH,
    )  # fmt: skip
    world.ledger.start_attempt(None, gift.id, kind=AttemptKind.CHECKOUT, at=EPOCH)
    return gift.id


def test_a_crashed_start_is_settled_by_replaying_its_page(world: World) -> None:
    """The second transaction failed after the processor made the page: the replay with the
    same key and the identical request returns that same page, which is then named."""
    real = world.ledger.set_checkout_ref

    def crash(*args: object, **kw: object) -> None:
        raise Conflict("the database went away")

    world.ledger.set_checkout_ref = crash  # type: ignore[method-assign,assignment]
    request = GiftRequest(fund_id=world.fund_id, amount_cents=Cents(5000), **person())
    with pytest.raises(Conflict):
        world.service.start(world.tenant_id, request, at=EPOCH)
    world.ledger.set_checkout_ref = real  # type: ignore[method-assign]
    (gift_id,) = world.ledger.gifts
    assert world.ledger.gifts[gift_id].status is GiftStatus.CREATED
    first = world.provider.only_session().redirect.checkout_ref

    assert sweep(world) == 0  # replayed: the same page, still open
    gift = world.ledger.gifts[gift_id]
    assert gift.status is GiftStatus.PENDING
    assert gift.checkout_ref == first
    assert len(world.provider.sessions) == 1
    world.provider.expire(first)
    assert sweep(world) == 1
    assert world.ledger.gifts[gift_id].status is GiftStatus.CANCELLED


def test_a_crashed_start_whose_replay_is_refused_is_abandoned(world: World) -> None:
    gift_id = orphan(world)
    world.provider.fail_create = True
    assert sweep(world) == 1
    assert world.ledger.gifts[gift_id].status is GiftStatus.CANCELLED
    assert world.ledger.attempts_of(gift_id)[0].status is AttemptStatus.EXPIRED


def test_a_crashed_start_paid_meanwhile_is_completed(world: World) -> None:
    gift_id = orphan(world)
    assert sweep(world) == 0
    world.provider.pay(page_of(world, gift_id))
    assert sweep(world) == 0
    assert world.ledger.gifts[gift_id].status is GiftStatus.SUCCEEDED


# --- Set-ups (review F8) ------------------------------------------------------------------------


def test_a_set_up_is_cancelled_only_after_the_processor_says_its_page_expired(
    world: World,
) -> None:
    schedule_id = monthly(world, TODAY + timedelta(days=20))
    assert sweep(world) == 0  # the page is still open: left alone
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.PENDING_SETUP
    world.provider.expire(world.provider.only_session().redirect.checkout_ref)
    assert sweep(world) == 1
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.CANCELLED
    (told,) = world.outbox.of(TemplateKind.SCHEDULE_CANCELLED)
    assert told.params == {"schedule_id": str(schedule_id)}
    assert sweep(world) == 0


def test_a_set_up_finished_but_never_reported_is_completed_not_cancelled(world: World) -> None:
    schedule_id = monthly(world, TODAY + timedelta(days=20))
    world.provider.pay(world.provider.only_session().redirect.checkout_ref)
    assert sweep(world) == 0
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.ACTIVE
    assert world.outbox.of(TemplateKind.SCHEDULE_CANCELLED) == []


def test_a_crashed_set_up_is_settled_by_replaying_its_page(world: World) -> None:
    schedule_id = monthly(world, TODAY + timedelta(days=20))
    row = world.scheduler.rows[schedule_id]
    row.setup_checkout_ref = row.setup_account_id = None  # the second transaction never ran
    assert sweep(world) == 0
    assert row.setup_checkout_ref == world.provider.only_session().redirect.checkout_ref
    assert row.setup_account_id == world.factory.account_id
    world.provider.fail_create = True  # (not asked again: the page is named now)
    world.provider.expire(row.setup_checkout_ref)
    assert sweep(world) == 1
    assert row.status is ScheduleStatus.CANCELLED


def test_a_crashed_set_up_whose_replay_is_refused_is_cancelled(world: World) -> None:
    schedule_id = monthly(world, TODAY + timedelta(days=20))
    row = world.scheduler.rows[schedule_id]
    row.setup_checkout_ref = row.setup_account_id = None
    world.provider.fail_create = True
    assert sweep(world) == 1
    assert row.status is ScheduleStatus.CANCELLED


def test_a_set_up_page_naming_another_schedule_is_never_applied(world: World) -> None:
    schedule_id = monthly(world, TODAY + timedelta(days=20))
    session = world.provider.only_session()
    session.request = replace(session.request, reference=str(new_uuid()))
    world.provider.expire(session.redirect.checkout_ref)
    assert sweep(world) == 0
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.PENDING_SETUP
    assert world.stuck.items[(StuckKind.CHECKOUT_EXPIRY, str(schedule_id))]["code"] == "conflict"
    session.request = replace(
        session.request, reference=str(schedule_id), mode=CheckoutMode.PAYMENT,
        amount_cents=Cents(5000), attempt_reference=str(new_uuid()), save_method=False,
    )  # fmt: skip
    world.stuck.items.clear()
    assert sweep(world) == 0
    assert world.stuck.items[(StuckKind.CHECKOUT_EXPIRY, str(schedule_id))]["code"] == "conflict"


def test_a_set_up_cancelled_meanwhile_is_left_alone(world: World) -> None:
    schedule_id = monthly(world, TODAY + timedelta(days=20))
    world.reads.pending_setups = lambda conn, created_before: [schedule_id]  # type: ignore[method-assign]
    world.scheduler.cancel_schedule(None, schedule_id, at=EPOCH)
    assert sweep(world) == 0
    assert "fetch_checkout" not in world.provider.calls


# --- Schedules whose method became usable -------------------------------------------------------


def test_a_schedule_whose_bank_account_became_active_is_activated(world: World) -> None:
    schedule_id = monthly(world, TODAY + timedelta(days=20), MethodKind.BANK)
    world.provider.pay(
        world.provider.only_session().redirect.checkout_ref, kind=MethodKind.BANK, verified=False
    )
    assert sweep(world) == 0
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.PENDING_SETUP
    (method,) = world.givers.methods.values()
    world.givers.set_payment_method_status(None, method.id, PaymentMethodStatus.ACTIVE, at=EPOCH)
    assert sweep(world) == 0
    row = world.scheduler.rows[schedule_id]
    assert row.status is ScheduleStatus.ACTIVE
    assert row.first_gift_taken is False


def test_a_ready_schedule_settled_meanwhile_is_left_alone(world: World) -> None:
    schedule_id = monthly(world, TODAY + timedelta(days=20))
    world.reads.ready_schedules = lambda conn: [  # type: ignore[method-assign]
        type("R", (), {"schedule_id": schedule_id})()
    ]
    world.reads.pending_setups = lambda conn, created_before: []  # type: ignore[method-assign]
    assert sweep(world) == 0
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.PENDING_SETUP


def test_a_ready_schedule_with_a_method_of_another_kind_is_counted_not_activated(
    world: World,
) -> None:
    """F12: such a schedule never activates; it is counted and set aside, never starving."""
    schedule_id = monthly(world, TODAY + timedelta(days=20), MethodKind.CARD)
    world.provider.pay(world.provider.only_session().redirect.checkout_ref, kind=MethodKind.CARD)
    assert sweep(world) == 0
    method = next(iter(world.givers.methods.values()))
    world.givers.methods[method.id] = replace(method, kind=MethodKind.BANK)
    world.scheduler.rows[schedule_id].status = ScheduleStatus.PENDING_SETUP
    world.reads.ready_schedules = lambda conn: [  # type: ignore[method-assign]
        type("R", (), {"schedule_id": schedule_id})()
    ]
    for _ in range(SET_ASIDE_AFTER_TRIES):
        sweep(world)
    item = world.stuck.items[(StuckKind.CHECKOUT_EXPIRY, str(schedule_id))]
    assert item["status"] == "set_aside"
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.PENDING_SETUP


# --- Smaller cases of the sweep -----------------------------------------------------------------


def test_a_first_gift_found_paid_whose_method_cannot_be_read_is_recorded_and_counted(
    world: World,
) -> None:
    """The money is recorded; the method read failed before the transaction (R5), so the
    schedule waits, the officers are alerted, and the item is counted until a person looks."""
    schedule_id = monthly(world, TODAY)
    (gift_id,) = world.ledger.gifts
    world.provider.pay(page_of(world, gift_id))
    world.provider.fail_method_fetch = True
    assert sweep(world) == 0
    assert world.ledger.gifts[gift_id].status is GiftStatus.SUCCEEDED
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.PENDING_SETUP
    assert [a["alert"] for a in world.outbox.alerts()] == [AlertCode.SCHEDULE_NOT_STARTED.value]
    item = world.stuck.items[(StuckKind.CHECKOUT_EXPIRY, str(gift_id))]
    assert item["code"] == "after_money_refused"


def test_a_checkout_settled_since_the_list_was_read_is_left_alone(world: World) -> None:
    gift_id = one_time(world)
    world.provider.pay(page_of(world, gift_id))
    world.service.complete_checkout(
        world.conn, world.provider.fetch_checkout(page_of(world, gift_id)), at=EPOCH
    )
    world.reads.open_checkouts = lambda conn, started_before: [gift_id]  # type: ignore[method-assign]
    calls = len(world.provider.calls)
    assert sweep(world) == 0
    assert len(world.provider.calls) == calls


def test_a_crashed_start_cancelled_meanwhile_keeps_its_status(world: World) -> None:
    gift_id = orphan(world)
    world.ledger.move_gift(
        None, gift_id, GiftStatus.CANCELLED, reason=GiftEventReason.GIVER_CANCELLED, at=EPOCH,
        zone="America/New_York",
    )  # fmt: skip
    world.reads.open_checkouts = lambda conn, started_before: [gift_id]  # type: ignore[method-assign]
    assert sweep(world) == 0
    assert world.ledger.gifts[gift_id].status is GiftStatus.CANCELLED
    assert world.ledger.gifts[gift_id].checkout_ref is not None  # named all the same


def test_a_crashed_first_gift_whose_schedule_was_stopped_is_abandoned_alone(
    world: World,
) -> None:
    schedule_id = monthly(world, TODAY)
    (gift_id,) = world.ledger.gifts
    world.ledger.gifts[gift_id] = replace(
        world.ledger.gifts[gift_id], status=GiftStatus.CREATED, checkout_ref=None
    )
    world.scheduler.rows[schedule_id].status = ScheduleStatus.CANCELLED
    world.provider.fail_create = True
    assert sweep(world) == 1
    assert world.ledger.gifts[gift_id].status is GiftStatus.CANCELLED
    assert world.outbox.of(TemplateKind.SCHEDULE_CANCELLED) == []


def test_a_crashed_start_replays_with_the_fund_it_was_given(world: World) -> None:
    world.ledger.add_fund("Another Fund", EPOCH)
    funds = list(world.ledger.funds.values())
    world.ledger.funds = {f.id: f for f in reversed(funds)}  # the gift's fund is not first
    gift_id = orphan(world)
    assert sweep(world) == 0
    assert world.provider.only_session().request.description == "Gift to General Fund"
    assert world.ledger.gifts[gift_id].status is GiftStatus.PENDING


def test_a_set_up_finished_with_no_customer_reported_is_still_activated(world: World) -> None:
    schedule_id = monthly(world, TODAY + timedelta(days=20))
    # A giver with no customer recorded (one from before decision 5, or a start that crashed
    # between making the customer and storing it).
    ((giver_id, recorded),) = world.givers.givers.items()
    world.givers.givers[giver_id] = replace(recorded, processor_customer_ref=None)
    session = world.provider.only_session()
    session.request = replace(session.request, customer_ref=None)  # a page from before then
    world.provider.pay(world.provider.only_session().redirect.checkout_ref, customer_ref=None)
    world.provider.methods[next(iter(world.provider.methods))] = replace(
        next(iter(world.provider.methods.values())), customer_ref=None
    )
    assert sweep(world) == 0
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.ACTIVE
    (giver,) = world.givers.givers.values()
    assert giver.processor_customer_ref is None
