# SPDX-License-Identifier: AGPL-3.0-or-later
"""Completing a checkout: one path for the return and the webhook, safe in any order and any
number of times; the money recorded first (R4, review checkout F1); payments that cannot be
the gift's never change it and are recorded only once taken (F3, F9; contract-gaps 16-18)."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from giving.checkout.service import METHOD_NOT_READY
from giving.contracts.checkout import Completed, GiftRequest, ReturnOutcome
from giving.contracts.email import AlertCode, RecipientKind, TemplateKind
from giving.contracts.ledger import (
    AttemptStatus,
    Cadence,
    GiftStatus,
    GiverStatus,
    PaymentMethodStatus,
    ScheduleStatus,
)
from giving.contracts.provider import (
    CheckoutMode,
    CheckoutResult,
    CheckoutStatus,
    FailureCode,
    MethodKind,
    PaymentStatus,
    ProviderError,
)
from giving.contracts.reasons import GiftEventReason, RevocationReason, UnmatchedReason
from giving.contracts.states import ProviderMode
from giving.contracts.stuck import StuckKind
from giving.core.errors import Conflict, InvalidId, InvalidInput, NotFound
from giving.core.ids import GiftId, GiverId, ScheduleId, new_uuid
from giving.core.money import Cents
from tests.conftest import EPOCH
from tests.unit.checkout.fakes import World, person, ref

TODAY = date(2026, 12, 1)
LATER = EPOCH + timedelta(minutes=5)


def start_one_time(world: World, amount: int = 5000, **kw: object) -> GiftId:
    request = GiftRequest(fund_id=world.fund_id, amount_cents=Cents(amount), **person(), **kw)  # type: ignore[arg-type]
    world.service.start(world.tenant_id, request, at=EPOCH)
    return list(world.ledger.gifts)[-1]


def without_customer(world: World) -> GiverId:
    """The only giver, with no processor customer recorded. Since decision 5 ``start`` makes
    and stores one before the page; a giver may still have none (one recorded before that
    rule, or a start that crashed between making and storing it), and completion must cope."""
    ((giver_id, giver),) = world.givers.givers.items()
    world.givers.givers[giver_id] = replace(giver, processor_customer_ref=None)
    return giver_id


def start_monthly(
    world: World, start: date = TODAY, kind: MethodKind = MethodKind.CARD
) -> ScheduleId:
    request = GiftRequest(
        fund_id=world.fund_id, amount_cents=Cents(5000), cadence=Cadence.MONTHLY,
        start_date=start, method_kind=kind, **person(),
    )  # fmt: skip
    world.service.start(world.tenant_id, world.shown(request), at=EPOCH)
    return list(world.scheduler.rows)[-1]


def page(world: World) -> str:
    return world.provider.last_session().redirect.checkout_ref


def fetched(world: World, checkout_ref: str | None = None) -> CheckoutResult:
    return world.provider.fetch_checkout(checkout_ref or page(world))


def complete(world: World, result: CheckoutResult | None = None) -> Completed:
    return world.service.complete_checkout(world.conn, result or fetched(world), at=LATER)


def from_return(world: World, reference: object, checkout_ref: str | None = None) -> ReturnOutcome:
    return world.service.complete_from_return(
        world.tenant_id, reference=str(reference), checkout_ref=checkout_ref, at=LATER
    )


def alerts(world: World, code: AlertCode) -> list[str]:
    return [subject for alert, subject in world.outbox.alerts() if alert == code.value]


# --- One gift, whatever the order ------------------------------------------------------------


def test_return_then_webhook_gives_one_gift(world: World) -> None:
    gift_id = start_one_time(world)
    world.provider.pay(page(world))

    assert from_return(world, gift_id) is ReturnOutcome.COMPLETED
    second = complete(world)  # then the processor's event

    assert second == Completed(gift_id=gift_id, schedule_id=None, already=True)
    assert_one_succeeded_gift(world, gift_id)


def test_webhook_then_return_gives_one_gift(world: World) -> None:
    gift_id = start_one_time(world)
    world.provider.pay(page(world))

    assert complete(world).already is False
    calls = len(world.provider.calls)
    assert from_return(world, gift_id) is ReturnOutcome.COMPLETED
    assert len(world.provider.calls) == calls  # final: the processor is not asked (F6)
    assert_one_succeeded_gift(world, gift_id)


@given(order=st.lists(st.sampled_from(["return", "webhook"]), min_size=1, max_size=6))
def test_any_number_of_returns_and_webhooks_in_any_order_give_one_gift(order: list[str]) -> None:
    world = World(EPOCH)
    gift_id = start_one_time(world)
    world.provider.pay(page(world))
    for n, o in enumerate(order):
        if o == "return":
            assert from_return(world, gift_id) is ReturnOutcome.COMPLETED
        else:
            assert complete(world).already is (n > 0)
    assert_one_succeeded_gift(world, gift_id)


def assert_one_succeeded_gift(world: World, gift_id: GiftId) -> None:
    (gift,) = world.ledger.gifts.values()
    (attempt,) = world.ledger.attempts_of(gift_id)
    assert gift.status is GiftStatus.SUCCEEDED
    assert gift.payment_ref == attempt.payment_ref
    assert attempt.status is AttemptStatus.SUCCEEDED
    assert [e.to_status for e in world.ledger.events_of(gift_id)] == [
        GiftStatus.CREATED,
        GiftStatus.PENDING,
        GiftStatus.SUCCEEDED,
    ]
    assert world.ledger.events_of(gift_id)[-1].attempt_id == attempt.id
    (receipt,) = world.outbox.of(TemplateKind.GIFT_RECEIPT)
    assert receipt.params == {"gift_id": str(gift_id)}
    assert receipt.recipient.kind is RecipientKind.GIVER  # type: ignore[attr-defined]
    assert world.ledger.unmatched == {}


def test_both_completions_take_the_checkouts_lock_before_reading(world: World) -> None:
    gift_id = start_one_time(world)
    world.provider.pay(page(world))
    world.reads.locks.clear()
    complete(world)
    complete(world)
    assert world.reads.locks == [str(gift_id), str(gift_id)]


def test_the_payment_facts_are_the_processors(world: World) -> None:
    gift_id = start_one_time(world)
    session = world.provider.pay(page(world))
    complete(world)
    facts = world.ledger.gift_facts[gift_id]
    payment = world.provider.payments[session.payment_ref]  # type: ignore[index]
    assert facts.payment_ref == payment.payment_ref
    assert facts.method_kind is MethodKind.CARD
    assert facts.payment_created_at == payment.created_at
    assert facts.succeeded_at == payment.succeeded_at  # the processor's time (decision 1)
    assert facts.succeeded_at != payment.created_at
    assert facts.amount_cents == payment.amount_cents
    assert facts.funding is payment.funding
    assert facts.card_brand is payment.card_brand
    assert facts.payment_method_id is None  # the money is recorded before any method is saved


def test_a_success_without_the_processors_time_is_not_recorded(world: World) -> None:
    gift_id = start_one_time(world)
    session = world.provider.pay(page(world))
    payment = world.provider.payments[session.payment_ref]  # type: ignore[index]
    world.provider.payments[payment.payment_ref] = replace(payment, succeeded_at=None)
    with pytest.raises(ProviderError):
        complete(world)
    assert world.ledger.gifts[gift_id].status is GiftStatus.PENDING


def test_the_processor_customer_is_stored_on_the_giver(world: World) -> None:
    start_one_time(world)
    session = world.provider.pay(page(world))
    complete(world)
    (giver,) = world.givers.givers.values()
    assert giver.processor_customer_ref == session.customer_ref


def test_a_different_customer_on_the_giver_does_not_lose_the_gift(world: World) -> None:
    gift_id = start_one_time(world)
    giver_id = without_customer(world)
    session = world.provider.pay(page(world))
    world.givers.set_customer_ref(None, giver_id, "cus_FAKE999999")
    assert session.customer_ref != "cus_FAKE999999"
    assert complete(world).already is False
    assert world.ledger.gifts[gift_id].status is GiftStatus.SUCCEEDED
    assert world.givers.givers[giver_id].processor_customer_ref == "cus_FAKE999999"


def test_a_customer_the_giver_refuses_is_logged_and_the_gift_kept(world: World) -> None:
    gift_id = start_one_time(world)
    without_customer(world)
    world.provider.pay(page(world))

    def refuse(*args: object, **kw: object) -> None:
        raise Conflict("refused")

    world.givers.set_customer_ref = refuse  # type: ignore[method-assign,assignment]
    assert complete(world).already is False
    assert world.ledger.gifts[gift_id].status is GiftStatus.SUCCEEDED
    assert world.conn.rolled_back == 1


def test_no_customer_reported_leaves_the_giver_alone(world: World) -> None:
    start_one_time(world)
    without_customer(world)
    session = world.provider.only_session()
    session.request = replace(session.request, customer_ref=None)  # a page made before decision 5
    world.provider.pay(page(world), customer_ref=None)
    complete(world)
    (giver,) = world.givers.givers.values()
    assert giver.processor_customer_ref is None


# --- Bank gifts, failures, and pages still open ------------------------------------------------


def test_a_bank_gift_is_on_its_way_then_received(world: World) -> None:
    gift_id = start_one_time(world, method_kind=MethodKind.BANK)
    session = world.provider.pay(page(world), kind=MethodKind.BANK, status=PaymentStatus.PROCESSING)
    assert complete(world).already is False
    assert world.ledger.gifts[gift_id].status is GiftStatus.PROCESSING
    assert world.ledger.attempts_of(gift_id)[0].status is AttemptStatus.PROCESSING
    assert world.outbox.of(TemplateKind.GIFT_RECEIPT) == []  # never counted before it arrives
    assert world.ledger.gift_facts[gift_id].funding is None
    assert from_return(world, gift_id) is ReturnOutcome.COMPLETED  # on its way: thanks

    assert session.payment_ref is not None
    world.provider.succeed(session.payment_ref, LATER + timedelta(days=4))
    assert complete(world).already is False  # this call moved it on (F14)
    assert world.ledger.gifts[gift_id].status is GiftStatus.SUCCEEDED
    assert world.ledger.gift_facts[gift_id].succeeded_at == LATER + timedelta(days=4)
    assert world.ledger.attempts_of(gift_id)[0].status is AttemptStatus.SUCCEEDED
    assert len(world.outbox.of(TemplateKind.GIFT_RECEIPT)) == 1
    assert complete(world).already is True


def test_a_payment_canceled_at_the_processor_fails_the_gift_and_tells_the_giver(
    world: World,
) -> None:
    """A canceled payment is final and took no money: its attempt is closed as failed."""
    gift_id = start_one_time(world)
    world.provider.pay(page(world), status=PaymentStatus.CANCELED)
    complete(world)
    (attempt,) = world.ledger.attempts_of(gift_id)
    assert world.ledger.gifts[gift_id].status is GiftStatus.FAILED
    assert attempt.status is AttemptStatus.FAILED
    assert attempt.failure_code is FailureCode.OTHER
    (notice,) = world.outbox.of(TemplateKind.GIFT_FAILED)
    assert notice.params == {
        "gift_id": str(gift_id),
        "attempt_id": str(attempt.id),
        "failure_code": FailureCode.OTHER.value,
    }
    assert complete(world).already is True
    assert len(world.outbox.of(TemplateKind.GIFT_FAILED)) == 1
    assert from_return(world, gift_id) is ReturnOutcome.NOTHING_TO_DO
    assert world.stuck.items == {}


def held_items(world: World) -> list[str]:
    return [
        subject
        for (kind, subject), item in world.stuck.items.items()
        if kind is StuckKind.HELD_ATTEMPT and item["status"] == "set_aside"
    ]


def test_a_failed_payment_read_inside_the_transaction_is_held_not_closed(world: World) -> None:
    """Join note item 3 (was: closed as failed). A failed payment is not final at the
    processor; read inside our transaction it is never canceled there (R5), so its attempt is
    held: blocking, the gift failed and the giver told, the officers alerted, listed as set
    aside. Nothing is retried."""
    gift_id = start_one_time(world)
    world.provider.pay(page(world), status=PaymentStatus.FAILED,
                       failure_code=FailureCode.INSUFFICIENT_FUNDS)  # fmt: skip
    assert complete(world).already is False
    (attempt,) = world.ledger.attempts_of(gift_id)
    assert world.ledger.gifts[gift_id].status is GiftStatus.FAILED
    assert attempt.status is AttemptStatus.REQUIRES_ACTION
    assert attempt.failure_code is FailureCode.INSUFFICIENT_FUNDS
    assert "cancel_payment" not in world.provider.calls
    assert held_items(world) == [str(attempt.id)]
    assert alerts(world, AlertCode.ITEM_SET_ASIDE) == [str(attempt.id)]
    (notice,) = world.outbox.of(TemplateKind.GIFT_FAILED)
    assert notice.params["failure_code"] == FailureCode.INSUFFICIENT_FUNDS.value
    assert complete(world).already is True  # a second look changes nothing
    assert len(world.outbox.of(TemplateKind.GIFT_FAILED)) == 1


def test_the_return_page_cancels_a_failed_payment_before_closing_its_attempt(
    world: World,
) -> None:
    gift_id = start_one_time(world)
    session = world.provider.pay(page(world), status=PaymentStatus.FAILED)
    seen: list[str] = []
    world.provider.on_cancel.append(
        lambda _: seen.append("open" if world.open_transactions else "none")
    )
    assert from_return(world, gift_id) is ReturnOutcome.NOTHING_TO_DO
    assert seen == ["none"]  # R5: no transaction open at the cancel
    assert world.provider.payments[session.payment_ref].status is PaymentStatus.CANCELED  # type: ignore[index]
    (attempt,) = world.ledger.attempts_of(gift_id)
    assert attempt.status is AttemptStatus.FAILED
    assert world.ledger.gifts[gift_id].status is GiftStatus.FAILED
    assert held_items(world) == []


def test_the_return_page_holds_a_failed_payment_whose_cancel_is_not_answered(
    world: World,
) -> None:
    gift_id = start_one_time(world)
    world.provider.pay(page(world), status=PaymentStatus.FAILED)
    world.provider.fail_cancel = True
    assert from_return(world, gift_id) is ReturnOutcome.NOTHING_TO_DO
    (attempt,) = world.ledger.attempts_of(gift_id)
    assert attempt.status is AttemptStatus.REQUIRES_ACTION
    assert world.ledger.gifts[gift_id].status is GiftStatus.FAILED
    assert held_items(world) == [str(attempt.id)]
    assert alerts(world, AlertCode.ITEM_SET_ASIDE) == [str(attempt.id)]


def test_the_return_page_records_money_taken_before_the_cancel(world: World) -> None:
    gift_id = start_one_time(world)
    world.provider.pay(page(world), status=PaymentStatus.FAILED)
    world.provider.taken_before_cancel = True
    assert from_return(world, gift_id) is ReturnOutcome.COMPLETED
    assert_one_succeeded_gift(world, gift_id)
    assert held_items(world) == []


def test_a_held_attempt_is_not_held_twice(world: World) -> None:
    """A gift held already (its attempt ``requires_action``) is left as it is by a second
    completion that still reads the payment failed."""
    gift_id = start_one_time(world)
    world.provider.pay(page(world), status=PaymentStatus.FAILED)
    world.provider.fail_cancel = True
    from_return(world, gift_id)
    world.ledger.gifts[gift_id] = replace(world.ledger.gifts[gift_id], status=GiftStatus.PENDING)
    assert complete(world).already is True
    assert len(alerts(world, AlertCode.ITEM_SET_ASIDE)) == 1


def test_a_later_failure_of_money_on_its_way_is_left_to_the_scheduler(world: World) -> None:
    """Decision 7: a bank debit that fails after it was processing goes through
    ``SchedulerApi.record_failure`` (P07), never a second rule here."""
    gift_id = start_one_time(world, method_kind=MethodKind.BANK)
    session = world.provider.pay(page(world), kind=MethodKind.BANK, status=PaymentStatus.PROCESSING)
    complete(world)
    payment = world.provider.payments[session.payment_ref]  # type: ignore[index]
    world.provider.payments[payment.payment_ref] = replace(
        payment, status=PaymentStatus.FAILED, failure_code=FailureCode.ACCOUNT_CLOSED
    )
    assert complete(world).already is True
    assert world.ledger.gifts[gift_id].status is GiftStatus.PROCESSING
    assert world.ledger.attempts_of(gift_id)[0].status is AttemptStatus.PROCESSING
    assert world.outbox.of(TemplateKind.GIFT_FAILED) == []


def test_a_payment_that_needs_the_giver_changes_nothing_yet(world: World) -> None:
    """A completed page whose payment still waits on the giver reads "not ready" (P04's
    mapping, R6): refused plainly, by the webhook and on the return page alike, and nothing
    changes. Read inside a transaction with the page read ready earlier, it changes nothing
    either."""
    gift_id = start_one_time(world)
    world.provider.pay(page(world), status=PaymentStatus.REQUIRES_ACTION)
    with pytest.raises(InvalidInput, match="not verified"):
        complete(world)
    with pytest.raises(InvalidInput, match="not verified"):
        from_return(world, gift_id)
    assert complete(world, replace(fetched(world), method_ready=True)).already is True
    assert world.ledger.gifts[gift_id].status is GiftStatus.PENDING
    assert world.ledger.attempts_of(gift_id)[0].status is AttemptStatus.STARTED


def test_a_page_still_open_changes_nothing(world: World) -> None:
    gift_id = start_one_time(world)
    assert complete(world) == Completed(gift_id=gift_id, schedule_id=None, already=False)
    assert world.ledger.gifts[gift_id].status is GiftStatus.PENDING
    assert from_return(world, gift_id) is ReturnOutcome.NOT_FINISHED


def test_an_expired_page_cancels_the_gift_once(world: World) -> None:
    gift_id = start_one_time(world)
    world.provider.expire(page(world))
    assert complete(world).already is False
    assert complete(world).already is True
    assert world.ledger.gifts[gift_id].status is GiftStatus.CANCELLED
    (attempt,) = world.ledger.attempts_of(gift_id)
    assert attempt.status is AttemptStatus.EXPIRED
    last = world.ledger.events_of(gift_id)[-1]
    assert last.reason is GiftEventReason.CHECKOUT_EXPIRED
    assert last.attempt_id == attempt.id
    assert world.outbox.queued == []
    assert from_return(world, gift_id) is ReturnOutcome.NOTHING_TO_DO


def test_a_failed_gift_whose_page_expires_is_cancelled(world: World) -> None:
    gift_id = start_one_time(world)
    world.provider.pay(page(world), status=PaymentStatus.FAILED)
    complete(world)
    world.provider.expire(page(world))
    assert complete(world).already is False
    assert world.ledger.gifts[gift_id].status is GiftStatus.CANCELLED


def test_an_expired_page_never_cancels_money_on_its_way(world: World) -> None:
    """Review R5: only a gift that may be cancelled is; processing never is."""
    gift_id = start_one_time(world, method_kind=MethodKind.BANK)
    world.provider.pay(page(world), kind=MethodKind.BANK, status=PaymentStatus.PROCESSING)
    complete(world)
    result = replace(fetched(world), status=CheckoutStatus.EXPIRED)
    assert complete(world, result).already is True
    assert world.ledger.gifts[gift_id].status is GiftStatus.PROCESSING


def test_a_completed_checkout_must_name_its_payment(world: World) -> None:
    start_one_time(world)
    world.provider.pay(page(world))
    with pytest.raises(InvalidInput):
        complete(world, replace(fetched(world), payment_ref=None))


def test_a_payment_with_no_method_kind_uses_the_pages_or_is_refused(world: World) -> None:
    start_one_time(world)
    session = world.provider.pay(page(world))
    assert session.payment_ref is not None
    world.provider.payments[session.payment_ref] = replace(
        world.provider.payments[session.payment_ref], method_kind=None
    )
    with pytest.raises(ProviderError):
        complete(world, replace(fetched(world), method_kind=None))
    complete(world)  # the page's kind is used
    assert next(iter(world.ledger.gifts.values())).status is GiftStatus.SUCCEEDED


def test_a_method_not_ready_is_refused_plainly_and_nothing_changes(world: World) -> None:
    """Decision 33, contract-gaps 11: never complete on a method that is not usable (a bank
    account awaiting micro-deposits leaves the payment waiting on the giver)."""
    gift_id = start_one_time(world, method_kind=MethodKind.BANK)
    world.provider.pay(page(world), kind=MethodKind.BANK, status=PaymentStatus.REQUIRES_ACTION)
    assert not fetched(world).method_ready
    with pytest.raises(InvalidInput, match="not verified"):
        complete(world)
    assert world.ledger.gifts[gift_id].status is GiftStatus.PENDING
    assert str(InvalidInput(METHOD_NOT_READY)) == METHOD_NOT_READY


def test_money_taken_after_the_page_read_not_ready_is_recorded(world: World) -> None:
    """R4 (follow-ups note, item 3): the page was read while its payment had failed (not
    ready), and the payment read afterwards took the money: the money is recorded, never
    refused on the older read of the page."""
    gift_id = start_one_time(world, method_kind=MethodKind.BANK)
    session = world.provider.pay(page(world), kind=MethodKind.BANK, status=PaymentStatus.FAILED)
    stale = fetched(world)
    assert not stale.method_ready
    assert session.payment_ref is not None
    world.provider.succeed(session.payment_ref, LATER)
    complete(world, stale)
    assert world.ledger.gifts[gift_id].status is GiftStatus.SUCCEEDED


# --- References that are not ours, or not yet --------------------------------------------------


def test_a_reference_that_is_not_an_id_is_refused(world: World) -> None:
    start_one_time(world)
    with pytest.raises(InvalidId):
        complete(world, replace(fetched(world), reference="12"))


def test_a_gift_we_do_not_have_yet_is_not_found_so_the_webhook_tries_later(world: World) -> None:
    start_one_time(world)
    result = replace(fetched(world), reference=str(new_uuid()))
    with pytest.raises(NotFound):
        complete(world, result)
    with pytest.raises(NotFound):
        complete(world, replace(result, mode=CheckoutMode.SETUP))


# --- Payments that cannot be the gift's ---------------------------------------------------------


def assert_unmatched(world: World, gift_id: GiftId, reason: UnmatchedReason) -> None:
    (found,) = world.ledger.unmatched.values()
    assert found.reason is reason
    assert found.claimed_gift_id == gift_id
    alert, *held = world.outbox.of(TemplateKind.OFFICER_ALERT)
    assert alert.params == {
        "alert": AlertCode.UNMATCHED_PAYMENT.value,
        "subject_id": str(found.id),  # the unmatched payment, as P07 does (contract-gaps 17)
        "day": "2026-12-01",
    }
    assert alert.recipient.kind is RecipientKind.OFFICERS  # type: ignore[attr-defined]
    # Fix-round-3 item 1: a gift that could still be tried is held for a person, once.
    open_gift = world.ledger.gifts[gift_id].status not in {
        GiftStatus.SUCCEEDED, GiftStatus.CANCELLED
    }  # fmt: skip
    assert [a.params["alert"] for a in held] == ([AlertCode.MONEY_HELD.value] if open_gift else [])
    assert [h.params["subject_id"] for h in held] == ([str(gift_id)] if open_gift else [])
    assert world.stuck.is_set_aside(
        world.conn, kind=StuckKind.MONEY_HELD, subject_id=str(gift_id)
    ) is open_gift  # fmt: skip


def test_a_second_payment_for_a_paid_gift_is_unmatched_and_alerted(world: World) -> None:
    gift_id = start_one_time(world)
    session = world.provider.pay(page(world))
    complete(world)
    first_payment = session.payment_ref
    second = ref("pi")
    world.provider.payments[second] = replace(
        world.provider.payments[first_payment],  # type: ignore[index]
        payment_ref=second,
    )
    result = replace(fetched(world), payment_ref=second)
    assert complete(world, result).already is False  # it recorded the unmatched payment
    assert complete(world, result).already is True
    gift = world.ledger.gifts[gift_id]
    assert gift.payment_ref == first_payment
    assert gift.status is GiftStatus.SUCCEEDED
    assert_unmatched(world, gift_id, UnmatchedReason.DUPLICATE_PAYMENT)
    assert len(world.outbox.of(TemplateKind.GIFT_RECEIPT)) == 1


def test_a_second_payment_while_the_first_is_processing_is_unmatched(world: World) -> None:
    gift_id = start_one_time(world, method_kind=MethodKind.BANK)
    session = world.provider.pay(page(world), kind=MethodKind.BANK, status=PaymentStatus.PROCESSING)
    complete(world)
    world.ledger.gifts[gift_id] = replace(world.ledger.gifts[gift_id], payment_ref=None)
    second = ref("pi")
    world.provider.payments[second] = replace(
        world.provider.payments[session.payment_ref],  # type: ignore[index]
        payment_ref=second,
        status=PaymentStatus.SUCCEEDED,
        succeeded_at=LATER,
    )
    complete(world, replace(fetched(world), payment_ref=second))
    assert_unmatched(world, gift_id, UnmatchedReason.DUPLICATE_PAYMENT)
    assert world.ledger.gifts[gift_id].status is GiftStatus.PROCESSING


def test_a_payment_from_another_page_for_the_same_gift_is_unmatched(world: World) -> None:
    gift_id = start_one_time(world)
    session = world.provider.pay(page(world))
    other_page = replace(fetched(world), checkout_ref=ref("cs"))
    assert complete(world, other_page).already is False
    assert_unmatched(world, gift_id, UnmatchedReason.DUPLICATE_PAYMENT)
    assert world.ledger.gifts[gift_id].status is GiftStatus.PENDING
    # An unpaid other page is simply nothing to do.
    unpaid = replace(other_page, status=CheckoutStatus.EXPIRED, payment_ref=None)
    assert complete(world, unpaid).already is True
    assert world.ledger.gifts[gift_id].status is GiftStatus.PENDING
    complete(world)
    assert world.ledger.gifts[gift_id].payment_ref == session.payment_ref


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"amount": 4999}, UnmatchedReason.AMOUNT_DIFFERS),
        ({"reference": "another"}, UnmatchedReason.UNKNOWN_REFERENCE),
        ({"reference": None}, UnmatchedReason.UNKNOWN_REFERENCE),
        ({"attempt_reference": "another"}, UnmatchedReason.UNKNOWN_REFERENCE),
        ({"attempt_reference": None}, UnmatchedReason.UNKNOWN_REFERENCE),
    ],
)
def test_a_payment_that_does_not_fit_the_gift_never_changes_it(
    world: World, change: dict[str, object], reason: UnmatchedReason
) -> None:
    gift_id = start_one_time(world)
    if change.get("reference") == "another":
        change = {"reference": str(new_uuid())}
    if change.get("attempt_reference") == "another":
        change = {"attempt_reference": str(new_uuid())}
    world.provider.pay(page(world), **change)  # type: ignore[arg-type]
    assert complete(world).already is False
    assert world.ledger.gifts[gift_id].status is GiftStatus.PENDING
    assert world.ledger.attempts_of(gift_id)[0].status is AttemptStatus.STARTED
    assert_unmatched(world, gift_id, reason)
    assert world.outbox.of(TemplateKind.GIFT_RECEIPT) == []


def test_a_gift_already_held_is_not_alerted_again(world: World) -> None:
    """Fix-round-3 item 1: the gift is set aside once; more money for it is alerted as an
    unmatched payment only."""
    gift_id = start_one_time(world)
    world.stuck.set_aside_now(
        world.conn, kind=StuckKind.MONEY_HELD, subject_id=str(gift_id),
        error_code="money_arrived", at=EPOCH,
    )  # fmt: skip
    world.provider.pay(page(world), amount=4999)  # type: ignore[arg-type]
    complete(world)
    alerts = [a.params["alert"] for a in world.outbox.of(TemplateKind.OFFICER_ALERT)]
    assert alerts == [AlertCode.UNMATCHED_PAYMENT.value]


def test_a_payment_of_another_method_kind_is_unmatched_not_dropped(world: World) -> None:
    """Review F3, decision 5: the ledger refuses it, so it is recorded and alerted."""
    gift_id = start_one_time(world, method_kind=MethodKind.CARD)
    world.provider.pay(page(world), kind=MethodKind.BANK)
    complete(world)
    assert world.ledger.gifts[gift_id].status is GiftStatus.PENDING
    assert_unmatched(world, gift_id, UnmatchedReason.METHOD_KIND_DIFFERS)


@pytest.mark.parametrize("status", [PaymentStatus.PROCESSING, PaymentStatus.FAILED])
def test_a_misfit_payment_is_recorded_only_once_it_has_succeeded(
    world: World, status: PaymentStatus
) -> None:
    """Review F9, contract-gaps 16: a payment that has not taken money is no refund to make."""
    gift_id = start_one_time(world, method_kind=MethodKind.BANK)
    world.provider.pay(page(world), kind=MethodKind.BANK, status=status, amount=4999)
    assert complete(world).already is True
    assert world.ledger.unmatched == {}
    assert world.outbox.alerts() == []
    assert world.ledger.gifts[gift_id].status is GiftStatus.PENDING


def test_a_payment_for_a_cancelled_gift_is_unmatched(world: World) -> None:
    gift_id = start_one_time(world)
    world.provider.pay(page(world))
    world.ledger.move_gift(
        None, gift_id, GiftStatus.CANCELLED, reason=GiftEventReason.GIVER_CANCELLED,
        at=EPOCH, zone="America/New_York",
    )  # fmt: skip
    complete(world)
    assert world.ledger.gifts[gift_id].status is GiftStatus.CANCELLED
    assert_unmatched(world, gift_id, UnmatchedReason.GIFT_CANCELLED)


def test_a_gift_with_no_checkout_attempt_takes_no_payment(world: World) -> None:
    gift_id = start_one_time(world)
    world.provider.pay(page(world))
    world.ledger.attempts.clear()
    complete(world)
    assert world.ledger.gifts[gift_id].status is GiftStatus.PENDING
    assert_unmatched(world, gift_id, UnmatchedReason.UNKNOWN_REFERENCE)


# --- Repeating gifts ---------------------------------------------------------------------------


def test_a_first_gift_now_saves_the_method_and_activates_the_schedule(world: World) -> None:
    schedule_id = start_monthly(world)
    (gift_id,) = world.ledger.gifts
    session = world.provider.pay(page(world))
    assert from_return(world, gift_id) is ReturnOutcome.COMPLETED

    (method,) = world.givers.methods.values()
    (auth,) = world.ledger.authorizations.values()
    row = world.scheduler.rows[schedule_id]
    assert method.processor_ref == session.payment_method_ref
    assert auth.payment_method_id == method.id
    assert row.status is ScheduleStatus.ACTIVE
    assert row.payment_method_id == method.id
    assert row.authorization_id == auth.id
    assert row.first_gift_taken is True
    assert world.ledger.gifts[gift_id].status is GiftStatus.SUCCEEDED
    (confirmation,) = world.outbox.of(TemplateKind.SCHEDULE_CONFIRMATION)
    assert confirmation.params == {
        "schedule_id": str(schedule_id),
        "authorization_id": str(auth.id),
    }
    assert "fetch_payment_method" in world.provider.calls  # contract-gaps 12
    assert complete(world).already is True
    assert len(world.outbox.of(TemplateKind.SCHEDULE_CONFIRMATION)) == 1


def test_a_live_account_reads_the_method(world: World) -> None:
    world.factory.mode = ProviderMode.LIVE
    start_monthly(world)
    world.provider.pay(page(world))
    complete(world)
    assert len(world.givers.methods) == 1


def test_the_money_is_recorded_first_when_saving_the_method_is_refused(world: World) -> None:
    """Review F1 (BLOCKER), R4: the giver has another processor customer, so P02 refuses the
    method. (Decision 5 now makes one customer before the first page; a giver recorded with
    none, or another one, still reaches this path.) The gift is still recorded, the officers
    are alerted, and the schedule waits; nothing of the refused steps is kept."""
    schedule_id = start_monthly(world)
    (gift_id,) = world.ledger.gifts
    giver_id = without_customer(world)
    world.provider.pay(page(world))
    world.givers.set_customer_ref(None, giver_id, "cus_FAKE_OTHER_TAB")

    done = complete(world)

    assert done == Completed(gift_id=gift_id, schedule_id=schedule_id, already=False)
    assert world.ledger.gifts[gift_id].status is GiftStatus.SUCCEEDED
    assert len(world.outbox.of(TemplateKind.GIFT_RECEIPT)) == 1
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.PENDING_SETUP
    assert world.givers.methods == {}
    assert alerts(world, AlertCode.SCHEDULE_NOT_STARTED) == [str(schedule_id)]
    assert world.conn.rolled_back == 1
    # A repeat changes nothing more and still never raises.
    assert complete(world).already is True
    assert len(alerts(world, AlertCode.SCHEDULE_NOT_STARTED)) == 1


def test_a_giver_no_longer_active_still_has_their_first_gift_recorded(world: World) -> None:
    schedule_id = start_monthly(world)
    (gift_id,) = world.ledger.gifts
    giver_id = without_customer(world)
    world.provider.pay(page(world))
    world.givers.set_status(giver_id, GiverStatus.DISABLED)
    complete(world)
    assert world.ledger.gifts[gift_id].status is GiftStatus.SUCCEEDED
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.PENDING_SETUP
    assert alerts(world, AlertCode.SCHEDULE_NOT_STARTED) == [str(schedule_id)]
    # The customer stored inside the refused steps went with them (the savepoint).
    assert world.givers.givers[giver_id].processor_customer_ref is None


def test_a_method_the_processor_will_not_return_is_alerted_after_the_money(world: World) -> None:
    schedule_id = start_monthly(world)
    (gift_id,) = world.ledger.gifts
    world.provider.pay(page(world))
    world.provider.fail_method_fetch = True
    complete(world)
    assert world.ledger.gifts[gift_id].status is GiftStatus.SUCCEEDED
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.PENDING_SETUP
    assert alerts(world, AlertCode.SCHEDULE_NOT_STARTED) == [str(schedule_id)]


def test_another_method_returned_is_refused_after_the_money(world: World) -> None:
    schedule_id = start_monthly(world, start=TODAY + timedelta(days=9))
    session = world.provider.pay(page(world))
    method_ref = session.payment_method_ref
    assert method_ref is not None
    world.provider.methods[method_ref] = replace(
        world.provider.methods[method_ref], payment_method_ref=ref("pm")
    )
    assert complete(world).already is True
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.PENDING_SETUP
    assert alerts(world, AlertCode.SCHEDULE_NOT_STARTED) == [str(schedule_id)]


def test_a_first_gift_without_a_saved_method_leaves_the_schedule_waiting(world: World) -> None:
    schedule_id = start_monthly(world)
    session = world.provider.pay(page(world))
    session.payment_method_ref = None
    world.provider.payments[session.payment_ref] = replace(  # type: ignore[index]
        world.provider.payments[session.payment_ref],  # type: ignore[index]
        payment_method_ref=None,
    )
    complete(world)
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.PENDING_SETUP
    assert next(iter(world.ledger.gifts.values())).status is GiftStatus.SUCCEEDED
    assert alerts(world, AlertCode.SCHEDULE_NOT_STARTED) == [str(schedule_id)]


def test_a_failed_first_payment_never_starts_the_schedule(world: World) -> None:
    """Review F13: only a first payment that succeeded or is on its way starts it."""
    schedule_id = start_monthly(world)
    world.provider.pay(page(world), status=PaymentStatus.FAILED)
    complete(world)
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.PENDING_SETUP
    assert world.givers.methods == {}
    assert world.outbox.of(TemplateKind.SCHEDULE_CONFIRMATION) == []
    assert len(world.outbox.of(TemplateKind.GIFT_FAILED)) == 1


def test_a_first_bank_gift_on_its_way_starts_the_schedule(world: World) -> None:
    schedule_id = start_monthly(world, kind=MethodKind.BANK)
    world.provider.pay(page(world), kind=MethodKind.BANK, status=PaymentStatus.PROCESSING)
    complete(world)
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.ACTIVE


def test_a_bank_method_takes_the_checkouts_mandate(world: World) -> None:
    """Contract-gaps 10: Stripe keeps the mandate on the checkout, not the method."""
    schedule_id = start_monthly(world, kind=MethodKind.BANK)
    session = world.provider.pay(
        page(world), kind=MethodKind.BANK, status=PaymentStatus.PROCESSING, mandate_on_method=False
    )
    complete(world)
    (method,) = world.givers.methods.values()
    assert method.mandate_ref == session.mandate_ref is not None
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.ACTIVE


def test_a_later_start_saves_the_method_only_then_activates(world: World) -> None:
    schedule_id = start_monthly(world, start=TODAY + timedelta(days=9))
    session = world.provider.pay(page(world))
    result = fetched(world)
    assert result.mode is CheckoutMode.SETUP
    world.reads.locks.clear()
    done = complete(world, result)
    assert done == Completed(gift_id=None, schedule_id=schedule_id, already=False)
    row = world.scheduler.rows[schedule_id]
    assert row.status is ScheduleStatus.ACTIVE
    assert row.first_gift_taken is False
    assert world.ledger.gifts == {}
    (giver,) = world.givers.givers.values()
    assert giver.processor_customer_ref == session.customer_ref
    assert world.reads.locks == [str(schedule_id)]
    again = complete(world, result)
    assert again == Completed(gift_id=None, schedule_id=schedule_id, already=True)
    assert len(world.outbox.of(TemplateKind.SCHEDULE_CONFIRMATION)) == 1


def test_a_set_up_page_still_open_or_expired(world: World) -> None:
    schedule_id = start_monthly(world, start=TODAY + timedelta(days=9))
    result = fetched(world)
    assert complete(world, result).already is False
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.PENDING_SETUP
    world.provider.expire(result.checkout_ref)
    assert complete(world).already is False
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.CANCELLED
    (auth,) = world.ledger.authorizations.values()
    assert auth.revoked is RevocationReason.SCHEDULE_CANCELLED
    assert len(world.outbox.of(TemplateKind.SCHEDULE_CANCELLED)) == 1  # the giver is told
    assert complete(world).already is True


def test_a_set_up_completion_refuses_a_method_not_ready(world: World) -> None:
    schedule_id = start_monthly(world, start=TODAY + timedelta(days=9), kind=MethodKind.BANK)
    world.provider.pay(page(world), kind=MethodKind.BANK, setup_waiting=True)
    with pytest.raises(InvalidInput):
        complete(world)
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.PENDING_SETUP
    assert world.givers.methods == {}


def test_a_completed_set_up_must_name_the_saved_method(world: World) -> None:
    start_monthly(world, start=TODAY + timedelta(days=9))
    world.provider.pay(page(world))
    with pytest.raises(InvalidInput):
        complete(world, replace(fetched(world), payment_method_ref=None))


def test_a_set_up_page_that_is_not_the_schedules_changes_nothing(world: World) -> None:
    schedule_id = start_monthly(world, start=TODAY + timedelta(days=9))
    world.provider.pay(page(world))
    assert complete(world, replace(fetched(world), checkout_ref=ref("cs"))).already is True
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.PENDING_SETUP


def test_a_set_up_page_not_yet_named_is_not_found_so_the_webhook_tries_later(
    world: World,
) -> None:
    schedule_id = start_monthly(world, start=TODAY + timedelta(days=9))
    world.provider.pay(page(world))
    row = world.scheduler.rows[schedule_id]
    row.setup_checkout_ref = row.setup_account_id = None
    with pytest.raises(NotFound):
        complete(world)


@pytest.mark.parametrize("fail_detach", [False, True])
def test_a_set_up_finished_after_we_gave_up_keeps_nothing(world: World, fail_detach: bool) -> None:
    schedule_id = start_monthly(world, start=TODAY + timedelta(days=9))
    session = world.provider.pay(page(world))
    world.scheduler.cancel_schedule(None, schedule_id, at=EPOCH)
    world.provider.fail_detach = fail_detach
    assert complete(world).already is True
    assert world.givers.methods == {}
    assert world.provider.detached == ([] if fail_detach else [session.payment_method_ref])
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.CANCELLED


def test_a_set_up_finished_on_a_schedule_already_running_changes_nothing(world: World) -> None:
    schedule_id = start_monthly(world, start=TODAY + timedelta(days=9))
    world.provider.pay(page(world))
    complete(world)
    world.scheduler.rows[schedule_id].status = ScheduleStatus.PAUSED
    assert complete(world).already is True
    assert world.provider.detached == []


def test_a_bank_account_awaiting_verification_activates_once_verified(world: World) -> None:
    schedule_id = start_monthly(world, start=TODAY + timedelta(days=9), kind=MethodKind.BANK)
    world.provider.pay(page(world), kind=MethodKind.BANK, verified=False)
    complete(world)
    (method,) = world.givers.methods.values()
    (auth,) = world.ledger.authorizations.values()
    assert method.status is PaymentMethodStatus.PENDING_VERIFICATION
    assert auth.payment_method_id == method.id  # named, so it is not given up on
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.PENDING_SETUP
    assert world.service.expire_abandoned(world.tenant_id, at=LATER + timedelta(days=30)) == 0
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.PENDING_SETUP

    world.givers.set_payment_method_status(None, method.id, PaymentMethodStatus.ACTIVE, at=LATER)
    world.service.expire_abandoned(world.tenant_id, at=LATER + timedelta(days=31))
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.ACTIVE
    assert len(world.outbox.of(TemplateKind.SCHEDULE_CONFIRMATION)) == 1


def test_an_authorization_already_naming_another_method_is_not_changed(world: World) -> None:
    schedule_id = start_monthly(world, start=TODAY + timedelta(days=9))
    world.provider.pay(page(world))
    (auth,) = world.ledger.authorizations.values()
    auth.payment_method_id = new_uuid()  # type: ignore[assignment]
    named = auth.payment_method_id
    complete(world)
    assert auth.payment_method_id == named
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.PENDING_SETUP
    assert alerts(world, AlertCode.SCHEDULE_NOT_STARTED) == [str(schedule_id)]


def test_a_schedule_without_its_authorization_is_never_activated(world: World) -> None:
    schedule_id = start_monthly(world, start=TODAY + timedelta(days=9))
    world.provider.pay(page(world))
    for auth in world.ledger.authorizations.values():
        auth.revoked = RevocationReason.GIVER_STOPPED
    complete(world)
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.PENDING_SETUP
    assert alerts(world, AlertCode.SCHEDULE_NOT_STARTED) == [str(schedule_id)]


def test_an_expired_first_gift_cancels_its_schedule(world: World) -> None:
    schedule_id = start_monthly(world)
    (gift_id,) = world.ledger.gifts
    world.provider.expire(page(world))
    assert complete(world).already is False
    assert world.ledger.gifts[gift_id].status is GiftStatus.CANCELLED
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.CANCELLED
    assert complete(world).already is True


# --- The return page ---------------------------------------------------------------------------


def test_the_return_page_believes_nothing_in_its_address(world: World) -> None:
    gift_id = start_one_time(world)
    world.provider.pay(page(world))
    # A made-up checkout reference in the address is ignored.
    assert from_return(world, gift_id, "cs_FAKE_FORGED") is ReturnOutcome.COMPLETED
    assert world.ledger.gifts[gift_id].status is GiftStatus.SUCCEEDED
    assert from_return(world, new_uuid()) is ReturnOutcome.NOTHING_TO_DO
    assert from_return(world, "1 or 1=1") is ReturnOutcome.NOTHING_TO_DO


def test_the_return_page_never_applies_a_page_that_names_another_gift(world: World) -> None:
    gift_id = start_one_time(world)
    session = world.provider.only_session()
    world.provider.pay(page(world))
    session.request = replace(session.request, reference=str(new_uuid()))
    assert from_return(world, gift_id) is ReturnOutcome.NOT_FINISHED
    assert world.ledger.gifts[gift_id].status is GiftStatus.PENDING


def test_a_gift_without_a_page_has_nothing_to_ask_about(world: World) -> None:
    world.provider.fail_create = True
    with pytest.raises(ProviderError):
        start_one_time(world)
    (gift_id,) = world.ledger.gifts
    world.ledger.gifts[gift_id] = replace(world.ledger.gifts[gift_id], status=GiftStatus.PENDING)
    calls = list(world.factory.calls)
    assert from_return(world, gift_id) is ReturnOutcome.NOT_FINISHED
    assert world.factory.calls == calls  # no key opened


@pytest.mark.parametrize(
    ("status", "outcome"),
    [
        (GiftStatus.SUCCEEDED, ReturnOutcome.COMPLETED),
        (GiftStatus.CANCELLED, ReturnOutcome.NOTHING_TO_DO),
        (GiftStatus.FAILED, ReturnOutcome.NOTHING_TO_DO),
    ],
)
def test_a_final_gift_opens_no_key_and_asks_the_processor_nothing(
    world: World, status: GiftStatus, outcome: ReturnOutcome
) -> None:
    """Review F6: the public return page is no amplifier."""
    gift_id = start_one_time(world)
    world.ledger.gifts[gift_id] = replace(world.ledger.gifts[gift_id], status=status)
    keys, calls = list(world.factory.calls), list(world.provider.calls)
    assert from_return(world, gift_id) is outcome
    assert (world.factory.calls, world.provider.calls) == (keys, calls)


def test_the_return_page_finishes_a_set_up_through_its_stored_page(world: World) -> None:
    """Review F7: the page is the one stored with the schedule; the address's is a hint."""
    schedule_id = start_monthly(world, start=TODAY + timedelta(days=9))
    assert from_return(world, schedule_id) is ReturnOutcome.NOT_FINISHED  # still open
    world.provider.pay(page(world))
    assert from_return(world, schedule_id, "cs_FAKE_FORGED") is ReturnOutcome.COMPLETED
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.ACTIVE
    keys = list(world.factory.calls)
    assert from_return(world, schedule_id) is ReturnOutcome.COMPLETED
    assert world.factory.calls == keys  # set up: nothing asked again


def test_the_return_page_of_a_cancelled_or_unnamed_set_up(world: World) -> None:
    schedule_id = start_monthly(world, start=TODAY + timedelta(days=9))
    row = world.scheduler.rows[schedule_id]
    ref_, account = row.setup_checkout_ref, row.setup_account_id
    row.setup_checkout_ref = row.setup_account_id = None
    assert from_return(world, schedule_id) is ReturnOutcome.NOT_FINISHED
    row.setup_checkout_ref, row.setup_account_id = ref_, account
    world.provider.expire(page(world))
    assert from_return(world, schedule_id) is ReturnOutcome.NOTHING_TO_DO
    assert row.status is ScheduleStatus.CANCELLED
    assert from_return(world, schedule_id) is ReturnOutcome.NOTHING_TO_DO


def test_the_return_page_never_applies_a_set_up_page_of_another_schedule(world: World) -> None:
    schedule_id = start_monthly(world, start=TODAY + timedelta(days=9))
    session = world.provider.only_session()
    world.provider.pay(page(world))
    session.request = replace(session.request, reference=str(new_uuid()))
    assert from_return(world, schedule_id) is ReturnOutcome.NOT_FINISHED
    session.request = replace(
        session.request,
        reference=str(schedule_id),
        mode=CheckoutMode.PAYMENT,
        amount_cents=Cents(5000),
        attempt_reference=str(new_uuid()),
        save_method=False,
    )
    assert from_return(world, schedule_id) is ReturnOutcome.NOT_FINISHED
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.PENDING_SETUP


def test_the_return_page_asks_the_processor_everything_before_it_locks_a_row(
    world: World,
) -> None:
    """R5 as far as the request's transaction allows: the payment and the saved method are
    read before the completion lock is taken, so no lock is held while the processor is
    asked (integration-seams.md)."""
    schedule_id = start_monthly(world)
    (gift_id,) = world.ledger.gifts
    world.provider.pay(page(world))
    order: list[str] = []
    lock, fetch_payment, fetch_method = (
        world.reads.lock_reference,
        world.provider.fetch_payment,
        world.provider.fetch_payment_method,
    )
    world.reads.lock_reference = lambda *a: (order.append("lock"), lock(*a))[1]  # type: ignore[method-assign]
    world.provider.fetch_payment = lambda ref: (order.append("payment"), fetch_payment(ref))[1]  # type: ignore[method-assign]
    world.provider.fetch_payment_method = lambda ref: (  # type: ignore[method-assign]
        order.append("method"),
        fetch_method(ref),
    )[1]
    assert from_return(world, gift_id) is ReturnOutcome.COMPLETED
    assert order[:2] == ["payment", "method"]
    assert "lock" in order
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.ACTIVE


def _no_transaction_open(world: World, name: str) -> list[str]:
    """Wrap one processor read so that it records whether a transaction was open."""
    seen: list[str] = []
    original = getattr(world.provider, name)

    def checked(*args: object, **kwargs: object) -> object:
        seen.append("open" if world.open_transactions else "none")
        return original(*args, **kwargs)

    setattr(world.provider, name, checked)
    return seen


@pytest.mark.parametrize("recurring", [False, True])
def test_the_return_page_asks_the_processor_with_no_transaction_open(
    world: World, recurring: bool
) -> None:
    """R5 (integration-seams section 7): the page, its payment and its saved method are read
    between the return page's transactions, never inside one."""
    if recurring:
        start_monthly(world)
        (gift_id,) = world.ledger.gifts
    else:
        gift_id = start_one_time(world)
    world.provider.pay(page(world))
    seen = {
        name: _no_transaction_open(world, name)
        for name in ("fetch_checkout", "fetch_payment", "fetch_payment_method")
    }
    opened = world.transactions_opened
    assert from_return(world, gift_id) is ReturnOutcome.COMPLETED
    assert seen["fetch_checkout"] == ["none"]
    assert seen["fetch_payment"] == ["none"]
    assert seen["fetch_payment_method"] == (["none"] if recurring else [])
    assert world.transactions_opened - opened == 2
    assert world.open_transactions == 0


def test_a_set_up_returned_to_is_read_with_no_transaction_open(world: World) -> None:
    schedule_id = start_monthly(world, start=TODAY + timedelta(days=9))
    world.provider.pay(page(world))
    seen = _no_transaction_open(world, "fetch_checkout")
    method_seen = _no_transaction_open(world, "fetch_payment_method")
    assert from_return(world, schedule_id) is ReturnOutcome.COMPLETED
    assert seen == ["none"]
    assert method_seen == ["none"]


def test_a_page_still_open_needs_no_second_transaction(world: World) -> None:
    gift_id = start_one_time(world)
    opened = world.transactions_opened
    assert from_return(world, gift_id) is ReturnOutcome.NOT_FINISHED
    assert world.transactions_opened - opened == 1


def test_a_gift_finished_by_the_webhook_meanwhile_is_not_completed_again(world: World) -> None:
    """Between the fetch and the last transaction the processor's event finished the gift:
    the return page sees that under the lock and records nothing a second time."""
    gift_id = start_one_time(world)
    world.provider.pay(page(world))
    original = world.provider.fetch_payment

    def webhook_wins(ref: str) -> object:
        payment = original(ref)
        world.provider.fetch_payment = original  # type: ignore[method-assign]
        complete(world)  # the event, applied while the return page is between transactions
        return payment

    world.provider.fetch_payment = webhook_wins  # type: ignore[method-assign]
    events = len(world.ledger.events)
    assert from_return(world, gift_id) is ReturnOutcome.COMPLETED
    assert len(world.ledger.events) - events == 1  # only the event's own move
    assert_one_succeeded_gift(world, gift_id)


def test_a_set_up_finished_by_the_webhook_meanwhile_is_not_completed_again(
    world: World,
) -> None:
    schedule_id = start_monthly(world, start=TODAY + timedelta(days=9))
    world.provider.pay(page(world))
    original = world.provider.fetch_payment_method

    def webhook_wins(ref: str) -> object:
        method = original(ref)
        world.provider.fetch_payment_method = original  # type: ignore[method-assign]
        complete(world)
        return method

    world.provider.fetch_payment_method = webhook_wins  # type: ignore[method-assign]
    detached = len(world.provider.calls)
    assert from_return(world, schedule_id) is ReturnOutcome.COMPLETED
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.ACTIVE
    assert "detach_payment_method" not in world.provider.calls[detached:]


def test_a_set_up_cancelled_meanwhile_is_left_alone_with_no_processor_call_inside(
    world: World,
) -> None:
    """R5: between the fetch and the last transaction the set-up was stopped (the giver, or
    the sweep). The return page sees that under the lock and leaves it: it does not detach
    the saved method, which would be a processor call inside its transaction."""
    schedule_id = start_monthly(world, start=TODAY + timedelta(days=9))
    world.provider.pay(page(world))
    original = world.provider.fetch_payment_method

    def stopped_meanwhile(ref: str) -> object:
        method = original(ref)
        world.scheduler.cancel_schedule(world.conn, schedule_id, at=LATER)
        return method

    world.provider.fetch_payment_method = stopped_meanwhile  # type: ignore[method-assign]
    calls = len(world.provider.calls)
    assert from_return(world, schedule_id) is ReturnOutcome.NOTHING_TO_DO
    assert "detach_payment_method" not in world.provider.calls[calls:]
