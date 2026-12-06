# SPDX-License-Identifier: AGPL-3.0-or-later
"""Held payments of charged gifts (the scheduler's saved charges, and a bank debit held while
still processing), asked about again by ``WebhookService.settle_held`` and released by a
final payment event at once (follow-ups note, item 4). Checkout's held pages are in
``tests/integration/checkout/test_checkout_held_retry.py``."""

from __future__ import annotations

import pytest

from giving.contracts.provider import FailureCode, MethodKind, PaymentStatus, ProviderObject
from giving.contracts.stuck import StuckKind
from giving.core.errors import InvalidInput
from giving.db.stuck import stuck_items
from giving.db.tx import tenant_tx
from giving.webhooks.apply import NeedsFetch
from tests.integration.webhooks.conftest import Gift, World
from tests.integration.webhooks.fakes import payment_obj, ref, with_payment

pytestmark = pytest.mark.db


def _pay(world: World, gift: Gift, status: PaymentStatus, method: MethodKind) -> ProviderObject:
    code = FailureCode.INSUFFICIENT_FUNDS if method is MethodKind.BANK else None
    return payment_obj(ref("pi"), status=status, amount=5000, gift_id=gift.id,
                       attempt_id=gift.attempt_id, created_at=world.clock.now(),
                       method_kind=method,
                       failure_code=code or FailureCode.GENERIC_DECLINE)  # fmt: skip


def held(world: World) -> list[tuple[str, str]]:
    return [
        (str(s), str(t))
        for s, t in world.all(
            "select subject_id, status from stuck_items where kind = 'held_attempt'"
        )
    ]


def hold(world: World, *, method: MethodKind, status: str) -> tuple[Gift, ProviderObject]:
    """A charged gift whose payment failed and could not be shown canceled: held."""
    gift = world.charged_gift(method=method, status=status)
    pay = _pay(world, gift, PaymentStatus.FAILED, method)
    if status == "processing":  # a debit on its way carries its payment (the scheduler's)
        with tenant_tx(world.pool, world.tenant_id) as conn:
            conn.execute(
                "update gift_attempts set payment_ref = %s where id = %s",
                (pay.ref, gift.attempt_id),
            )
    world.processor.cancel_fails = True
    assert world.receive(world.processor.emit("payment_intent.payment_failed", pay)).outcome == (
        "applied")  # fmt: skip
    world.processor.cancel_fails = False
    assert held(world) == [(str(gift.attempt_id), "set_aside")]
    return gift, pay


def test_a_held_saved_charge_is_canceled_by_the_retry_and_released(world: World) -> None:
    gift, pay = hold(world, method=MethodKind.CARD, status="unknown")
    assert world.attempt_status(gift.attempt_id) == "requires_action"
    assert world.service.settle_held(world.tenant_id) == 1
    assert world.processor.fetch_payment(pay.ref).status is PaymentStatus.CANCELED
    assert world.attempt_status(gift.attempt_id) == "failed"  # final: the gift may retry
    assert world.gift_status(gift.id) == "failed"
    assert held(world) == [(str(gift.attempt_id), "resolved")]


def test_a_bank_debit_held_while_processing_fails_as_a_late_failure_once_canceled(
    world: World,
) -> None:
    """Held still ``processing`` (its money might arrive); canceled by the retry, it is final
    with no money taken: the gift fails through the scheduler's rules (decision 7) and the
    giver is told."""
    gift, pay = hold(world, method=MethodKind.BANK, status="processing")
    assert (world.gift_status(gift.id), world.attempt_status(gift.attempt_id)) == (
        "processing", "processing")  # fmt: skip
    assert world.service.settle_held(world.tenant_id) == 1
    assert world.processor.fetch_payment(pay.ref).status is PaymentStatus.CANCELED
    assert (world.gift_status(gift.id), world.attempt_status(gift.attempt_id)) == (
        "failed", "failed")  # fmt: skip
    assert [e.kind for e in world.outbox.emails].count("gift_failed") == 1
    assert held(world) == [(str(gift.attempt_id), "resolved")]
    assert world.service.settle_held(world.tenant_id) == 0


def test_a_cancel_event_releases_a_debit_held_while_processing_at_once(world: World) -> None:
    gift, pay = hold(world, method=MethodKind.BANK, status="processing")
    canceled = with_payment(pay, status=PaymentStatus.CANCELED)
    assert world.receive(world.processor.emit("payment_intent.canceled", canceled)).outcome == (
        "applied")  # fmt: skip
    assert (world.gift_status(gift.id), world.attempt_status(gift.attempt_id)) == (
        "failed", "failed")  # fmt: skip
    assert held(world) == [(str(gift.attempt_id), "resolved")]  # before any self-check


def test_a_late_success_event_releases_a_held_charge_at_once(world: World) -> None:
    gift, pay = hold(world, method=MethodKind.CARD, status="unknown")
    late = with_payment(pay, status=PaymentStatus.SUCCEEDED, failure_code=None)
    assert world.receive(world.processor.emit("payment_intent.succeeded", late)).outcome == (
        "applied")  # fmt: skip
    assert world.gift_status(gift.id) == "succeeded"
    assert held(world) == [(str(gift.attempt_id), "resolved")]


def test_a_held_payment_still_failing_stays_held_and_charges_nothing(world: World) -> None:
    gift, pay = hold(world, method=MethodKind.CARD, status="unknown")
    world.processor.cancel_fails = True
    before = world.all("select count(*) from gift_attempts")
    assert world.service.settle_held(world.tenant_id) == 0
    assert world.attempt_status(gift.attempt_id) == "requires_action"
    assert held(world) == [(str(gift.attempt_id), "set_aside")]
    assert world.all("select count(*) from gift_attempts") == before
    assert world.processor.fetch_payment(pay.ref).status is PaymentStatus.FAILED


def test_an_item_whose_attempt_is_already_final_is_released_without_asking(
    world: World,
) -> None:
    gift, _ = hold(world, method=MethodKind.CARD, status="unknown")
    world.processor.down = True  # nothing is asked of the processor
    with tenant_tx(world.pool, world.tenant_id) as conn:  # an officer settled it meanwhile
        conn.execute("update gift_attempts set status = 'failed' where id = %s", (gift.attempt_id,))
    assert world.service.settle_held(world.tenant_id) == 1
    assert held(world) == [(str(gift.attempt_id), "resolved")]


def test_a_held_attempt_naming_no_payment_stays_held_for_a_person(world: World) -> None:
    gift = world.charged_gift(method=MethodKind.BANK, status="processing")
    pay = _pay(world, gift, PaymentStatus.FAILED, MethodKind.BANK)
    world.processor.cancel_fails = True
    world.receive(world.processor.emit("payment_intent.payment_failed", pay))
    world.processor.down = True  # nothing is asked of the processor
    assert world.service.settle_held(world.tenant_id) == 0
    assert held(world) == [(str(gift.attempt_id), "set_aside")]
    assert (
        world.one("select last_error_code from stuck_items where kind = 'held_attempt'")
        == "cancel_retried"
    )


def test_a_held_payment_whose_state_needs_more_stays_held(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defensive: should applying the payment ever ask for another object, the item is left
    held for the next day rather than guessed at."""
    gift, _ = hold(world, method=MethodKind.CARD, status="unknown")

    def needs_more(*args: object, **kwargs: object) -> None:
        raise NeedsFetch(("checkout", "cs_FAKE000001"))

    monkeypatch.setattr(world.service._applier, "apply_payment", needs_more)
    assert world.service.settle_held(world.tenant_id) == 0
    assert world.attempt_status(gift.attempt_id) == "requires_action"
    assert held(world) == [(str(gift.attempt_id), "set_aside")]


def test_the_retry_code_must_be_a_code(world: World) -> None:
    with tenant_tx(world.pool, world.tenant_id) as conn, pytest.raises(InvalidInput):
        stuck_items.due_again(
            conn,
            kind=StuckKind.HELD_ATTEMPT,
            retried_code="Asked again",
            retried_before=world.clock.now(),
        )
