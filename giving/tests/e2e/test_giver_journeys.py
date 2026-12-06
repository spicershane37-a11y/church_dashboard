# SPDX-License-Identifier: AGPL-3.0-or-later
"""A giver's whole journey over HTTP, on the real stack and the real job runner (I2 item 1).

Every journey starts on the church's give page, goes to the processor's page (the
``FakeProvider``), and ends with the money facts checked (``World.assert_money_agrees``):
exactly one gift per intended gift, whole cents, every payment that took money in our books
exactly once and for exactly its amount, and no second charge whatever is replayed (the
return page, the webhook, the catch-up job, the sweep, the form).
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from giving.contracts.fake_provider import ChargeScript, EventOrder, Scenario
from giving.contracts.provider import FailureCode, MethodKind, PaymentStatus
from tests.e2e.support import World

pytestmark = pytest.mark.db


def receipts(world: World) -> int:
    ((count,),) = world.rows("select count(*) from outbox_emails where kind = 'gift_receipt'")
    return int(count)


def gift_row(world: World, gift_id: str) -> tuple[str, int, int, int]:
    ((status, amount, cover, total),) = world.rows(
        "select status, amount_cents, fee_cover_cents, total_cents from gifts where id = %s",
        gift_id,
    )
    return str(status), int(amount), int(cover), int(total)


# --- One-time gifts: the order in which the return page and the webhook arrive ---------------


@pytest.mark.parametrize(
    ("order", "return_first"),
    [
        (EventOrder.AS_HAPPENED, True),
        (EventOrder.AS_HAPPENED, False),
        (EventOrder.EACH_TWICE, True),
        (EventOrder.EACH_TWICE, False),
        (EventOrder.REVERSED, False),
        (EventOrder.SHUFFLED, False),
    ],
)
def test_a_one_time_card_gift_is_recorded_once_however_the_messages_arrive(
    world: World, order: EventOrder, return_first: bool
) -> None:
    ref = world.start(1)
    gift = world.gift_of(ref)
    world.pay(ref)
    if return_first:
        assert "Thank you" in world.come_back(gift, ref).text
    assert set(world.deliver(order, seed=7)) == {200}
    if not return_first:
        assert "Thank you" in world.come_back(gift, ref).text
    # Replays of everything: the return page again, the same events again, every sweep.
    assert "Thank you" in world.come_back(gift, ref).text
    world.hourly()
    world.hourly()
    assert gift_row(world, gift) == ("succeeded", 5000, 0, 5000)
    facts = world.assert_money_agrees()
    assert len(facts.gifts) == 1
    assert len(facts.taken()) == 1
    world.jobs("outbox")
    assert receipts(world) == 1
    assert world.stack.sent.getvalue().count("Thank you for your gift") == 1


def test_the_same_event_posted_again_later_changes_nothing(world: World) -> None:
    ref = world.start(1)
    gift = world.gift_of(ref)
    world.pay(ref)
    events = world.events()
    for event in events:
        assert world.post_event(event) == 200
    world.later(timedelta(days=2))  # a late duplicate, still inside the signature window? no:
    late = [world.post_event(e) for e in events]
    # Old signatures are refused (the processor signs each delivery afresh); nothing changes.
    assert set(late) <= {200, 400}
    assert gift_row(world, gift)[0] == "succeeded"
    world.assert_money_agrees()


def test_a_webhook_that_never_comes_and_a_giver_who_never_returns_are_caught_up(
    world: World,
) -> None:
    ref = world.start(1)
    gift = world.gift_of(ref)
    world.pay(ref)
    world.later(timedelta(hours=1))
    world.jobs("events_catch_up")  # the events the processor could not deliver
    assert gift_row(world, gift)[0] == "succeeded"
    # Then the webhook arrives late after all, and the giver comes back days later.
    assert set(world.deliver()) <= {200}
    world.later(timedelta(days=3))
    world.come_back(gift, ref)
    world.hourly()
    facts = world.assert_money_agrees()
    assert len(facts.gifts) == 1
    world.jobs("outbox")
    assert receipts(world) == 1


def test_the_sweep_alone_records_a_paid_page_when_nothing_else_arrives(world: World) -> None:
    ref = world.start(1)
    gift = world.gift_of(ref)
    world.pay(ref)
    world.events()  # lost for good: never delivered, and the catch-up is not run
    world.later(timedelta(hours=25))
    world.jobs("abandoned_pages")
    assert gift_row(world, gift)[0] == "succeeded"
    world.assert_money_agrees()


# --- Bank and card, cover-the-fee on and off -------------------------------------------------


@pytest.mark.parametrize("kind", [MethodKind.CARD, MethodKind.BANK])
@pytest.mark.parametrize("cover", ["", "yes"])
def test_one_time_by_card_and_bank_with_and_without_the_fee_covered(
    world: World, kind: MethodKind, cover: str
) -> None:
    ref = world.start(1, method=kind.value, cover_fee=cover, amount="31.37")
    gift = world.gift_of(ref)
    world.pay(ref, kind)
    world.come_back(gift, ref)
    world.deliver()
    status, amount, fee, total = gift_row(world, gift)
    assert amount == 3137
    assert (fee > 0) == (cover == "yes")
    assert total == amount + fee
    if kind is MethodKind.BANK:
        assert status == "processing"
        world.advance(timedelta(days=5))  # the debit settles
        world.deliver()
        world.hourly()
    assert gift_row(world, gift)[0] == "succeeded"
    facts = world.assert_money_agrees()
    (payment,) = facts.taken()
    assert payment.amount == total
    assert payment.status is PaymentStatus.SUCCEEDED


def test_a_bank_debit_that_fails_after_the_page_takes_nothing_and_says_so(world: World) -> None:
    ref = world.start(1, method="bank")
    gift = world.gift_of(ref)
    world.pay(
        ref,
        MethodKind.BANK,
        ChargeScript(scenario=Scenario.BANK_FAILS, failure_code=FailureCode.INSUFFICIENT_FUNDS),
    )
    world.come_back(gift, ref)
    world.deliver()
    world.advance(timedelta(days=5))
    world.deliver()
    world.hourly()
    assert gift_row(world, gift)[0] == "failed"
    facts = world.assert_money_agrees()
    assert facts.taken() == []


# --- The processor's page: abandoned, failing, needing the giver ------------------------------


def test_an_abandoned_page_takes_nothing_and_is_closed_by_the_sweep(world: World) -> None:
    ref = world.start(1)
    gift = world.gift_of(ref)
    page = world.site.client.get(f"{world.base}/give/cancelled/{gift}")
    assert page.status_code == 200
    assert "Not finished" in world.come_back(gift, ref).text
    world.advance(timedelta(hours=25))  # the page expires at the processor
    world.deliver()
    world.jobs("abandoned_pages")
    assert gift_row(world, gift)[0] in {"cancelled", "failed"}
    assert world.assert_money_agrees().taken() == []
    world.jobs("outbox")
    assert receipts(world) == 0


def test_a_card_declined_on_the_page_then_given_up_takes_nothing(world: World) -> None:
    ref = world.start(1)
    gift = world.gift_of(ref)
    world.pay(
        ref,
        script=ChargeScript(scenario=Scenario.DECLINE, failure_code=FailureCode.GENERIC_DECLINE),
    )
    assert "Thank you" not in world.come_back(gift, ref).text
    world.deliver()
    world.advance(timedelta(hours=25))
    world.deliver()
    world.hourly()
    assert gift_row(world, gift)[0] in {"cancelled", "failed"}
    assert world.assert_money_agrees().taken() == []


@pytest.mark.parametrize("then", ["succeeds", "fails", "abandoned"])
def test_a_card_that_needs_the_giver_then(world: World, then: str) -> None:
    ref = world.start(1)
    gift = world.gift_of(ref)
    world.pay(ref, script=ChargeScript(scenario=Scenario.REQUIRES_ACTION))
    assert "Thank you" not in world.come_back(gift, ref).text
    world.deliver()
    if then == "succeeds":
        world.pay(ref)  # the giver completes the extra step on the same page
    elif then == "fails":
        world.pay(
            ref,
            script=ChargeScript(
                scenario=Scenario.DECLINE, failure_code=FailureCode.AUTHENTICATION_REQUIRED
            ),
        )
        world.advance(timedelta(hours=25))
    else:
        world.advance(timedelta(hours=25))
    world.come_back(gift, ref)
    world.deliver(EventOrder.EACH_TWICE)
    world.hourly()
    facts = world.assert_money_agrees()
    if then == "succeeds":
        assert gift_row(world, gift)[0] == "succeeded"
        assert len(facts.taken()) == 1
    else:
        assert gift_row(world, gift)[0] in {"cancelled", "failed"}
        assert facts.taken() == []


def test_a_review_posted_twice_makes_two_pages_and_only_the_paid_one_is_a_gift(
    world: World,
) -> None:
    first = world.start(1)
    second = world.start(1)  # a double click: a second page, a second gift row
    world.pay(second)
    world.come_back(world.gift_of(second), second)
    world.deliver()
    world.advance(timedelta(hours=25))
    world.deliver()
    world.hourly()
    assert gift_row(world, world.gift_of(second))[0] == "succeeded"
    assert gift_row(world, world.gift_of(first))[0] in {"cancelled", "failed"}
    assert len(world.assert_money_agrees().taken()) == 1


def test_paying_twice_in_two_tabs_is_one_gift_and_one_unmatched_payment(world: World) -> None:
    ref = world.start(1)
    gift = world.gift_of(ref)
    world.fake().complete_checkout(ref, method_kind=MethodKind.CARD, pay_twice=True)
    world.come_back(gift, ref)
    world.deliver(EventOrder.EACH_TWICE)
    world.hourly()
    facts = world.assert_money_agrees()
    assert len(facts.gifts) == 1
    assert len(facts.taken()) == 2
    assert len(facts.unmatched) == 1


@pytest.mark.parametrize(
    "script",
    [
        ChargeScript(scenario=Scenario.REQUIRES_ACTION),
        ChargeScript(scenario=Scenario.DECLINE, failure_code=FailureCode.GENERIC_DECLINE),
    ],
    ids=["needed-the-giver", "declined"],
)
def test_a_payment_left_open_on_an_abandoned_page_and_confirmed_later_is_in_the_books(
    world: World, script: ChargeScript
) -> None:
    """At Stripe a payment that failed or waited for the giver can still be confirmed until
    it is canceled. If the gift was closed when the page expired, a later confirmation must
    still be in the books (a gift or an unmatched payment), never money nobody recorded."""
    ref = world.start(1)
    gift = world.gift_of(ref)
    world.pay(ref, script=script)
    world.come_back(gift, ref)
    world.deliver()
    world.advance(timedelta(hours=25))
    world.deliver()
    world.hourly()
    world.later(timedelta(hours=2))
    world.hourly()
    (payment,) = [p for p in world.fake()._payments.values() if p.checkout_ref == ref]
    if payment.status in {PaymentStatus.FAILED, PaymentStatus.REQUIRES_ACTION}:
        world.fake().confirm_later(payment.ref)  # the giver finishes the step a day late
    world.deliver()
    world.later(timedelta(hours=1))
    world.hourly()
    world.jobs("self_check", ok=False)
    world.assert_money_agrees()
