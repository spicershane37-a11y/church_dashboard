# SPDX-License-Identifier: AGPL-3.0-or-later
"""A declined charge is canceled at the processor before its attempt is closed as failed
(lead decision after I1-ops). A failed payment is not final: it can still be confirmed and
take the money. Freeing its gift for a retry with a new payment while the old one can still
succeed is a double charge (R3)."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from giving.contracts.email import TemplateKind
from giving.contracts.provider import FailureCode, PaymentStatus
from tests.integration.scheduler.harness import Scripted, Step, World

D = date(2026, 12, 1)


def _attempts(world: World, gift_id: object) -> list[tuple[str, str | None, str | None]]:
    return [
        (str(r[0]), r[1], r[2])
        for r in world.rows(
            "select status, failure_code, payment_ref from gift_attempts where gift_id = %s"
            " order by attempt_no",
            gift_id,
        )
    ]


def _alerts(world: World, code: str) -> list[str]:
    return [
        str(q.params["subject_id"])
        for q in world.outbox.of(TemplateKind.OFFICER_ALERT)
        if q.params["alert"] == code
    ]


def _decline() -> Scripted:
    return Scripted(Step.DECLINE, FailureCode.INSUFFICIENT_FUNDS)


def test_a_declined_charge_is_canceled_before_its_attempt_closes(world: World) -> None:
    sid = world.schedule(start=D)
    world.provider.queue(_decline(), Scripted(Step.SUCCEED))
    world.run()
    (gift,) = world.gift_ids(sid)
    ((status, code, ref),) = _attempts(world, gift)
    assert (status, code) == ("failed", "insufficient_funds")
    assert world.provider.calls[-1] == f"cancel_payment:{ref}"
    (payment,) = [p for p in world.provider.payments if p.ref == ref]
    assert payment.status is PaymentStatus.CANCELED
    world.go_to(D + timedelta(days=1))
    world.run()  # the retry, with a new payment
    assert [a[0] for a in _attempts(world, gift)] == ["failed", "succeeded"]
    world.assert_never_charged_twice()


def test_a_decline_whose_cancel_is_not_answered_holds_the_gift_and_nothing_retries(
    world: World,
) -> None:
    """The protection proved by removal: without the cancel, the old payment is confirmed
    later and the retry's new payment is taken too."""
    sid = world.schedule(start=D)
    world.provider.cancels_fail = 1
    world.provider.queue(_decline(), Scripted(Step.SUCCEED))
    world.run()
    (gift,) = world.gift_ids(sid)
    ((status, code, ref),) = _attempts(world, gift)
    assert (status, code) == ("requires_action", "insufficient_funds")  # still blocking
    assert world.gifts(sid) == [(D, "failed")]
    attempt_id = world.one("select id from gift_attempts where gift_id = %s", gift)
    assert _alerts(world, "item_set_aside") == [str(attempt_id)]
    # Listed as set aside at once, so the daily self-check counts it (join note, item 4).
    assert world.rows("select subject_id, status from stuck_items where kind = 'held_attempt'") == [
        (str(attempt_id), "set_aside")
    ]
    world.provider.confirm_later(ref)  # the old payment is confirmed after all
    for day in range(1, 12):
        world.go_to(D + timedelta(days=day))
        world.run()
    assert len(_attempts(world, gift)) == 1  # no retry, so no second payment
    assert len(world.provider.money_taken(gift)) == 1


def test_a_decline_that_turns_out_to_have_taken_the_money_is_recorded(world: World) -> None:
    sid = world.schedule(start=D)
    world.provider.queue(_decline())
    real = world.provider.cancel_payment

    def confirmed_meanwhile(ref: str) -> object:
        world.provider.confirm_later(ref)
        return real(ref)

    world.provider.cancel_payment = confirmed_meanwhile  # type: ignore[assignment,method-assign]
    world.run()
    (gift,) = world.gift_ids(sid)
    assert [a[0] for a in _attempts(world, gift)] == ["succeeded"]
    assert world.gifts(sid) == [(D, "succeeded")]
    assert world.outbox.of(TemplateKind.GIFT_FAILED) == []


@pytest.mark.parametrize("cancel_says", [PaymentStatus.PROCESSING, PaymentStatus.FAILED])
def test_a_cancel_that_does_not_end_the_payment_is_not_taken_as_one(
    world: World, cancel_says: PaymentStatus
) -> None:
    sid = world.schedule(start=D)
    world.provider.queue(Scripted(Step.DECLINE, FailureCode.GENERIC_DECLINE))

    def answered(ref: str) -> object:
        (payment,) = [p for p in world.provider.payments if p.ref == ref]
        payment.status = cancel_says
        return payment.state()

    world.provider.cancel_payment = answered  # type: ignore[assignment,method-assign]
    world.run()
    (gift,) = world.gift_ids(sid)
    expected = "processing" if cancel_says is PaymentStatus.PROCESSING else "requires_action"
    assert [a[0] for a in _attempts(world, gift)] == [expected]


def test_a_decline_with_no_payment_needs_no_cancel(world: World) -> None:
    from giving.contracts.provider import ChargeResult, ChargeStatus
    from giving.scheduler.charging import Answer, close_failed

    result = ChargeResult(ChargeStatus.FAILED, None, FailureCode.GENERIC_DECLINE)
    assert close_failed(world.provider, None, None, result) == Answer(result)  # type: ignore[arg-type]
    assert world.provider.calls == []


@pytest.mark.parametrize("taken_meanwhile", [False, True])
def test_a_found_payment_that_failed_is_canceled_by_the_resolver(
    world: World, taken_meanwhile: bool
) -> None:
    """After the replay window the resolver looks the payment up; one found failed is
    canceled before the attempt closes. If the cancel shows another amount was taken, the
    answer is not guessed: a person decides."""
    sid = world.schedule(start=D)
    world.provider.queue(Scripted(Step.TIMEOUT_AFTER_CHARGE))
    world.run()
    (gift,) = world.gift_ids(sid)
    (payment,) = world.provider.payments
    payment.status, payment.failure_code = PaymentStatus.FAILED, FailureCode.GENERIC_DECLINE
    if taken_meanwhile:
        real = world.provider.cancel_payment

        def other_amount(ref: str) -> object:
            payment.status, payment.amount_cents = PaymentStatus.SUCCEEDED, 1
            return real(ref)

        world.provider.cancel_payment = other_amount  # type: ignore[assignment,method-assign]
    world.go_to(D + timedelta(days=2))
    world.resolve()
    assert f"cancel_payment:{payment.ref}" in world.provider.calls
    (attempt,) = _attempts(world, gift)
    if taken_meanwhile:
        assert attempt[0] == "unknown"
        needs = world.one("select needs_person from gift_attempts where gift_id = %s", gift)
        assert needs is True
    else:
        assert attempt[:2] == ("failed", "generic_decline")
        assert payment.status is PaymentStatus.CANCELED
