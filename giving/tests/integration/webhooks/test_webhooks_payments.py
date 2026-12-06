# SPDX-License-Identifier: AGPL-3.0-or-later
"""Applying payments and checkouts: fetched state only, every order of arrival, the one
completion path, unmatched payments, failures and "try later" (BUILD.md P07)."""

from __future__ import annotations

import itertools
from dataclasses import replace
from datetime import date, timedelta

import pytest

from giving.contracts.provider import (
    CardBrand,
    CheckoutStatus,
    FailureCode,
    Funding,
    MethodKind,
    PaymentStatus,
    ProviderObject,
    ProviderObjectKind,
    RefundState,
    RefundStatus,
)
from giving.core.money import Cents
from tests.integration.webhooks.conftest import Gift, World, new_gift_id
from tests.integration.webhooks.fakes import (
    Delivery,
    checkout_obj,
    payment_obj,
    ref,
    with_payment,
)

pytestmark = pytest.mark.db


def _pay(world: World, gift: Gift, status: PaymentStatus, *, payment_ref: str | None = None,
         amount: int = 5000, method: MethodKind | None = MethodKind.CARD,
         **more: object) -> ProviderObject:  # fmt: skip
    return payment_obj(
        payment_ref or ref("pi"),
        status=status,
        amount=amount,
        gift_id=gift.id,
        attempt_id=gift.attempt_id,
        created_at=world.clock.now(),
        method_kind=method,
        **more,
    )


# --- Every order of arrival for one gift -----------------------------------------------------


def _one_time_bank_gift_events(world: World) -> tuple[Gift, str, list[Delivery]]:
    """A one-time bank gift through the hosted page: page completed (payment processing),
    payment processing, payment succeeded, then a partial refund in the dashboard. All four
    events exist before any is delivered; the processor's state is the final one."""
    gift = world.checkout_gift()
    p = world.processor
    pay = _pay(world, gift, PaymentStatus.PROCESSING, method=MethodKind.BANK)
    payment_ref = pay.ref
    refund_ref = ref("re")
    events = [
        p.emit("checkout.session.completed", checkout_obj(
            gift.checkout_ref or "", gift_id=gift.id, status=CheckoutStatus.COMPLETE, amount=5000,
            payment_ref=payment_ref, method_kind=MethodKind.BANK)),
        p.emit("payment_intent.processing", pay),
        p.emit("payment_intent.succeeded", with_payment(pay, status=PaymentStatus.SUCCEEDED)),
        p.emit("charge.refunded", ProviderObject(
            kind=ProviderObjectKind.REFUND, ref=refund_ref,
            refund=RefundState(refund_ref=refund_ref, payment_ref=payment_ref,
                               amount_cents=Cents(1000), status=RefundStatus.SUCCEEDED,
                               created_at=world.clock.now()))),
    ]  # fmt: skip
    return gift, payment_ref, events


@pytest.mark.parametrize("order", list(itertools.permutations(range(4))))
def test_every_order_of_arrival_gives_one_gift_and_one_refund(
    world: World, order: tuple[int, ...]
) -> None:
    gift, payment_ref, events = _one_time_bank_gift_events(world)
    replies = [world.receive(events[i]) for i in order]
    replies += [world.receive(events[i]) for i in order]  # and each again
    assert {r.status_code for r in replies} == {200}
    assert world.gift_status(gift.id) == "succeeded"
    assert world.one("select payment_ref from gifts where id = %s", gift.id) == payment_ref
    assert world.attempt_status(gift.attempt_id) == "succeeded"
    assert world.adjustments() == [("refund", -1000)]
    assert world.unmatched() == []
    outcomes = world.all("select outcome from provider_events")
    assert len(outcomes) == 4
    assert "applied" in outcomes
    assert set(outcomes) <= {"applied", "ignored"}


def test_events_applied_as_they_happen_move_the_gift_step_by_step(world: World) -> None:
    gift = world.checkout_gift()
    p = world.processor
    pay = _pay(world, gift, PaymentStatus.PROCESSING, method=MethodKind.BANK)
    p.put(pay)
    completed = p.emit("checkout.session.completed", checkout_obj(
        gift.checkout_ref or "", gift_id=gift.id, status=CheckoutStatus.COMPLETE, amount=5000,
        payment_ref=pay.ref, method_kind=MethodKind.BANK))  # fmt: skip
    assert world.receive(completed).outcome == "applied"
    assert world.gift_status(gift.id) == "processing"
    world.clock.advance(timedelta(days=4))
    settled = p.emit("payment_intent.succeeded", with_payment(pay, status=PaymentStatus.SUCCEEDED))
    assert world.receive(settled).outcome == "applied"
    assert world.gift_status(gift.id) == "succeeded"
    assert world.outbox.kinds() == ["gift_receipt"]
    assert world.one("select effective_date from gifts where id = %s", gift.id) == date(2026, 12, 1)
    late = world.processor.deliver(world.processor.events[0])
    assert world.receive(late).outcome == "applied"  # a repeat: answered from the record


@pytest.mark.parametrize("order", list(itertools.permutations(range(3))))
def test_every_order_for_a_recurring_gift_and_its_dispute(
    world: World, order: tuple[int, ...]
) -> None:
    """A recurring card gift charged by the scheduler: succeeded, disputed, dispute won."""
    from giving.contracts.provider import DisputeState, DisputeStatus

    gift = world.charged_gift(method=MethodKind.CARD)
    p = world.processor
    pay = _pay(world, gift, PaymentStatus.SUCCEEDED, fee_cents=Cents(175))
    dispute_ref = ref("du")

    def dispute(status: DisputeStatus) -> ProviderObject:
        return ProviderObject(kind=ProviderObjectKind.DISPUTE, ref=dispute_ref,
                              dispute=DisputeState(dispute_ref=dispute_ref, payment_ref=pay.ref,
                                                   amount_cents=Cents(5000), status=status,
                                                   created_at=world.clock.now()))  # fmt: skip

    events = [
        p.emit("payment_intent.succeeded", pay),
        p.emit("charge.dispute.created", dispute(DisputeStatus.OPEN)),
        p.emit("charge.dispute.closed", dispute(DisputeStatus.WON)),
    ]
    for i in order:
        assert world.receive(events[i]).status_code == 200
    assert world.gift_status(gift.id) == "succeeded"
    assert world.adjustments() == [("dispute", -5000), ("dispute_reversal", 5000)]
    assert world.outbox.kinds() == ["gift_receipt"]
    assert world.reconcile.observed  # the card fee went to the rate check


# --- Payments ------------------------------------------------------------------------------


def test_a_bank_debit_that_settles_moves_the_gift_and_queues_the_receipt(world: World) -> None:
    gift = world.charged_gift(method=MethodKind.BANK)
    pay = _pay(world, gift, PaymentStatus.SUCCEEDED, method=MethodKind.BANK)
    assert world.receive(world.processor.emit("payment_intent.succeeded", pay)).outcome == "applied"
    assert world.gift_status(gift.id) == "succeeded"
    assert world.attempt_status(gift.attempt_id) == "succeeded"
    assert world.reconcile.observed == []  # bank: no card fee to judge
    recorded = world.one(
        "select provider_event_id from gift_events where to_status = 'succeeded' and gift_id = %s",
        gift.id,
    )
    assert recorded == world.processor.events[-1].event_id
    email = world.outbox.emails[0]
    assert (email.kind, email.recipient.giver_id, email.params) == (
        "gift_receipt", world.giver_id, {"gift_id": str(gift.id)})  # fmt: skip


def test_an_unknown_charge_is_settled_by_the_processors_word(world: World) -> None:
    gift = world.charged_gift(method=MethodKind.CARD, status="unknown")
    pay = _pay(world, gift, PaymentStatus.SUCCEEDED, card_brand=CardBrand.VISA,
               funding=Funding.CREDIT)  # fmt: skip
    assert world.receive(world.processor.emit("payment_intent.succeeded", pay)).outcome == "applied"
    assert world.gift_status(gift.id) == "succeeded"
    assert world.one("select funding, card_brand from gifts where id = %s", gift.id) == (
        "credit", "visa")  # fmt: skip


def test_an_unknown_charge_found_processing_moves_to_processing(world: World) -> None:
    gift = world.charged_gift(method=MethodKind.BANK, status="unknown")
    pay = _pay(world, gift, PaymentStatus.PROCESSING, method=MethodKind.BANK)
    assert world.receive(world.processor.emit("payment_intent.processing", pay)).outcome == (
        "applied")  # fmt: skip
    assert (world.gift_status(gift.id), world.attempt_status(gift.attempt_id)) == (
        "processing", "processing")  # fmt: skip
    assert world.outbox.emails == []


def test_the_message_is_never_trusted_only_the_fetched_state(world: World) -> None:
    """The event says "succeeded" but the processor now says the payment failed."""
    gift = world.charged_gift(method=MethodKind.BANK)
    pay = _pay(world, gift, PaymentStatus.SUCCEEDED, method=MethodKind.BANK)
    delivery = world.processor.emit("payment_intent.succeeded", pay)
    world.processor.put(with_payment(pay, status=PaymentStatus.FAILED,
                                     failure_code=FailureCode.INSUFFICIENT_FUNDS))  # fmt: skip
    world.receive(delivery)
    assert world.gift_status(gift.id) == "failed"
    assert world.processor.fetches == [delivery.event_id]


def test_a_bank_debit_that_fails_later_is_scheduled_for_its_retry(world: World) -> None:
    gift = world.charged_gift(method=MethodKind.BANK)
    pay = _pay(world, gift, PaymentStatus.FAILED, method=MethodKind.BANK,
               failure_code=FailureCode.INSUFFICIENT_FUNDS, processor_code="R01")  # fmt: skip
    assert world.receive(world.processor.emit("payment_intent.payment_failed", pay)).outcome == (
        "applied")  # fmt: skip
    assert world.gift_status(gift.id) == "failed"
    attempt = world.one(
        "select status, failure_code, processor_code from gift_attempts where id = %s",
        gift.attempt_id,
    )
    assert attempt == ("failed", "insufficient_funds", "R01")
    # Bank, first failure, insufficient funds: next try 3 days later (contracts.scheduler).
    assert world.one("select next_attempt_on from gifts where id = %s", gift.id) == date(
        2026, 12, 4
    )
    email = world.outbox.emails[0]
    assert (email.kind, email.params) == ("gift_failed", {
        "gift_id": str(gift.id), "attempt_id": str(gift.attempt_id),
        "failure_code": "insufficient_funds"})  # fmt: skip
    assert world.method_status(gift) == "active"


def test_a_failure_that_closes_the_account_blocks_the_method_and_its_schedule(
    world: World,
) -> None:
    """The scheduler's rules, not ours (decision 7): the method and every schedule using it
    are blocked, the giver is told, and the final failure is alerted (R1)."""
    gift = world.charged_gift(method=MethodKind.BANK)
    pay = _pay(world, gift, PaymentStatus.FAILED, method=MethodKind.BANK,
               failure_code=FailureCode.ACCOUNT_CLOSED)  # fmt: skip
    world.receive(world.processor.emit("payment_intent.payment_failed", pay))
    assert world.method_status(gift) == "blocked"
    assert world.one("select status from schedules where id = (select schedule_id from gifts"
                     " where id = %s)", gift.id) == "blocked"  # fmt: skip
    assert world.one("select next_attempt_on from gifts where id = %s", gift.id) is None
    assert world.outbox.kinds() == ["gift_failed", "payment_method_blocked", "officer_alert"]
    assert world.outbox.alerts() == [("gift_failed_final", str(gift.id))]


def test_a_one_time_bank_gift_that_fails_later_is_not_retried(world: World) -> None:
    """Never retried; the giver and the officers are told (R1). A closed account can never
    be charged again, so the scheduler blocks the method (decision 7: its rules alone)."""
    gift = world.charged_gift(method=MethodKind.BANK, recurring=False, attempt_kind="checkout")
    pay = _pay(world, gift, PaymentStatus.FAILED, method=MethodKind.BANK,
               failure_code=FailureCode.ACCOUNT_CLOSED)  # fmt: skip
    world.receive(world.processor.emit("payment_intent.payment_failed", pay))
    assert world.gift_status(gift.id) == "failed"
    assert world.outbox.kinds() == ["gift_failed", "payment_method_blocked", "officer_alert"]
    assert world.outbox.alerts() == [("gift_failed_final", str(gift.id))]
    assert world.method_status(gift) == "blocked"
    assert "set_next_attempt" not in world.ledger.calls


def test_a_failure_with_no_method_known_is_left_to_the_scheduler(world: World) -> None:
    gift = world.charged_gift(method=MethodKind.CARD, with_method=False)
    pay = _pay(world, gift, PaymentStatus.FAILED, method=None,
               failure_code=FailureCode.INSUFFICIENT_FUNDS)  # fmt: skip
    world.receive(world.processor.emit("payment_intent.payment_failed", pay))
    assert world.gift_status(gift.id) == "failed"
    assert world.one("select next_attempt_on from gifts where id = %s", gift.id) is None
    # No method to retry with: final, so the officers are told too (R1).
    assert world.outbox.kinds() == ["gift_failed", "officer_alert"]
    assert world.outbox.alerts() == [("gift_failed_final", str(gift.id))]


def test_a_card_failure_uses_the_gifts_own_method_kind_when_the_payment_does_not_say(
    world: World,
) -> None:
    gift = world.charged_gift(method=MethodKind.CARD)
    pay = _pay(world, gift, PaymentStatus.FAILED, method=None,
               failure_code=FailureCode.GENERIC_DECLINE)  # fmt: skip
    world.receive(world.processor.emit("payment_intent.payment_failed", pay))
    # Card, first failure, soft decline: next try 1 day later (contracts.scheduler).
    assert world.one("select next_attempt_on from gifts where id = %s", gift.id) == date(
        2026, 12, 2
    )


def test_an_off_session_charge_that_needs_the_giver_fails_without_a_retry(world: World) -> None:
    gift = world.charged_gift(method=MethodKind.CARD, status="unknown")
    pay = _pay(world, gift, PaymentStatus.REQUIRES_ACTION)
    world.receive(world.processor.emit("payment_intent.requires_action", pay))
    assert world.attempt_status(gift.attempt_id) == "requires_action"
    assert world.gift_status(gift.id) == "failed"
    assert world.outbox.emails[0].params["failure_code"] == "authentication_required"
    assert world.one("select next_attempt_on from gifts where id = %s", gift.id) is None


def test_a_cancelled_payment_moves_nothing(world: World) -> None:
    gift = world.charged_gift(method=MethodKind.CARD, status="unknown")
    reply = world.receive(world.processor.emit(
        "payment_intent.canceled", _pay(world, gift, PaymentStatus.CANCELED)))  # fmt: skip
    assert reply.outcome == "ignored"
    assert world.gift_status(gift.id) == "unknown"


def test_late_news_of_an_old_attempt_does_not_move_the_gift_back(world: World) -> None:
    """Attempt 1 failed; attempt 2 is processing. A late "failed" for attempt 1 changes
    nothing: its attempt is already finished."""
    from giving.db.tx import tenant_tx
    from tests.fixtures.factories import insert_attempt, move_gift

    gift = world.charged_gift(method=MethodKind.BANK)
    first_pay = _pay(world, gift, PaymentStatus.FAILED, method=MethodKind.BANK,
                     failure_code=FailureCode.INSUFFICIENT_FUNDS)  # fmt: skip
    first = world.processor.emit("payment_intent.payment_failed", first_pay)
    world.receive(first)
    with tenant_tx(world.pool, world.tenant_id) as conn:
        conn.execute("update gifts set next_attempt_on = null where id = %s", (gift.id,))
        second = insert_attempt(conn, world.tenant_id, gift.id, world.clock)
        conn.execute("update gift_attempts set status = 'processing' where id = %s", (second,))
        move_gift(conn, gift.id, "processing", world.clock, reason="processor_accepted",
                  attempt_id=second)  # fmt: skip
    replay = world.processor.emit("payment_intent.payment_failed", first_pay)  # a new event id
    reply = world.receive(replay)
    assert reply.outcome == "ignored"
    assert world.gift_status(gift.id) == "processing"
    assert world.attempt_status(second) == "processing"


def test_a_payment_naming_another_gifts_attempt_fails(world: World) -> None:
    gift = world.charged_gift(method=MethodKind.CARD)
    other = world.charged_gift(method=MethodKind.CARD)
    pay = payment_obj(ref("pi"), status=PaymentStatus.SUCCEEDED, amount=5000, gift_id=gift.id,
                      attempt_id=other.attempt_id, created_at=world.clock.now())  # fmt: skip
    assert world.receive(world.processor.emit("payment_intent.succeeded", pay)).outcome == (
        "failed")  # fmt: skip
    assert (world.gift_status(gift.id), world.gift_status(other.id)) == (
        "processing", "processing")  # fmt: skip


def test_a_payment_whose_attempt_is_not_visible_yet_waits_then_fails(world: World) -> None:
    import uuid

    gift = world.charged_gift(method=MethodKind.CARD)
    pay = payment_obj(ref("pi"), status=PaymentStatus.SUCCEEDED, amount=5000, gift_id=gift.id,
                      attempt_id=uuid.uuid4(), created_at=world.clock.now())  # fmt: skip
    assert world.receive(world.processor.emit("payment_intent.succeeded", pay)).status_code == 503
    world.clock.advance(timedelta(hours=1))
    assert world.receive(world.processor.deliver(world.processor.events[-1])).outcome == "failed"
    assert world.gift_status(gift.id) == "processing"


def test_an_answer_the_open_attempt_cannot_take_changes_nothing(world: World) -> None:
    """A processing bank debit cannot become "requires action": the ledger (here, the
    database) refuses, and the gift is left as it was, inside a usable transaction."""
    gift = world.charged_gift(method=MethodKind.BANK)
    pay = _pay(world, gift, PaymentStatus.REQUIRES_ACTION, method=MethodKind.BANK)
    delivery = world.processor.emit("payment_intent.requires_action", pay)
    assert world.receive(delivery).outcome == "ignored"
    assert (world.gift_status(gift.id), world.attempt_status(gift.attempt_id)) == (
        "processing", "processing")  # fmt: skip
    assert world.event_row(delivery.event_id) == ("ignored", 1, True)


def test_a_payment_of_ours_without_its_attempt_fails_and_changes_nothing(world: World) -> None:
    gift = world.charged_gift(method=MethodKind.CARD)
    pay = payment_obj(ref("pi"), status=PaymentStatus.SUCCEEDED, amount=5000, gift_id=gift.id,
                      attempt_id=None, created_at=world.clock.now())  # fmt: skip
    delivery = world.processor.emit("payment_intent.succeeded", pay)
    reply = world.receive(delivery)
    assert (reply.status_code, reply.outcome) == (200, "failed")
    assert world.gift_status(gift.id) == "processing"
    assert world.event_row(delivery.event_id) == ("failed", 1, True)
    world.receive(world.processor.deliver(world.processor.events[-1]))
    assert world.processor.fetches == [delivery.event_id]  # a failed event is finished


def test_a_payment_with_no_method_kind_anywhere_cannot_succeed_a_gift(world: World) -> None:
    gift = world.checkout_gift()
    world.processor.put(checkout_obj(gift.checkout_ref or "", gift_id=gift.id,
                                     status=CheckoutStatus.EXPIRED, amount=5000,
                                     payment_ref=None))  # fmt: skip
    # Not pending any more: put the gift where the scheduler would, with no method kind.
    from giving.db.tx import tenant_tx
    from tests.fixtures.factories import move_gift

    with tenant_tx(world.pool, world.tenant_id) as conn:
        conn.execute("update gift_attempts set status = 'unknown' where id = %s",
                     (gift.attempt_id,))  # fmt: skip
        move_gift(conn, gift.id, "unknown", world.clock, reason="outcome_unknown",
                  attempt_id=gift.attempt_id)  # fmt: skip
    pay = _pay(world, gift, PaymentStatus.SUCCEEDED, method=None)
    reply = world.receive(world.processor.emit("payment_intent.succeeded", pay))
    assert reply.outcome == "failed"
    assert world.gift_status(gift.id) == "unknown"
    assert world.attempt_status(gift.attempt_id) == "unknown"  # rolled back with the rest


def test_a_card_fee_is_passed_to_the_rate_check_when_known(world: World) -> None:
    gift = world.charged_gift(method=MethodKind.CARD)
    no_fee = _pay(world, gift, PaymentStatus.SUCCEEDED)
    world.receive(world.processor.emit("payment_intent.succeeded", no_fee))
    assert world.reconcile.observed == []
    billed = with_payment(no_fee, fee_billed_separately=True)
    world.receive(world.processor.emit("charge.updated", billed))
    assert world.reconcile.observed == [no_fee.ref]


def test_a_return_after_success_is_an_adjustment(world: World) -> None:
    gift = world.charged_gift(method=MethodKind.BANK)
    pay = _pay(world, gift, PaymentStatus.SUCCEEDED, method=MethodKind.BANK)
    world.receive(world.processor.emit("payment_intent.succeeded", pay))
    returned = with_payment(pay, returned_after_success=True)
    reply = world.receive(world.processor.emit("charge.refund.updated", returned))
    assert reply.outcome == "applied"
    assert world.adjustments() == [("return", -5000)]
    again = world.receive(world.processor.emit("charge.updated", returned))
    assert again.outcome == "ignored"
    assert world.gift_status(gift.id) == "succeeded"


# --- Checkouts: one completion path --------------------------------------------------------


def test_a_completed_checkout_goes_to_the_checkout_package(world: World) -> None:
    gift = world.checkout_gift()
    pay = _pay(world, gift, PaymentStatus.SUCCEEDED)
    world.processor.put(pay)
    reply = world.receive(world.processor.emit("checkout.session.completed", checkout_obj(
        gift.checkout_ref or "", gift_id=gift.id, status=CheckoutStatus.COMPLETE, amount=5000,
        payment_ref=pay.ref)))  # fmt: skip
    assert reply.outcome == "applied"
    assert world.gift_status(gift.id) == "succeeded"
    # P05's own completion did it (R6: the real CheckoutService): its receipt, once.
    assert world.outbox.kinds().count("gift_receipt") == 1


def test_a_completed_page_with_no_saved_method_is_read_ahead_without_one(world: World) -> None:
    """R5 read-ahead: a page and payment that name no saved method fetch nothing more."""
    gift = world.checkout_gift()
    pay = _pay(world, gift, PaymentStatus.SUCCEEDED)
    assert pay.payment is not None
    world.processor.put(replace(pay, payment=replace(pay.payment, payment_method_ref=None)))
    page = checkout_obj(
        gift.checkout_ref or "",
        gift_id=gift.id,
        status=CheckoutStatus.COMPLETE,
        amount=5000,
        payment_ref=pay.ref,
    )
    assert page.checkout is not None
    page = replace(page, checkout=replace(page.checkout, payment_method_ref=None))
    reply = world.receive(world.processor.emit("checkout.session.completed", page))
    assert reply.outcome == "applied"
    assert "pm_FAKE000001" not in world.processor.fetches
    assert world.gift_status(gift.id) == "succeeded"


def test_an_open_checkout_is_ignored_and_an_expired_one_cancels_the_gift(world: World) -> None:
    gift = world.checkout_gift()
    cs = gift.checkout_ref or ""
    still_open = checkout_obj(cs, gift_id=gift.id, status=CheckoutStatus.OPEN, amount=5000,
                              payment_ref=None)  # fmt: skip
    assert world.receive(world.processor.emit("checkout.session.updated", still_open)).outcome == (
        "ignored")  # fmt: skip
    expired = checkout_obj(cs, gift_id=gift.id, status=CheckoutStatus.EXPIRED, amount=5000,
                           payment_ref=None)  # fmt: skip
    assert world.receive(world.processor.emit("checkout.session.expired", expired)).outcome == (
        "applied")  # fmt: skip
    assert world.gift_status(gift.id) == "cancelled"


def test_a_payment_before_its_checkout_completes_goes_through_the_checkout(world: World) -> None:
    gift = world.checkout_gift()
    pay = _pay(world, gift, PaymentStatus.SUCCEEDED)
    world.processor.put(checkout_obj(gift.checkout_ref or "", gift_id=gift.id,
                                     status=CheckoutStatus.COMPLETE, amount=5000,
                                     payment_ref=pay.ref))  # fmt: skip
    reply = world.receive(world.processor.emit("payment_intent.succeeded", pay))
    assert reply.status_code == 200
    assert world.gift_status(gift.id) == "succeeded"
    assert world.outbox.kinds().count("gift_receipt") == 1  # through P05, once


def test_money_on_a_page_that_is_still_open_is_tried_again_later(world: World) -> None:
    gift = world.checkout_gift()
    world.processor.put(checkout_obj(gift.checkout_ref or "", gift_id=gift.id,
                                     status=CheckoutStatus.OPEN, amount=5000,
                                     payment_ref=None))  # fmt: skip
    pay = _pay(world, gift, PaymentStatus.SUCCEEDED)
    delivery = world.processor.emit("payment_intent.succeeded", pay)
    reply = world.receive(delivery)
    assert (reply.status_code, reply.outcome) == (503, "retry_later")
    assert world.event_row(delivery.event_id) == ("retry_later", 1, False)
    world.clock.advance(timedelta(hours=2))  # the page never closed: something is wrong
    reply = world.receive(world.processor.deliver(world.processor.events[-1]))
    assert (reply.status_code, reply.outcome) == (200, "failed")
    assert world.event_row(delivery.event_id) == ("failed", 2, True)
    assert world.gift_status(gift.id) == "pending"


def test_a_failed_try_on_an_open_page_is_ignored(world: World) -> None:
    gift = world.checkout_gift()
    world.processor.put(checkout_obj(gift.checkout_ref or "", gift_id=gift.id,
                                     status=CheckoutStatus.OPEN, amount=5000,
                                     payment_ref=None))  # fmt: skip
    pay = _pay(world, gift, PaymentStatus.FAILED, failure_code=FailureCode.GENERIC_DECLINE)
    assert world.receive(world.processor.emit("payment_intent.payment_failed", pay)).outcome == (
        "ignored")  # fmt: skip
    assert world.gift_status(gift.id) == "pending"
    assert world.outbox.emails == []


def test_a_checkout_for_a_gift_not_yet_visible_is_tried_again_then_failed(world: World) -> None:
    missing = new_gift_id()
    paid = ref("pi")
    # The page's payment exists at the processor, as it does for every completed page: since
    # the integration P07 reads it ahead with no transaction open (R5).
    world.processor.put(payment_obj(paid, status=PaymentStatus.SUCCEEDED, amount=5000,
                                    gift_id=missing, attempt_id=None,
                                    created_at=world.clock.now()))  # fmt: skip
    obj = checkout_obj(ref("cs"), gift_id=missing, status=CheckoutStatus.COMPLETE, amount=5000,
                       payment_ref=paid)  # fmt: skip
    delivery = world.processor.emit("checkout.session.completed", obj)
    assert world.receive(delivery).status_code == 503
    world.clock.advance(timedelta(hours=2))
    assert world.receive(world.processor.deliver(world.processor.events[-1])).outcome == "failed"


# --- "Our own record is not ready yet" -------------------------------------------------------


def test_a_payment_for_a_gift_not_yet_committed_is_tried_again_and_then_applied(
    world: World,
) -> None:
    gift_id = new_gift_id()
    pay = payment_obj(ref("pi"), status=PaymentStatus.SUCCEEDED, amount=5000, gift_id=gift_id,
                      attempt_id=None, created_at=world.clock.now())  # fmt: skip
    delivery = world.processor.emit("payment_intent.succeeded", pay)
    reply = world.receive(delivery)
    assert (reply.status_code, reply.outcome) == (503, "retry_later")
    assert world.unmatched() == []
    gift = world.charged_gift(method=MethodKind.CARD, gift_id=gift_id)
    world.processor.put(with_payment(pay, attempt_reference=str(gift.attempt_id)))
    world.clock.advance(timedelta(minutes=5))
    reply = world.receive(world.processor.deliver(world.processor.events[-1]))
    assert (reply.status_code, reply.outcome) == (200, "applied")
    assert world.event_row(delivery.event_id) == ("applied", 2, True)
    assert world.gift_status(gift_id) == "succeeded"


def test_a_processor_that_cannot_be_reached_means_try_later(world: World) -> None:
    gift = world.charged_gift(method=MethodKind.CARD)
    delivery = world.processor.emit("payment_intent.succeeded",
                                    _pay(world, gift, PaymentStatus.SUCCEEDED))  # fmt: skip
    world.processor.down = True
    assert world.receive(delivery).status_code == 503
    assert world.gift_status(gift.id) == "processing"
    world.processor.down = False
    assert world.receive(world.processor.deliver(world.processor.events[-1])).status_code == 200
    assert world.gift_status(gift.id) == "succeeded"


def test_an_object_other_than_the_one_named_is_refused(world: World) -> None:
    gift = world.charged_gift(method=MethodKind.CARD)
    first = world.processor.emit("payment_intent.succeeded",
                                 _pay(world, gift, PaymentStatus.SUCCEEDED))  # fmt: skip
    world.processor.wrong_object = _pay(world, gift, PaymentStatus.SUCCEEDED)  # another id
    assert world.receive(first).outcome == "failed"
    second = world.processor.emit("payment_intent.succeeded",
                                  _pay(world, gift, PaymentStatus.SUCCEEDED))  # fmt: skip
    named = world.processor.events[-1].object_ref
    world.processor.wrong_object = ProviderObject(kind=ProviderObjectKind.OTHER, ref=named)
    assert world.receive(second).outcome == "failed"
    assert world.gift_status(gift.id) == "processing"


@pytest.mark.parametrize("kind", ["payout", "other"])
def test_payouts_and_objects_without_an_id_are_skipped_without_a_fetch(
    world: World, kind: str
) -> None:
    """Decision 31: recorded ``skipped``, never fetched, never blocking (P08 pulls payouts
    itself)."""
    from giving.contracts.provider import PayoutStatus, PayoutSummary

    r = ref("obj")
    objects = {
        "payout": ProviderObject(kind=ProviderObjectKind.PAYOUT, ref=r,
            payout=PayoutSummary(payout_ref=r, amount_cents=10_000, arrival_date=date(2026, 12, 3),  # type: ignore[arg-type]
                status=PayoutStatus.PAID, created_at=world.clock.now(), automatic=True)),
        "other": ProviderObject(kind=ProviderObjectKind.OTHER, ref=r),
    }  # fmt: skip
    delivery = world.processor.emit(f"{kind}.updated", objects[kind])
    assert world.receive(delivery).outcome == "skipped"
    assert world.event_row(delivery.event_id) == ("skipped", 1, True)
    assert world.processor.fetches == []


def test_an_event_with_no_object_id_is_skipped(world: World) -> None:
    delivery = world.processor.announce("balance.available", ProviderObjectKind.OTHER, None)
    assert world.receive(delivery).outcome == "skipped"


# --- Payment methods (contract-gaps 13) ------------------------------------------------------


def _method_state(world: World, processor_ref: str, **more: object) -> ProviderObject:
    from giving.contracts.provider import PaymentMethodState

    fields: dict[str, object] = {
        "payment_method_ref": processor_ref, "customer_ref": "cus_FAKE000001",
        "kind": MethodKind.BANK, "card_brand": None, "bank_name": None, "last4": "6789",
        "funding": Funding.UNKNOWN, "mandate_ref": None, "usable": True, "verified": True,
    }  # fmt: skip
    fields.update(more)
    return ProviderObject(
        kind=ProviderObjectKind.PAYMENT_METHOD,
        ref=processor_ref,
        payment_method=PaymentMethodState(**fields),  # type: ignore[arg-type]
    )


def _method_ref(world: World, gift: Gift) -> str:
    return str(world.one("select processor_ref from payment_methods where id = %s",
                         gift.payment_method_id))  # fmt: skip


def _set_method_status(world: World, gift: Gift, status: str) -> None:
    from giving.db.tx import tenant_tx

    with tenant_tx(world.pool, world.tenant_id) as conn:
        conn.execute("update payment_methods set status = %s where id = %s",
                     (status, gift.payment_method_id))  # fmt: skip


def test_a_method_the_processor_can_no_longer_use_is_blocked_with_its_schedules(
    world: World,
) -> None:
    gift = world.charged_gift(method=MethodKind.BANK)
    state = _method_state(world, _method_ref(world, gift), usable=False)
    assert world.receive(world.processor.emit("payment_method.detached", state)).outcome == (
        "applied")  # fmt: skip
    assert world.method_status(gift) == "blocked"
    assert world.one("select status from schedules where id = (select schedule_id from gifts"
                     " where id = %s)", gift.id) == "blocked"  # fmt: skip
    again = world.processor.emit("payment_method.updated", state)
    assert world.receive(again).outcome == "ignored"  # already blocked: nothing to do


def test_a_removed_method_reported_detached_changes_nothing(world: World) -> None:
    """``removed`` is final (P02): the event must not ask for ``blocked`` (review F1's trap)."""
    gift = world.charged_gift(method=MethodKind.BANK)
    _set_method_status(world, gift, "removed")
    state = _method_state(world, _method_ref(world, gift), usable=False)
    delivery = world.processor.emit("payment_method.detached", state)
    assert world.receive(delivery).outcome == "ignored"
    assert world.method_status(gift) == "removed"


def test_a_bank_account_the_processor_has_verified_becomes_active(world: World) -> None:
    gift = world.charged_gift(method=MethodKind.BANK)
    _set_method_status(world, gift, "pending_verification")
    waiting = _method_state(world, _method_ref(world, gift), verified=False)
    assert world.receive(world.processor.emit("mandate.updated", waiting)).outcome == "ignored"
    assert world.method_status(gift) == "pending_verification"
    verified = _method_state(world, _method_ref(world, gift), verified=True)
    assert world.receive(world.processor.emit("payment_method.updated", verified)).outcome == (
        "applied")  # fmt: skip
    assert world.method_status(gift) == "active"


def test_a_method_we_do_not_hold_is_ignored(world: World) -> None:
    state = _method_state(world, ref("pm"), usable=False)
    assert world.receive(world.processor.emit("payment_method.detached", state)).outcome == (
        "ignored")  # fmt: skip


# --- Late money on a charge never confirmed (fix-round-2 C2) --------------------------------


def _closed(world: World, *, never_confirmed: bool) -> Gift:
    """A repeating card gift whose charge the resolver closed "outcome never confirmed"
    (attempt not_sent, gift failed), or that the runner held as never sent (attempt
    not_sent, gift still created, to be tried again by its own rules)."""
    from giving.db.tx import tenant_tx
    from tests.fixtures.factories import move_gift

    gift = world.charged_gift(method=MethodKind.CARD, status="unknown" if never_confirmed
                              else "started")  # fmt: skip
    with tenant_tx(world.pool, world.tenant_id) as conn:
        conn.execute("update gift_attempts set status = 'not_sent', finished_at = %s"
                     " where id = %s", (world.clock.now(), gift.attempt_id))  # fmt: skip
        if never_confirmed:
            move_gift(conn, gift.id, "failed", world.clock, reason="outcome_never_confirmed",
                      attempt_id=gift.attempt_id)  # fmt: skip
    return gift


def test_money_on_a_charge_never_confirmed_is_recorded_and_the_officers_told(
    world: World,
) -> None:
    gift = _closed(world, never_confirmed=True)
    world.clock.advance(timedelta(days=9))
    pay = _pay(world, gift, PaymentStatus.SUCCEEDED, card_brand=CardBrand.VISA,
               funding=Funding.CREDIT)  # fmt: skip
    assert world.receive(world.processor.emit("payment_intent.succeeded", pay)).outcome == "applied"
    assert world.gift_status(gift.id) == "succeeded"
    assert world.attempt_status(gift.attempt_id) == "succeeded"
    assert ("late_money_recorded", str(gift.id)) in world.outbox.alerts()
    assert "gift_receipt" in world.outbox.kinds()
    assert world.unmatched() == []
    # The same news again: nothing more.
    again = world.receive(world.processor.emit("payment_intent.succeeded", pay))
    assert again.outcome == "ignored"
    assert world.outbox.alerts().count(("late_money_recorded", str(gift.id))) == 1


def _held(world: World, gift: Gift) -> bool:
    return bool(
        world.one(
            "select count(*) from stuck_items where kind = 'money_held' and subject_id = %s"
            " and status = 'set_aside'",
            str(gift.id),
        )
    )


def _new_attempt_refused(world: World, gift: Gift) -> None:
    """Fix-round-3 item 1: neither the ledger nor a direct insert can start another
    attempt for the gift (the database refuses it, migration 0008)."""
    import psycopg

    from giving.contracts.ledger import AttemptKind
    from giving.core.errors import Conflict
    from giving.db.tx import tenant_tx
    from tests.fixtures.factories import insert_attempt

    with tenant_tx(world.pool, world.tenant_id) as conn:
        with pytest.raises(Conflict, match="refused the attempt"):
            world.ledger.start_attempt(
                conn, gift.id, kind=AttemptKind.SAVED_CHARGE, at=world.clock.now()
            )
        assert world.ledger.money_held(conn, gift.id)
    with (
        pytest.raises(psycopg.errors.RaiseException, match="has already arrived"),
        tenant_tx(world.pool, world.tenant_id) as conn,
    ):
        insert_attempt(conn, world.tenant_id, gift.id, world.clock)


def test_money_through_an_attempt_held_as_never_sent_on_an_open_gift_stops_the_gift(
    world: World,
) -> None:
    """Not the gift's through that attempt (it is recorded as an unmatched payment, R4), but
    the giver has paid for that date: fix-round-3 item 1. The gift is never tried again (the
    database refuses a new attempt), it is set aside for a person, and the officers told."""
    gift = _closed(world, never_confirmed=False)
    pay = _pay(world, gift, PaymentStatus.SUCCEEDED)
    assert world.receive(world.processor.emit("payment_intent.succeeded", pay)).outcome == "applied"
    assert world.gift_status(gift.id) == "created"
    assert world.attempt_status(gift.attempt_id) == "not_sent"
    assert world.unmatched() == [(pay.ref, "duplicate_payment", gift.id)]
    assert world.outbox.alerts() == [
        ("unmatched_payment", world.one("select id::text from unmatched_payments")),
        ("money_held", str(gift.id)),
    ]
    assert _held(world, gift)
    _new_attempt_refused(world, gift)
    # The same news again: nothing more.
    assert world.receive(world.processor.emit("payment_intent.succeeded", pay)).outcome == (
        "ignored")  # fmt: skip
    assert len(world.outbox.alerts()) == 2


def test_more_money_for_a_held_gift_is_alerted_as_unmatched_only(world: World) -> None:
    gift = _closed(world, never_confirmed=False)
    for _ in range(2):
        pay = _pay(world, gift, PaymentStatus.SUCCEEDED)
        world.receive(world.processor.emit("payment_intent.succeeded", pay))
    assert len(world.unmatched()) == 2
    assert [a[0] for a in world.outbox.alerts()] == [
        "unmatched_payment", "money_held", "unmatched_payment"
    ]  # fmt: skip


def test_money_naming_only_our_attempt_stops_its_gift(world: World) -> None:
    """A payment that carries our attempt's reference and no gift reference is still that
    gift's money (fix-round-3 item 1): found through the attempt."""
    gift = _closed(world, never_confirmed=False)
    pay = payment_obj(
        ref("pi"), status=PaymentStatus.SUCCEEDED, amount=5000, gift_id=None,
        attempt_id=gift.attempt_id, created_at=world.clock.now(),
    )  # fmt: skip
    assert world.receive(world.processor.emit("payment_intent.succeeded", pay)).outcome == "applied"
    assert world.unmatched() == [(pay.ref, "duplicate_payment", gift.id)]
    assert _held(world, gift)
    _new_attempt_refused(world, gift)


def test_money_naming_an_attempt_we_do_not_know_claims_no_gift(world: World) -> None:
    gift = _closed(world, never_confirmed=False)
    for attempt in (new_gift_id(), "not-an-id"):
        pay = payment_obj(
            ref("pi"), status=PaymentStatus.SUCCEEDED, amount=5000, gift_id=None,
            attempt_id=attempt, created_at=world.clock.now(),
        )  # fmt: skip
        world.receive(world.processor.emit("payment_intent.succeeded", pay))
    assert [u[1:] for u in world.unmatched()] == [("unknown_reference", None)] * 2
    assert not _held(world, gift)


def test_money_naming_an_attempt_on_another_account_claims_no_gift(world: World) -> None:
    gift = _closed(world, never_confirmed=False)
    other = world.second_account()
    pay = payment_obj(
        ref("pi"), status=PaymentStatus.SUCCEEDED, amount=5000, gift_id=None,
        attempt_id=gift.attempt_id, created_at=world.clock.now(),
    )  # fmt: skip
    delivery = world.factory.processors[other].emit("payment_intent.succeeded", pay)
    world.receive(delivery, account_id=other)
    assert [u[1:] for u in world.unmatched()] == [("unknown_reference", None)]
    assert not _held(world, gift)


def test_a_second_payment_for_a_paid_gift_is_not_held(world: World) -> None:
    """A paid gift cannot be tried again anyway: only the unmatched payment's alert."""
    gift = world.charged_gift(method=MethodKind.CARD, status="unknown")
    first = _pay(world, gift, PaymentStatus.SUCCEEDED)
    world.receive(world.processor.emit("payment_intent.succeeded", first))
    second = _pay(world, gift, PaymentStatus.SUCCEEDED)
    world.receive(world.processor.emit("payment_intent.succeeded", second))
    assert world.gift_status(gift.id) == "succeeded"
    assert [u[1] for u in world.unmatched()] == ["duplicate_payment"]
    assert "money_held" not in [a[0] for a in world.outbox.alerts()]
    assert not _held(world, gift)
