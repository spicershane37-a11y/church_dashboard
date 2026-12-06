# SPDX-License-Identifier: AGPL-3.0-or-later
"""The fixes after the Phase 1 review of P07 (``docs/build-notes/reviews/webhooks.md``): late
failures go to the scheduler and never undo the gift (F1, F6), nothing fails silently (F3), no
transaction is held across a processor call (F8), a late success while another attempt is open
(F9), dispute inquiries (F10), a return beyond what is left (F11), and the protections the
review found untested (M06, M11, M20)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from giving.contracts.provider import (
    DisputeState,
    DisputeStatus,
    FailureCode,
    MethodKind,
    PaymentStatus,
    ProviderObject,
    ProviderObjectKind,
    RefundState,
    RefundStatus,
)
from giving.core.errors import ConfigError, Conflict
from giving.core.money import Cents
from giving.db.tx import tenant_tx
from giving.webhooks import WebhookService
from tests.fixtures.factories import insert_attempt, move_gift
from tests.integration.webhooks.conftest import VAULT, Gift, World
from tests.integration.webhooks.fakes import payment_obj, ref, with_payment

pytestmark = pytest.mark.db


def _pay(world: World, gift: Gift, status: PaymentStatus, *, method: MethodKind = MethodKind.CARD,
         attempt_id: object = None, **more: Any) -> ProviderObject:  # fmt: skip
    return payment_obj(ref("pi"), status=status, amount=5000, gift_id=gift.id,
                       attempt_id=attempt_id or gift.attempt_id, created_at=world.clock.now(),
                       method_kind=method, **more)  # fmt: skip


def _service(world: World, **changes: Any) -> WebhookService:
    """The world's service, built again with some neighbours changed."""
    parts: dict[str, Any] = {
        "pool": world.pool, "providers": world.factory, "clock": world.clock, "vault": VAULT,
        "ledger": world.ledger, "checkout": world.checkout, "givers": world.givers,
        "reconcile": world.reconcile, "tenancy": world.tenancy, "enqueue_email": world.outbox,
        "scheduler": world.scheduler,
    }  # fmt: skip
    parts.update(changes)
    return WebhookService(**parts)


class RefusingScheduler:
    """A scheduler whose retry rules refuse (as P06's did on a removed method, review F1).
    It writes first, so the test also proves its savepoint is rolled back."""

    def record_failure(self, conn: Any, gift_id: Any, attempt_id: Any, code: Any, *,
                       at: Any) -> None:  # fmt: skip
        conn.execute("update gifts set next_attempt_on = %s where id = %s",
                     (at.date() + timedelta(days=3), gift_id))  # fmt: skip
        raise Conflict("the retry rules refused")


# --- F1, F6: late failures go to the scheduler, and never undo the gift ----------------------


def test_a_blocking_failure_after_the_giver_removed_the_method_still_fails_the_gift(
    world: World,
) -> None:
    """Review F1 demonstrated: the gift stayed ``processing`` for good. Now the gift and its
    attempt are failed, the giver is told, and the scheduler's rules leave a removed method
    alone and block the schedule. The gift's failure is final, so the officers are told too
    (R1; the scheduler's ``record_failure`` raises it)."""
    gift = world.charged_gift(method=MethodKind.BANK)
    with tenant_tx(world.pool, world.tenant_id) as conn:
        conn.execute("update payment_methods set status = 'removed' where id = %s",
                     (gift.payment_method_id,))  # fmt: skip
    pay = _pay(world, gift, PaymentStatus.FAILED, method=MethodKind.BANK,
               failure_code=FailureCode.ACCOUNT_CLOSED)  # fmt: skip
    delivery = world.processor.emit("payment_intent.payment_failed", pay)
    assert world.receive(delivery).outcome == "applied"
    assert (world.gift_status(gift.id), world.attempt_status(gift.attempt_id)) == (
        "failed", "failed")  # fmt: skip
    assert world.method_status(gift) == "removed"
    assert "gift_failed" in world.outbox.kinds()
    assert world.outbox.alerts() == [("gift_failed_final", str(gift.id))]


def test_a_refusal_by_the_retry_rules_is_alerted_and_never_undoes_the_gifts_move(
    world: World,
) -> None:
    service = _service(world, scheduler=RefusingScheduler())
    gift = world.charged_gift(method=MethodKind.BANK)
    pay = _pay(world, gift, PaymentStatus.FAILED, method=MethodKind.BANK,
               failure_code=FailureCode.INSUFFICIENT_FUNDS)  # fmt: skip
    delivery = world.processor.emit("payment_intent.payment_failed", pay)
    reply = service.receive(world.tenant_id, world.account_id, delivery.body, delivery.headers)
    assert reply.outcome == "applied"
    assert world.gift_status(gift.id) == "failed"
    assert world.one("select next_attempt_on from gifts where id = %s", gift.id) is None
    assert world.outbox.alerts() == [("event_failed", delivery.event_id)]


def test_the_retry_rules_are_the_schedulers_alone(world: World) -> None:
    """Decision 7, review F6: P07 asks the scheduler; it never sets a retry date itself."""
    gift = world.charged_gift(method=MethodKind.BANK)
    pay = _pay(world, gift, PaymentStatus.FAILED, method=MethodKind.BANK,
               failure_code=FailureCode.INSUFFICIENT_FUNDS)  # fmt: skip
    service = _service(world, scheduler=RefusingScheduler())
    delivery = world.processor.emit("payment_intent.payment_failed", pay)
    service.receive(world.tenant_id, world.account_id, delivery.body, delivery.headers)
    assert "set_next_attempt" not in world.ledger.calls


def test_webhooks_are_never_built_without_the_scheduler(world: World) -> None:
    """Integration-seams 6.5: the scheduler is required. A service that could meet a late
    failure or an unusable method with nobody to apply the retry and block rules refuses to
    start instead (it used to alert such events at run time)."""
    with pytest.raises(ConfigError, match="scheduler"):
        _service(world, scheduler=None)
    assert _service(world)._applier._scheduler is world.scheduler


# --- F3: a failed event is never silent --------------------------------------------------------


def test_a_failed_event_alerts_the_officers_once(world: World) -> None:
    gift = world.charged_gift(method=MethodKind.CARD)
    other = world.charged_gift(method=MethodKind.CARD)
    pay = _pay(world, gift, PaymentStatus.SUCCEEDED, attempt_id=other.attempt_id)
    delivery = world.processor.emit("payment_intent.succeeded", pay)
    assert world.receive(delivery).outcome == "failed"
    assert world.outbox.alerts() == [("event_failed", delivery.event_id)]
    world.receive(world.processor.deliver(world.processor.events[-1]))  # a repeat
    assert world.outbox.alerts() == [("event_failed", delivery.event_id)]


def test_an_object_the_processor_no_longer_has_fails_at_once_and_alerts(world: World) -> None:
    delivery = world.processor.announce("charge.refunded", ProviderObjectKind.REFUND, ref("re"))
    reply = world.receive(delivery)
    assert (reply.status_code, reply.outcome) == (200, "failed")
    assert world.outbox.alerts() == [("event_failed", delivery.event_id)]


def test_an_event_still_waiting_after_its_tries_is_failed_and_alerted(world: World) -> None:
    gift = world.charged_gift(method=MethodKind.CARD)
    delivery = world.processor.emit(
        "payment_intent.succeeded", _pay(world, gift, PaymentStatus.SUCCEEDED)
    )
    world.processor.down = True
    replies = [world.receive(delivery) for _ in range(10)]
    assert [r.status_code for r in replies] == [503] * 9 + [200]
    assert replies[-1].outcome == "failed"
    assert world.outbox.alerts() == [("event_failed", delivery.event_id)]
    world.processor.down = False
    assert world.receive(delivery).outcome == "failed"  # final: answered from the record


# --- F8: no transaction is held across a processor call ----------------------------------------


def test_nothing_is_locked_while_the_processor_is_asked(world: World) -> None:
    """Review F8: while the processor answers, another connection can lock our event row and
    the gift (``nowait`` would fail at once on a lock held across the call)."""
    gift = world.charged_gift(method=MethodKind.CARD)
    pay = _pay(world, gift, PaymentStatus.SUCCEEDED)
    delivery = world.processor.emit("payment_intent.succeeded", pay)
    seen: list[tuple[Any, ...]] = []

    def probe() -> None:
        with tenant_tx(world.pool, world.tenant_id) as conn:
            event = conn.execute("select outcome from provider_events where event_id = %s"
                                 " for update nowait", (delivery.event_id,)).fetchone()  # fmt: skip
            row = conn.execute("select status from gifts where id = %s for update nowait",
                               (gift.id,)).fetchone()  # fmt: skip
        seen.append((event, row))

    world.processor.on_fetch = probe
    assert world.receive(delivery).outcome == "applied"
    assert seen == [(("received",), ("processing",))]


def test_an_event_finished_by_another_delivery_while_we_fetched_is_not_applied_again(
    world: World,
) -> None:
    """Between our two transactions another delivery of the same event may finish it; the
    second transaction re-locks the row and stops there (review F8)."""
    gift = world.charged_gift(method=MethodKind.CARD)
    delivery = world.processor.emit(
        "payment_intent.succeeded", _pay(world, gift, PaymentStatus.SUCCEEDED)
    )
    inner: list[Any] = []

    def the_other_delivery() -> None:
        world.processor.on_fetch = None
        inner.append(world.receive(delivery))

    world.processor.on_fetch = the_other_delivery
    outer = world.receive(delivery)
    assert (inner[0].outcome, outer.outcome) == ("applied", "applied")
    assert world.event_row(delivery.event_id) == ("applied", 1, True)
    assert world.processor.fetches == [delivery.event_id] * 2


# --- F9: a late success of a finished attempt while another is open ----------------------------


def test_a_late_success_of_an_old_attempt_while_another_is_open_is_unmatched(
    world: World,
) -> None:
    gift = world.charged_gift(method=MethodKind.CARD, status="unknown")
    first = _pay(world, gift, PaymentStatus.REQUIRES_ACTION)
    world.receive(world.processor.emit("payment_intent.requires_action", first))
    with tenant_tx(world.pool, world.tenant_id) as conn:
        conn.execute("update gifts set next_attempt_on = null where id = %s", (gift.id,))
        second = insert_attempt(conn, world.tenant_id, gift.id, world.clock)
        conn.execute("update gift_attempts set status = 'processing' where id = %s", (second,))
        move_gift(conn, gift.id, "processing", world.clock, reason="processor_accepted",
                  attempt_id=second)  # fmt: skip
    late = with_payment(first, status=PaymentStatus.SUCCEEDED)  # the giver authenticated late
    assert world.receive(world.processor.emit("payment_intent.succeeded", late)).outcome == (
        "applied")  # fmt: skip
    assert world.gift_status(gift.id) == "processing"
    assert world.attempt_status(second) == "processing"
    assert world.unmatched() == [(late.ref, "duplicate_payment", gift.id)]
    # The first attempt's ``requires_action`` was a final failure for the scheduler (its
    # payment blocks a new attempt, ledger M2), alerted under R1; then the unmatched payment.
    assert [a for a, _ in world.outbox.alerts()] == ["gift_failed_final", "unmatched_payment"]


def test_a_late_success_of_the_only_attempt_still_succeeds_the_gift(world: World) -> None:
    gift = world.charged_gift(method=MethodKind.CARD, status="unknown")
    first = _pay(world, gift, PaymentStatus.REQUIRES_ACTION)
    world.receive(world.processor.emit("payment_intent.requires_action", first))
    late = with_payment(first, status=PaymentStatus.SUCCEEDED)
    world.receive(world.processor.emit("payment_intent.succeeded", late))
    assert world.gift_status(gift.id) == "succeeded"
    # Integration-seams 6.2 (migration 0004): the attempt moves with its gift.
    assert world.attempt_status(gift.attempt_id) == "succeeded"
    assert world.unmatched() == []


def test_a_payment_that_needed_the_giver_and_finally_fails_closes_its_attempt(
    world: World,
) -> None:
    """Migration 0004: the attempt that ended ``requires_action`` records its payment's final
    failure; the gift (already failed) and the giver's emails are left as they were."""
    gift = world.charged_gift(method=MethodKind.CARD, status="unknown")
    first = _pay(world, gift, PaymentStatus.REQUIRES_ACTION)
    world.receive(world.processor.emit("payment_intent.requires_action", first))
    alerts = world.outbox.alerts()
    failed = with_payment(first, status=PaymentStatus.FAILED, failure_code=FailureCode.OTHER)
    delivery = world.processor.emit("payment_intent.payment_failed", failed)
    assert world.receive(delivery).outcome == "applied"
    assert world.attempt_status(gift.attempt_id) == "failed"
    assert world.gift_status(gift.id) == "failed"
    assert world.outbox.alerts() == alerts
    again = world.processor.emit("payment_intent.payment_failed", failed)
    assert world.receive(again).outcome == "ignored"  # nothing left to close


# --- F10: an inquiry takes no money --------------------------------------------------------------


def _dispute(world: World, payment_ref: str, status: DisputeStatus, dispute_ref: str, *,
             withdrawn: bool) -> ProviderObject:  # fmt: skip
    return ProviderObject(kind=ProviderObjectKind.DISPUTE, ref=dispute_ref, dispute=DisputeState(
        dispute_ref=dispute_ref, payment_ref=payment_ref, amount_cents=Cents(5000), status=status,
        created_at=world.clock.now(), funds_withdrawn=withdrawn))  # fmt: skip


def _succeeded(world: World, method: MethodKind = MethodKind.CARD) -> tuple[Gift, ProviderObject]:
    gift = world.charged_gift(method=method)
    pay = _pay(world, gift, PaymentStatus.SUCCEEDED, method=method)
    assert world.receive(world.processor.emit("payment_intent.succeeded", pay)).outcome == (
        "applied")  # fmt: skip
    return gift, pay


@pytest.mark.parametrize("status", [DisputeStatus.INQUIRY, DisputeStatus.PREVENTED])
def test_a_dispute_that_took_no_money_is_not_booked(world: World, status: DisputeStatus) -> None:
    _, pay = _succeeded(world)
    du = ref("du")
    inquiry = _dispute(world, pay.ref, status, du, withdrawn=False)
    assert world.receive(world.processor.emit("charge.dispute.created", inquiry)).outcome == (
        "ignored")  # fmt: skip
    assert world.adjustments() == []
    taken = _dispute(world, pay.ref, DisputeStatus.OPEN, du, withdrawn=True)
    world.receive(world.processor.emit("charge.dispute.funds_withdrawn", taken))
    assert world.adjustments() == [("dispute", -5000)]


# --- F11: a return beyond what is left after refunds -------------------------------------------


def test_a_return_after_a_partial_refund_is_alerted_and_the_gift_stays(world: World) -> None:
    gift, pay = _succeeded(world, MethodKind.BANK)
    r = ref("re")
    refund = ProviderObject(kind=ProviderObjectKind.REFUND, ref=r, refund=RefundState(
        refund_ref=r, payment_ref=pay.ref, amount_cents=Cents(2000),
        status=RefundStatus.SUCCEEDED, created_at=world.clock.now()))  # fmt: skip
    world.receive(world.processor.emit("charge.refunded", refund))
    returned = with_payment(pay, returned_after_success=True)
    delivery = world.processor.emit("charge.failed", returned)
    assert world.receive(delivery).outcome == "ignored"
    assert world.gift_status(gift.id) == "succeeded"
    assert world.adjustments() == [("refund", -2000)]
    assert world.outbox.alerts() == [("event_failed", delivery.event_id)]


# --- Decision 6: the amount is checked for a gift found by its payment too ---------------------


def test_a_known_payment_of_another_amount_is_unmatched(world: World) -> None:
    gift = world.charged_gift(method=MethodKind.BANK)
    processing = _pay(world, gift, PaymentStatus.PROCESSING, method=MethodKind.BANK)
    with tenant_tx(world.pool, world.tenant_id) as conn:
        conn.execute("update gifts set payment_ref = %s where id = %s", (processing.ref, gift.id))
    settled = with_payment(processing, status=PaymentStatus.SUCCEEDED, amount_cents=Cents(4000))
    world.receive(world.processor.emit("payment_intent.succeeded", settled))
    assert world.gift_status(gift.id) == "processing"
    assert world.unmatched() == [(settled.ref, "amount_differs", gift.id)]


# --- The protections the review found untested -----------------------------------------------


def test_another_gifts_attempt_is_never_touched(world: World) -> None:
    """M06: the attempt must be this gift's; another gift's attempt is not even finished
    for a moment (the database would also refuse the gift's move, but too late)."""
    gift = world.charged_gift(method=MethodKind.CARD)
    other = world.charged_gift(method=MethodKind.CARD)
    pay = _pay(world, gift, PaymentStatus.SUCCEEDED, attempt_id=other.attempt_id)
    assert world.receive(world.processor.emit("payment_intent.succeeded", pay)).outcome == (
        "failed")  # fmt: skip
    assert not any(c.startswith("finish_attempt") for c in world.ledger.calls)


def test_a_bank_payments_fee_never_goes_to_the_card_rate_check(world: World) -> None:
    """M11: ``observe_payment_fee`` judges card payments; a bank fee is never sent."""
    gift = world.charged_gift(method=MethodKind.BANK)
    pay = _pay(world, gift, PaymentStatus.SUCCEEDED, method=MethodKind.BANK, fee_cents=Cents(40))
    assert world.receive(world.processor.emit("payment_intent.succeeded", pay)).outcome == (
        "applied")  # fmt: skip
    assert world.gift_status(gift.id) == "succeeded"
    assert world.reconcile.observed == []


def test_a_retry_after_a_failure_we_applied_can_still_succeed(world: World) -> None:
    """M20: the payment's facts go with a move to ``succeeded`` only. Had the failed payment
    been recorded on the gift, the retry's own payment would be "another payment" and the
    money would be refused as a duplicate."""
    gift = world.charged_gift(method=MethodKind.BANK)
    failed = _pay(world, gift, PaymentStatus.FAILED, method=MethodKind.BANK,
                  failure_code=FailureCode.INSUFFICIENT_FUNDS)  # fmt: skip
    world.receive(world.processor.emit("payment_intent.payment_failed", failed))
    assert world.one("select payment_ref from gifts where id = %s", gift.id) is None
    with tenant_tx(world.pool, world.tenant_id) as conn:
        conn.execute("update gifts set next_attempt_on = null where id = %s", (gift.id,))
        second = insert_attempt(conn, world.tenant_id, gift.id, world.clock)
        conn.execute("update gift_attempts set status = 'processing' where id = %s", (second,))
        move_gift(conn, gift.id, "processing", world.clock, reason="processor_accepted",
                  attempt_id=second)  # fmt: skip
    retry = _pay(world, gift, PaymentStatus.SUCCEEDED, method=MethodKind.BANK, attempt_id=second)
    world.receive(world.processor.emit("payment_intent.succeeded", retry))
    assert world.gift_status(gift.id) == "succeeded"
    assert world.unmatched() == []
