# SPDX-License-Identifier: AGPL-3.0-or-later
"""The retry of held payments (follow-ups note, item 4), on the real stack with
``FakeProvider`` (R6): ``WebhookService.settle_held``, run by the ``held_payments`` job.

A payment is *held* when it failed and could not be shown canceled: its attempt keeps
blocking its gift and it is listed as set aside. The retry asks the processor for the truth
and cancels again; canceled closes the attempt failed (freeing the gift), money taken after
all is recorded, and either way the item is released at once. It never creates a charge. A
final payment event releases the item at once too, not only the next daily self-check."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from giving.contracts.fake_provider import Fault
from giving.contracts.ledger import GiftStatus
from tests.integration.checkout.support import Giving
from tests.integration.checkout.test_checkout_failed_page import (
    attempt_id,
    attempt_of,
    back,
    deliver,
    failed_before_the_page,
    gift_status,
    giver_told,
    held,
)

pytestmark = pytest.mark.db


def held_gift(giving: Giving) -> tuple[Any, str, str]:
    """A one-time bank gift whose debit failed and whose cancel was not confirmed: held."""
    gift_id, payment_ref, _ = failed_before_the_page(giving)
    giving.fake.inject(Fault.CANCEL_FAILS)
    back(giving, gift_id)
    attempt = attempt_id(giving, gift_id)
    assert (attempt, "set_aside") in held(giving)
    return gift_id, payment_ref, attempt


def settle(giving: Giving) -> int:
    return giving.stack.webhooks.settle_held(giving.church.tenant_id)


def code_of(giving: Giving, attempt: str) -> str:
    ((code,),) = giving.rows(
        "select last_error_code from stuck_items where kind = 'held_attempt' and subject_id = %s",
        attempt,
    )
    return str(code)


def charges(giving: Giving) -> int:
    ((count,),) = giving.rows("select count(*) from gift_attempts")
    return int(count)


def test_a_held_payment_is_canceled_at_the_next_run_and_released(
    giving: Giving, monkeypatch: pytest.MonkeyPatch
) -> None:
    gift_id, payment_ref, attempt = held_gift(giving)
    asked: list[str] = []
    for name in ("fetch_payment", "cancel_payment"):
        original = getattr(giving.fake, name)

        def watched(*args: Any, _name: str = name, _original: Any = original) -> Any:
            asked.append(_name)
            return _original(*args)

        monkeypatch.setattr(giving.fake, name, watched)
    before = charges(giving)
    assert settle(giving) == 1
    assert asked == ["fetch_payment", "cancel_payment"]  # the truth first, then the cancel
    assert giving.fake.fetch_payment(payment_ref).status.value == "canceled"
    assert attempt_of(giving, gift_id) == ("failed", "account_closed")  # final: freed
    assert gift_status(giving, gift_id) is GiftStatus.FAILED
    assert held(giving) == [(attempt, "resolved")]
    assert giver_told(giving, gift_id) == 1  # told once, when it was held
    assert charges(giving) == before  # never a charge
    asked.clear()
    assert settle(giving) == 0  # nothing left to ask about
    assert asked == []


def test_a_cancel_still_not_confirmed_stays_held_and_is_asked_again_a_day_later(
    giving: Giving, monkeypatch: pytest.MonkeyPatch
) -> None:
    gift_id, _, attempt = held_gift(giving)
    giving.fake.inject(Fault.CANCEL_FAILS)
    assert settle(giving) == 0
    assert attempt_of(giving, gift_id) == ("requires_action", "account_closed")  # still blocking
    assert held(giving) == [(attempt, "set_aside")]
    assert code_of(giving, attempt) == "cancel_retried"
    report = giving.stack.reconciler.run_self_check(giving.church.tenant_id)
    assert f"held_attempt:{attempt}" in {f.subject_id for f in report.findings}  # R1
    reads: list[str] = []
    original = giving.fake.fetch_payment

    def counted(ref: str) -> Any:
        reads.append(ref)
        return original(ref)

    monkeypatch.setattr(giving.fake, "fetch_payment", counted)
    giving.stack.clock.advance(timedelta(hours=23))
    assert settle(giving) == 0
    assert reads == []  # asked at most once a day
    giving.stack.clock.advance(timedelta(hours=1))
    assert settle(giving) == 1
    assert len(reads) == 1
    assert attempt_of(giving, gift_id) == ("failed", "account_closed")
    assert held(giving) == [(attempt, "resolved")]


def test_money_taken_after_all_is_recorded_by_the_retry_and_released(giving: Giving) -> None:
    gift_id, payment_ref, attempt = held_gift(giving)
    giving.fake.confirm_later(payment_ref)  # the bank took it after all; its event is lost
    giving.fake.take_events()
    assert settle(giving) == 1
    assert giving.fake.fetch_payment(payment_ref).status.value == "succeeded"
    assert gift_status(giving, gift_id) is GiftStatus.SUCCEEDED
    assert attempt_of(giving, gift_id)[0] == "succeeded"
    assert held(giving) == [(attempt, "resolved")]


def test_a_retry_the_processor_does_not_answer_stays_held_and_the_rest_go_on(
    giving: Giving,
) -> None:
    first_gift, _, first = held_gift(giving)
    second_gift, _, second = held_gift(giving)
    assert second != first
    giving.fake.inject(Fault.FETCH_FAILS)  # the first item's read fails
    assert settle(giving) == 1
    assert {a for a, status in held(giving) if status == "set_aside"} == {first}
    assert code_of(giving, first) == "cancel_retried"
    assert attempt_of(giving, second_gift)[0] == "failed"
    assert attempt_of(giving, first_gift)[0] == "requires_action"


def test_a_final_payment_event_releases_a_held_item_at_once(giving: Giving) -> None:
    gift_id, payment_ref, attempt = held_gift(giving)
    giving.fake.cancel_payment(payment_ref)  # an officer cancels it in the dashboard
    deliver(giving, giving.fake.take_events())
    assert attempt_of(giving, gift_id) == ("failed", "account_closed")
    assert held(giving) == [(attempt, "resolved")]  # before any self-check
