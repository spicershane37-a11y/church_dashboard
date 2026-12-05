# SPDX-License-Identifier: AGPL-3.0-or-later
"""Refunds, disputes and payments that are no gift's (decision D20; review H3, H8)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from giving.contracts.provider import (
    CheckoutStatus,
    DisputeState,
    DisputeStatus,
    MethodKind,
    PaymentStatus,
    ProviderObject,
    ProviderObjectKind,
    RefundState,
    RefundStatus,
)
from giving.core.money import Cents
from giving.db.tx import tenant_tx
from tests.fixtures.factories import move_gift
from tests.integration.webhooks.conftest import Gift, World, new_gift_id
from tests.integration.webhooks.fakes import checkout_obj, payment_obj, ref, with_payment

pytestmark = pytest.mark.db


def _succeeded(world: World, *, method: MethodKind = MethodKind.CARD) -> tuple[Gift, str]:
    gift = world.charged_gift(method=method)
    pay = payment_obj(ref("pi"), status=PaymentStatus.SUCCEEDED, amount=5000, gift_id=gift.id,
                      attempt_id=gift.attempt_id, created_at=world.clock.now(),
                      method_kind=method)  # fmt: skip
    assert world.receive(world.processor.emit("payment_intent.succeeded", pay)).outcome == (
        "applied")  # fmt: skip
    return gift, pay.ref


def _refund(world: World, payment_ref: str, status: RefundStatus, amount: int = 2000,
            refund_ref: str | None = None) -> ProviderObject:  # fmt: skip
    r = refund_ref or ref("re")
    return ProviderObject(kind=ProviderObjectKind.REFUND, ref=r, refund=RefundState(
        refund_ref=r, payment_ref=payment_ref, amount_cents=Cents(amount), status=status,
        created_at=world.clock.now()))  # fmt: skip


def _dispute(world: World, payment_ref: str, status: DisputeStatus,
             dispute_ref: str) -> ProviderObject:  # fmt: skip
    return ProviderObject(kind=ProviderObjectKind.DISPUTE, ref=dispute_ref, dispute=DisputeState(
        dispute_ref=dispute_ref, payment_ref=payment_ref, amount_cents=Cents(5000), status=status,
        created_at=world.clock.now()))  # fmt: skip


# --- Refunds and disputes --------------------------------------------------------------------


@pytest.mark.parametrize("status", [RefundStatus.PENDING, RefundStatus.SUCCEEDED])
def test_a_refund_made_in_the_dashboard_is_recorded_once(
    world: World, status: RefundStatus
) -> None:
    gift, payment_ref = _succeeded(world)
    refund = _refund(world, payment_ref, status)
    assert world.receive(world.processor.emit("charge.refunded", refund)).outcome == "applied"
    assert world.receive(world.processor.emit("refund.updated", refund)).outcome == "ignored"
    assert world.adjustments() == [("refund", -2000)]
    assert world.gift_status(gift.id) == "succeeded"
    assert world.one("select amount_cents from gifts where id = %s", gift.id) == 5000


@pytest.mark.parametrize("status", [RefundStatus.FAILED, RefundStatus.CANCELED])
def test_a_refund_that_failed_is_recorded_with_its_reversal(
    world: World, status: RefundStatus
) -> None:
    _, payment_ref = _succeeded(world)
    refund_ref = ref("re")
    first = _refund(world, payment_ref, RefundStatus.SUCCEEDED, refund_ref=refund_ref)
    world.receive(world.processor.emit("charge.refunded", first))
    later = _refund(world, payment_ref, status, refund_ref=refund_ref)
    assert world.receive(world.processor.emit("charge.refund.updated", later)).outcome == "applied"
    assert world.adjustments() == [("refund", -2000), ("refund_reversal", 2000)]


def test_a_failed_refund_seen_only_at_the_end_still_nets_to_zero(world: World) -> None:
    _, payment_ref = _succeeded(world)
    failed = _refund(world, payment_ref, RefundStatus.FAILED)
    world.receive(world.processor.emit("charge.refund.updated", failed))
    assert world.adjustments() == [("refund", -2000), ("refund_reversal", 2000)]


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (DisputeStatus.OPEN, [("dispute", -5000)]),
        (DisputeStatus.LOST, [("dispute", -5000)]),
        (DisputeStatus.WON, [("dispute", -5000), ("dispute_reversal", 5000)]),
    ],
)
def test_a_dispute_is_recorded_by_its_current_state(
    world: World, status: DisputeStatus, expected: list[tuple[str, int]]
) -> None:
    _, payment_ref = _succeeded(world)
    dispute = _dispute(world, payment_ref, status, ref("du"))
    assert world.receive(world.processor.emit("charge.dispute.updated", dispute)).outcome == (
        "applied")  # fmt: skip
    assert world.adjustments() == expected
    assert world.receive(world.processor.emit("charge.dispute.closed", dispute)).outcome == (
        "ignored")  # fmt: skip


def test_a_refund_arriving_before_its_payment_applies_the_payment_first(world: World) -> None:
    gift = world.charged_gift(method=MethodKind.CARD)
    pay = payment_obj(ref("pi"), status=PaymentStatus.SUCCEEDED, amount=5000, gift_id=gift.id,
                      attempt_id=gift.attempt_id, created_at=world.clock.now())  # fmt: skip
    world.processor.put(pay)  # its own event has not come (yet)
    refund = _refund(world, pay.ref, RefundStatus.SUCCEEDED)
    assert world.receive(world.processor.emit("charge.refunded", refund)).outcome == "applied"
    assert world.gift_status(gift.id) == "succeeded"
    assert world.adjustments() == [("refund", -2000)]
    assert world.outbox.kinds() == ["gift_receipt"]


def test_a_correction_for_a_gift_still_processing_waits_then_fails(world: World) -> None:
    gift = world.charged_gift(method=MethodKind.BANK)
    pay = payment_obj(ref("pi"), status=PaymentStatus.PROCESSING, amount=5000, gift_id=gift.id,
                      attempt_id=gift.attempt_id, created_at=world.clock.now(),
                      method_kind=MethodKind.BANK)  # fmt: skip
    world.processor.put(pay)
    dispute = _dispute(world, pay.ref, DisputeStatus.OPEN, ref("du"))
    delivery = world.processor.emit("charge.dispute.created", dispute)
    assert world.receive(delivery).status_code == 503
    assert world.gift_status(gift.id) == "processing"  # the payment's own apply rolled back
    world.clock.advance(timedelta(hours=2))
    assert world.receive(world.processor.deliver(world.processor.events[-1])).outcome == "failed"
    assert world.adjustments() == []


def test_a_correction_larger_than_the_gift_fails_and_the_event_is_still_recorded(
    world: World,
) -> None:
    """The database refuses the adjustment; the savepoint keeps the transaction usable so
    the event's outcome is still written."""
    _, payment_ref = _succeeded(world)
    refund = _refund(world, payment_ref, RefundStatus.SUCCEEDED, amount=9000)
    delivery = world.processor.emit("charge.refunded", refund)
    reply = world.receive(delivery)
    assert (reply.status_code, reply.outcome) == (200, "failed")
    assert world.event_row(delivery.event_id) == ("failed", 1, True)
    assert world.adjustments() == []


# --- Payments that are no gift's -------------------------------------------------------------


def _alerts(world: World) -> list[dict[str, object]]:
    return [e.params for e in world.outbox.emails if e.kind == "officer_alert"]


def test_a_second_payment_for_one_gift_is_unmatched_and_the_officers_are_told(
    world: World,
) -> None:
    """Two tabs: the gift already has its payment; the second becomes an unmatched payment,
    once, with one alert."""
    gift, first_ref = _succeeded(world)
    second = payment_obj(ref("pi"), status=PaymentStatus.SUCCEEDED, amount=5000,
                         gift_id=gift.id, attempt_id=gift.attempt_id,
                         created_at=world.clock.now())  # fmt: skip
    assert world.receive(world.processor.emit("payment_intent.succeeded", second)).outcome == (
        "applied")  # fmt: skip
    assert world.receive(world.processor.emit("charge.succeeded", second)).outcome == "ignored"
    assert world.unmatched() == [(second.ref, "duplicate_payment", gift.id)]
    row_id = world.one("select id from unmatched_payments where payment_ref = %s", second.ref)
    assert _alerts(world) == [  # contract-gaps 17: the subject is the unmatched row's id
        {"alert": "unmatched_payment", "subject_id": str(row_id), "day": "2026-12-01"}
    ]
    assert world.one("select payment_ref from gifts where id = %s", gift.id) == first_ref
    refund = _refund(world, second.ref, RefundStatus.SUCCEEDED, amount=5000)
    assert world.receive(world.processor.emit("charge.refunded", refund)).outcome == "ignored"
    dispute = _dispute(world, second.ref, DisputeStatus.OPEN, ref("du"))
    assert world.receive(world.processor.emit("charge.dispute.created", dispute)).outcome == (
        "ignored")  # fmt: skip
    assert world.adjustments() == []


def test_a_second_payment_on_an_open_checkout_goes_to_the_same_place(world: World) -> None:
    gift = world.checkout_gift()
    first = payment_obj(ref("pi"), status=PaymentStatus.SUCCEEDED, amount=5000, gift_id=gift.id,
                        attempt_id=gift.attempt_id, created_at=world.clock.now())  # fmt: skip
    world.processor.put(first)
    world.receive(world.processor.emit("checkout.session.completed", checkout_obj(
        gift.checkout_ref or "", gift_id=gift.id, status=CheckoutStatus.COMPLETE, amount=5000,
        payment_ref=first.ref)))  # fmt: skip
    twice = payment_obj(ref("pi"), status=PaymentStatus.SUCCEEDED, amount=5000, gift_id=gift.id,
                        attempt_id=gift.attempt_id, created_at=world.clock.now())  # fmt: skip
    world.receive(world.processor.emit("payment_intent.succeeded", twice))
    assert world.unmatched() == [(twice.ref, "duplicate_payment", gift.id)]


@pytest.mark.parametrize(
    "reference",
    [
        pytest.param(None, id="no-reference"),
        pytest.param("not-an-id", id="not-one-of-our-ids"),
    ],
)
def test_a_payment_naming_nothing_of_ours_is_unmatched(world: World, reference: str | None) -> None:
    pay = payment_obj(ref("pi"), status=PaymentStatus.SUCCEEDED, amount=1234,
                      gift_id=reference, attempt_id=None, created_at=world.clock.now())  # fmt: skip
    assert world.receive(world.processor.emit("payment_intent.succeeded", pay)).status_code == 200
    assert world.unmatched() == [(pay.ref, "unknown_reference", None)]
    assert len(_alerts(world)) == 1


def test_a_payment_for_a_gift_that_never_appears_is_unmatched_after_the_grace(
    world: World,
) -> None:
    pay = payment_obj(ref("pi"), status=PaymentStatus.SUCCEEDED, amount=5000,
                      gift_id=new_gift_id(), attempt_id=None,
                      created_at=world.clock.now())  # fmt: skip
    delivery = world.processor.emit("payment_intent.succeeded", pay)
    assert world.receive(delivery).status_code == 503
    world.clock.advance(timedelta(hours=1))
    assert world.receive(world.processor.deliver(world.processor.events[-1])).status_code == 200
    assert world.unmatched() == [(pay.ref, "unknown_reference", None)]


def test_a_payment_naming_another_churchs_gift_is_not_applied_to_it(
    world: World, other_world: World
) -> None:
    theirs = other_world.charged_gift(method=MethodKind.CARD)
    pay = payment_obj(ref("pi"), status=PaymentStatus.SUCCEEDED, amount=5000, gift_id=theirs.id,
                      attempt_id=theirs.attempt_id, created_at=world.clock.now())  # fmt: skip
    first = world.processor.emit("payment_intent.succeeded", pay)
    assert world.receive(first).status_code == 503  # perhaps ours, not committed yet
    world.clock.advance(timedelta(hours=2))
    world.receive(world.processor.deliver(world.processor.events[-1]))
    assert world.unmatched() == [(pay.ref, "unknown_reference", None)]
    assert other_world.gift_status(theirs.id) == "processing"
    assert other_world.unmatched() == []


def test_a_payment_on_another_account_naming_our_gift_is_unmatched(world: World) -> None:
    gift = world.charged_gift(method=MethodKind.CARD)
    second = world.second_account()
    processor = world.factory.processors[second]
    pay = payment_obj(ref("pi"), status=PaymentStatus.SUCCEEDED, amount=5000, gift_id=gift.id,
                      attempt_id=gift.attempt_id, created_at=world.clock.now())  # fmt: skip
    world.receive(processor.emit("payment_intent.succeeded", pay), account_id=second)
    assert world.unmatched() == [(pay.ref, "unknown_reference", None)]
    assert world.gift_status(gift.id) == "processing"


def test_a_payment_of_another_amount_is_unmatched(world: World) -> None:
    gift = world.charged_gift(method=MethodKind.CARD)
    pay = payment_obj(ref("pi"), status=PaymentStatus.SUCCEEDED, amount=5001, gift_id=gift.id,
                      attempt_id=gift.attempt_id, created_at=world.clock.now())  # fmt: skip
    world.receive(world.processor.emit("payment_intent.succeeded", pay))
    assert world.unmatched() == [(pay.ref, "amount_differs", gift.id)]
    assert world.gift_status(gift.id) == "processing"


def test_money_for_a_cancelled_gift_is_unmatched(world: World) -> None:
    gift = world.charged_gift(method=MethodKind.CARD, status="unknown")
    with tenant_tx(world.pool, world.tenant_id) as conn:
        conn.execute("update gift_attempts set status = 'not_sent', finished_at = %s"
                     " where id = %s", (world.clock.now(), gift.attempt_id))  # fmt: skip
        move_gift(conn, gift.id, "cancelled", world.clock, reason="schedule_cancelled")
    pay = payment_obj(ref("pi"), status=PaymentStatus.SUCCEEDED, amount=5000, gift_id=gift.id,
                      attempt_id=gift.attempt_id, created_at=world.clock.now())  # fmt: skip
    world.receive(world.processor.emit("payment_intent.succeeded", pay))
    assert world.unmatched() == [(pay.ref, "gift_cancelled", gift.id)]  # contract-gaps 18


def test_an_unmatched_payment_is_recorded_only_once_it_has_taken_money(world: World) -> None:
    pay = payment_obj(ref("pi"), status=PaymentStatus.PROCESSING, amount=5000, gift_id=None,
                      attempt_id=None, created_at=world.clock.now(),
                      method_kind=MethodKind.BANK)  # fmt: skip
    assert world.receive(world.processor.emit("payment_intent.processing", pay)).outcome == (
        "ignored")  # fmt: skip
    assert world.unmatched() == []
    settled = with_payment(pay, status=PaymentStatus.SUCCEEDED)
    assert world.receive(world.processor.emit("payment_intent.succeeded", settled)).outcome == (
        "applied")  # fmt: skip
    assert len(world.unmatched()) == 1
