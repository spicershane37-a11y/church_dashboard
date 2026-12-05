# SPDX-License-Identifier: AGPL-3.0-or-later
"""Completing a checkout: one path for the return and the webhook, safe in any order and any
number of times; payments that cannot be the gift's never change it."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from giving.contracts.checkout import Completed, GiftRequest
from giving.contracts.email import AlertCode, RecipientKind, TemplateKind
from giving.contracts.ledger import (
    AttemptStatus,
    Cadence,
    GiftStatus,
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
from giving.core.errors import InvalidId, InvalidInput, NotFound
from giving.core.ids import GiftId, ScheduleId, new_uuid
from giving.core.money import Cents
from tests.conftest import EPOCH
from tests.unit.checkout.fakes import World, person, ref

TODAY = date(2026, 12, 1)
LATER = EPOCH + timedelta(minutes=5)


def start_one_time(world: World, amount: int = 5000, **kw: object) -> GiftId:
    request = GiftRequest(fund_id=world.fund_id, amount_cents=Cents(amount), **person(), **kw)  # type: ignore[arg-type]
    world.service.start(None, request, at=EPOCH)
    return list(world.ledger.gifts)[-1]


def start_monthly(
    world: World, start: date = TODAY, kind: MethodKind = MethodKind.CARD
) -> ScheduleId:
    request = GiftRequest(
        fund_id=world.fund_id, amount_cents=Cents(5000), cadence=Cadence.MONTHLY,
        start_date=start, method_kind=kind, **person(),
    )  # fmt: skip
    world.service.start(None, request, at=EPOCH)
    return list(world.scheduler.rows)[-1]


def fetched(world: World, checkout_ref: str | None = None) -> CheckoutResult:
    session = world.provider.last_session() if checkout_ref is None else None
    return world.provider.fetch_checkout(checkout_ref or session.redirect.checkout_ref)  # type: ignore[union-attr]


def complete(world: World) -> Completed:
    return world.service.complete_checkout(None, fetched(world), at=LATER)


def from_return(world: World, gift_id: GiftId) -> Completed:
    return world.service.complete_from_return(
        None, reference=str(gift_id), checkout_ref=None, at=LATER
    )


# --- One gift, whatever the order ------------------------------------------------------------


def test_return_then_webhook_gives_one_gift(world: World) -> None:
    gift_id = start_one_time(world)
    world.provider.pay(world.provider.only_session().redirect.checkout_ref)

    first = from_return(world, gift_id)  # the giver's browser comes back first
    second = complete(world)  # then the processor's event

    assert first == Completed(gift_id=gift_id, schedule_id=None, already=False)
    assert second == Completed(gift_id=gift_id, schedule_id=None, already=True)
    assert_one_succeeded_gift(world, gift_id)


def test_webhook_then_return_gives_one_gift(world: World) -> None:
    gift_id = start_one_time(world)
    world.provider.pay(world.provider.only_session().redirect.checkout_ref)

    first = complete(world)
    second = from_return(world, gift_id)

    assert first.already is False
    assert second.already is True
    assert_one_succeeded_gift(world, gift_id)


@given(order=st.lists(st.sampled_from(["return", "webhook"]), min_size=1, max_size=6))
def test_any_number_of_returns_and_webhooks_in_any_order_give_one_gift(order: list[str]) -> None:
    world = World(EPOCH)
    gift_id = start_one_time(world)
    world.provider.pay(world.provider.only_session().redirect.checkout_ref)
    results = [from_return(world, gift_id) if o == "return" else complete(world) for o in order]
    assert [r.already for r in results] == [False] + [True] * (len(order) - 1)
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


def test_both_completions_wait_on_the_checkouts_lock_before_reading(world: World) -> None:
    gift_id = start_one_time(world)
    world.provider.pay(world.provider.only_session().redirect.checkout_ref)
    complete(world)
    complete(world)
    assert world.reads.locks == [str(gift_id), str(gift_id)]


def test_the_payment_facts_are_the_processors(world: World) -> None:
    gift_id = start_one_time(world)
    session = world.provider.pay(world.provider.only_session().redirect.checkout_ref)
    complete(world)
    facts = world.ledger.gift_facts[gift_id]
    payment = world.provider.payments[session.payment_ref]  # type: ignore[index]
    assert facts.payment_ref == payment.payment_ref
    assert facts.method_kind is MethodKind.CARD
    assert facts.payment_created_at == payment.created_at
    assert facts.funding is payment.funding
    assert facts.card_brand is payment.card_brand
    assert facts.payment_method_id is None  # a one-time gift saves no method


def test_the_processor_customer_is_stored_on_the_giver(world: World) -> None:
    start_one_time(world)
    session = world.provider.pay(world.provider.only_session().redirect.checkout_ref)
    complete(world)
    (giver,) = world.givers.givers.values()
    assert giver.processor_customer_ref == session.customer_ref


def test_a_different_customer_on_the_giver_does_not_lose_the_gift(world: World) -> None:
    gift_id = start_one_time(world)
    (giver_id,) = world.givers.givers
    session = world.provider.pay(world.provider.only_session().redirect.checkout_ref)
    world.givers.set_customer_ref(None, giver_id, "cus_FAKE999999")
    assert session.customer_ref != "cus_FAKE999999"
    complete(world)
    assert world.ledger.gifts[gift_id].status is GiftStatus.SUCCEEDED


def test_no_customer_reported_leaves_the_giver_alone(world: World) -> None:
    start_one_time(world)
    world.provider.pay(world.provider.only_session().redirect.checkout_ref, customer_ref=None)
    complete(world)
    (giver,) = world.givers.givers.values()
    assert giver.processor_customer_ref is None


# --- Bank gifts, failures, and pages still open ------------------------------------------------


def test_a_bank_gift_is_on_its_way_then_received(world: World) -> None:
    gift_id = start_one_time(world, method_kind=MethodKind.BANK)
    session = world.provider.pay(
        world.provider.only_session().redirect.checkout_ref,
        kind=MethodKind.BANK,
        status=PaymentStatus.PROCESSING,
    )
    assert complete(world).already is False
    assert world.ledger.gifts[gift_id].status is GiftStatus.PROCESSING
    assert world.ledger.attempts_of(gift_id)[0].status is AttemptStatus.PROCESSING
    assert world.outbox.of(TemplateKind.GIFT_RECEIPT) == []  # never counted before it arrives
    assert world.ledger.gift_facts[gift_id].funding is None

    payment_ref = session.payment_ref
    assert payment_ref is not None
    world.provider.payments[payment_ref] = replace(
        world.provider.payments[payment_ref], status=PaymentStatus.SUCCEEDED
    )
    assert complete(world).already is True
    assert world.ledger.gifts[gift_id].status is GiftStatus.SUCCEEDED
    assert world.ledger.attempts_of(gift_id)[0].status is AttemptStatus.SUCCEEDED
    assert len(world.outbox.of(TemplateKind.GIFT_RECEIPT)) == 1


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (PaymentStatus.FAILED, FailureCode.INSUFFICIENT_FUNDS),
        (PaymentStatus.CANCELED, FailureCode.OTHER),
    ],
)
def test_a_payment_that_failed_fails_the_gift_and_tells_the_giver(
    world: World, status: PaymentStatus, code: FailureCode
) -> None:
    gift_id = start_one_time(world)
    world.provider.pay(
        world.provider.only_session().redirect.checkout_ref,
        status=status,
        failure_code=FailureCode.INSUFFICIENT_FUNDS if status is PaymentStatus.FAILED else None,
    )
    complete(world)
    (attempt,) = world.ledger.attempts_of(gift_id)
    assert world.ledger.gifts[gift_id].status is GiftStatus.FAILED
    assert attempt.status is AttemptStatus.FAILED
    assert attempt.failure_code is code
    (notice,) = world.outbox.of(TemplateKind.GIFT_FAILED)
    assert notice.params == {
        "gift_id": str(gift_id),
        "attempt_id": str(attempt.id),
        "failure_code": code.value,
    }
    complete(world)
    assert len(world.outbox.of(TemplateKind.GIFT_FAILED)) == 1


def test_a_payment_that_needs_the_giver_changes_nothing_yet(world: World) -> None:
    gift_id = start_one_time(world)
    world.provider.pay(
        world.provider.only_session().redirect.checkout_ref, status=PaymentStatus.REQUIRES_ACTION
    )
    complete(world)
    assert world.ledger.gifts[gift_id].status is GiftStatus.PENDING
    assert world.ledger.attempts_of(gift_id)[0].status is AttemptStatus.STARTED


def test_a_page_still_open_changes_nothing(world: World) -> None:
    gift_id = start_one_time(world)
    assert complete(world) == Completed(gift_id=gift_id, schedule_id=None, already=False)
    assert world.ledger.gifts[gift_id].status is GiftStatus.PENDING


def test_an_expired_page_cancels_the_gift_once(world: World) -> None:
    gift_id = start_one_time(world)
    world.provider.expire(world.provider.only_session().redirect.checkout_ref)
    assert complete(world).already is False
    assert complete(world).already is True
    assert world.ledger.gifts[gift_id].status is GiftStatus.CANCELLED
    (attempt,) = world.ledger.attempts_of(gift_id)
    assert attempt.status is AttemptStatus.EXPIRED
    last = world.ledger.events_of(gift_id)[-1]
    assert last.reason is GiftEventReason.CHECKOUT_EXPIRED
    assert last.attempt_id == attempt.id
    assert world.outbox.emails == []


def test_a_completed_checkout_must_name_its_payment(world: World) -> None:
    start_one_time(world)
    world.provider.pay(world.provider.only_session().redirect.checkout_ref)
    with pytest.raises(InvalidInput):
        world.service.complete_checkout(None, replace(fetched(world), payment_ref=None), at=LATER)


def test_a_payment_with_no_method_kind_is_refused(world: World) -> None:
    start_one_time(world)
    session = world.provider.pay(world.provider.only_session().redirect.checkout_ref)
    assert session.payment_ref is not None
    world.provider.payments[session.payment_ref] = replace(
        world.provider.payments[session.payment_ref], method_kind=None
    )
    with pytest.raises(InvalidInput):
        world.service.complete_checkout(None, replace(fetched(world), method_kind=None), at=LATER)
    world.service.complete_checkout(None, fetched(world), at=LATER)  # the page's kind is used
    assert next(iter(world.ledger.gifts.values())).status is GiftStatus.SUCCEEDED


# --- References that are not ours, or not yet --------------------------------------------------


def test_a_reference_that_is_not_an_id_is_refused(world: World) -> None:
    start_one_time(world)
    with pytest.raises(InvalidId):
        world.service.complete_checkout(None, replace(fetched(world), reference="12"), at=LATER)


def test_a_gift_we_do_not_have_yet_is_not_found_so_the_webhook_tries_later(world: World) -> None:
    start_one_time(world)
    result = replace(fetched(world), reference=str(new_uuid()))
    with pytest.raises(NotFound):
        world.service.complete_checkout(None, result, at=LATER)
    result = replace(result, mode=CheckoutMode.SETUP)
    with pytest.raises(NotFound):
        world.service.complete_checkout(None, result, at=LATER)


# --- Payments that cannot be the gift's ---------------------------------------------------------


def assert_unmatched(world: World, gift_id: GiftId, reason: UnmatchedReason) -> None:
    (found,) = world.ledger.unmatched.values()
    assert found.reason is reason
    assert found.claimed_gift_id == gift_id
    (alert,) = world.outbox.of(TemplateKind.OFFICER_ALERT)
    assert alert.params == {
        "alert": AlertCode.UNMATCHED_PAYMENT.value,
        "subject_id": str(gift_id),
        "day": "2026-12-01",
    }
    assert alert.recipient.kind is RecipientKind.OFFICERS  # type: ignore[attr-defined]


def test_a_second_payment_for_a_paid_gift_is_unmatched_and_alerted(world: World) -> None:
    gift_id = start_one_time(world)
    session = world.provider.pay(world.provider.only_session().redirect.checkout_ref)
    complete(world)
    first_payment = session.payment_ref
    # The same page reports another payment for the same gift (paid twice).
    second = ref("pi")
    world.provider.payments[second] = replace(
        world.provider.payments[first_payment],  # type: ignore[index]
        payment_ref=second,
    )
    result = replace(fetched(world), payment_ref=second)
    assert world.service.complete_checkout(None, result, at=LATER).already is True
    assert world.service.complete_checkout(None, result, at=LATER).already is True
    gift = world.ledger.gifts[gift_id]
    assert gift.payment_ref == first_payment
    assert gift.status is GiftStatus.SUCCEEDED
    assert_unmatched(world, gift_id, UnmatchedReason.DUPLICATE_PAYMENT)
    assert len(world.outbox.of(TemplateKind.GIFT_RECEIPT)) == 1


def test_a_second_payment_while_the_first_is_processing_is_unmatched(world: World) -> None:
    gift_id = start_one_time(world, method_kind=MethodKind.BANK)
    session = world.provider.pay(
        world.provider.only_session().redirect.checkout_ref,
        kind=MethodKind.BANK,
        status=PaymentStatus.PROCESSING,
    )
    complete(world)
    world.ledger.gifts[gift_id] = replace(world.ledger.gifts[gift_id], payment_ref=None)
    second = ref("pi")
    world.provider.payments[second] = replace(
        world.provider.payments[session.payment_ref],  # type: ignore[index]
        payment_ref=second,
    )
    world.service.complete_checkout(None, replace(fetched(world), payment_ref=second), at=LATER)
    assert_unmatched(world, gift_id, UnmatchedReason.DUPLICATE_PAYMENT)
    assert world.ledger.gifts[gift_id].status is GiftStatus.PROCESSING


def test_a_payment_from_another_page_for_the_same_gift_is_unmatched(world: World) -> None:
    gift_id = start_one_time(world)
    session = world.provider.pay(world.provider.only_session().redirect.checkout_ref)
    other_page = replace(fetched(world), checkout_ref=ref("cs"))
    assert world.service.complete_checkout(None, other_page, at=LATER).already is True
    assert_unmatched(world, gift_id, UnmatchedReason.DUPLICATE_PAYMENT)
    assert world.ledger.gifts[gift_id].status is GiftStatus.PENDING
    # An unpaid other page is simply nothing to do.
    unpaid = replace(other_page, status=CheckoutStatus.EXPIRED, payment_ref=None)
    assert world.service.complete_checkout(None, unpaid, at=LATER).already is True
    world.service.complete_checkout(None, fetched(world), at=LATER)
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
    world.provider.pay(world.provider.only_session().redirect.checkout_ref, **change)  # type: ignore[arg-type]
    assert complete(world).already is False
    assert world.ledger.gifts[gift_id].status is GiftStatus.PENDING
    assert world.ledger.attempts_of(gift_id)[0].status is AttemptStatus.STARTED
    assert_unmatched(world, gift_id, reason)
    assert world.outbox.of(TemplateKind.GIFT_RECEIPT) == []


def test_a_payment_for_a_cancelled_gift_is_unmatched(world: World) -> None:
    gift_id = start_one_time(world)
    world.provider.pay(world.provider.only_session().redirect.checkout_ref)
    world.ledger.move_gift(
        None, gift_id, GiftStatus.CANCELLED, reason=GiftEventReason.GIVER_CANCELLED,
        at=EPOCH, zone="America/New_York",
    )  # fmt: skip
    complete(world)
    assert world.ledger.gifts[gift_id].status is GiftStatus.CANCELLED
    assert_unmatched(world, gift_id, UnmatchedReason.UNKNOWN_REFERENCE)


def test_a_gift_with_no_checkout_attempt_takes_no_payment(world: World) -> None:
    gift_id = start_one_time(world)
    world.provider.pay(world.provider.only_session().redirect.checkout_ref)
    world.ledger.attempts.clear()
    complete(world)
    assert world.ledger.gifts[gift_id].status is GiftStatus.PENDING
    assert_unmatched(world, gift_id, UnmatchedReason.UNKNOWN_REFERENCE)


# --- Repeating gifts ---------------------------------------------------------------------------


def test_a_first_gift_now_saves_the_method_and_activates_the_schedule(world: World) -> None:
    schedule_id = start_monthly(world)
    (gift_id,) = world.ledger.gifts
    session = world.provider.pay(world.provider.only_session().redirect.checkout_ref)
    done = from_return(world, gift_id)
    assert done == Completed(gift_id=gift_id, schedule_id=schedule_id, already=False)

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
    assert world.ledger.gift_facts[gift_id].payment_method_id == method.id
    (confirmation,) = world.outbox.of(TemplateKind.SCHEDULE_CONFIRMATION)
    assert confirmation.params == {
        "schedule_id": str(schedule_id),
        "authorization_id": str(auth.id),
    }
    assert complete(world).already is True
    assert len(world.outbox.of(TemplateKind.SCHEDULE_CONFIRMATION)) == 1


def test_a_live_account_reads_the_method_in_live_mode(world: World) -> None:
    world.factory.mode = ProviderMode.LIVE
    start_monthly(world)
    world.provider.pay(world.provider.only_session().redirect.checkout_ref)
    complete(world)
    assert len(world.givers.methods) == 1


def test_a_first_gift_without_a_saved_method_leaves_the_schedule_waiting(world: World) -> None:
    schedule_id = start_monthly(world)
    session = world.provider.pay(world.provider.only_session().redirect.checkout_ref)
    session.payment_method_ref = None
    world.provider.payments[session.payment_ref] = replace(  # type: ignore[index]
        world.provider.payments[session.payment_ref],  # type: ignore[index]
        payment_method_ref=None,
    )
    complete(world)
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.PENDING_SETUP
    assert next(iter(world.ledger.gifts.values())).status is GiftStatus.SUCCEEDED


def test_a_method_of_the_wrong_kind_never_activates_a_schedule(world: World) -> None:
    schedule_id = start_monthly(world, kind=MethodKind.CARD)
    world.provider.pay(world.provider.only_session().redirect.checkout_ref, kind=MethodKind.BANK)
    complete(world)
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.PENDING_SETUP
    (auth,) = world.ledger.authorizations.values()
    assert auth.payment_method_id is None
    # The money is still recorded: never lose a gift because of a mismatch.
    assert next(iter(world.ledger.gifts.values())).status is GiftStatus.SUCCEEDED


def test_a_later_start_saves_the_method_only_then_activates(world: World) -> None:
    schedule_id = start_monthly(world, start=TODAY + timedelta(days=9))
    session = world.provider.pay(world.provider.only_session().redirect.checkout_ref)
    result = fetched(world)
    assert result.mode is CheckoutMode.SETUP
    done = world.service.complete_checkout(None, result, at=LATER)
    assert done == Completed(gift_id=None, schedule_id=schedule_id, already=False)
    row = world.scheduler.rows[schedule_id]
    assert row.status is ScheduleStatus.ACTIVE
    assert row.first_gift_taken is False
    assert world.ledger.gifts == {}
    (giver,) = world.givers.givers.values()
    assert giver.processor_customer_ref == session.customer_ref
    assert world.reads.locks == [str(schedule_id)]
    again = world.service.complete_checkout(None, result, at=LATER)
    assert again == Completed(gift_id=None, schedule_id=schedule_id, already=True)
    assert len(world.outbox.of(TemplateKind.SCHEDULE_CONFIRMATION)) == 1


def test_a_set_up_page_still_open_or_expired(world: World) -> None:
    schedule_id = start_monthly(world, start=TODAY + timedelta(days=9))
    result = fetched(world)
    assert world.service.complete_checkout(None, result, at=LATER).already is False
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.PENDING_SETUP
    world.provider.expire(result.checkout_ref)
    assert world.service.complete_checkout(None, fetched(world), at=LATER).already is False
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.CANCELLED
    (auth,) = world.ledger.authorizations.values()
    assert auth.revoked is RevocationReason.SCHEDULE_CANCELLED
    assert world.service.complete_checkout(None, fetched(world), at=LATER).already is True


def test_a_completed_set_up_must_name_the_saved_method(world: World) -> None:
    start_monthly(world, start=TODAY + timedelta(days=9))
    world.provider.pay(world.provider.only_session().redirect.checkout_ref)
    with pytest.raises(InvalidInput):
        world.service.complete_checkout(
            None, replace(fetched(world), payment_method_ref=None), at=LATER
        )


@pytest.mark.parametrize("fail_detach", [False, True])
def test_a_set_up_finished_after_we_gave_up_keeps_nothing(world: World, fail_detach: bool) -> None:
    schedule_id = start_monthly(world, start=TODAY + timedelta(days=9))
    session = world.provider.pay(world.provider.only_session().redirect.checkout_ref)
    world.scheduler.cancel_schedule(None, schedule_id, at=EPOCH)
    world.provider.fail_detach = fail_detach
    done = world.service.complete_checkout(None, fetched(world), at=LATER)
    assert done.already is True
    assert world.givers.methods == {}
    assert world.provider.detached == ([] if fail_detach else [session.payment_method_ref])
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.CANCELLED


def test_a_bank_account_awaiting_verification_activates_once_verified(world: World) -> None:
    schedule_id = start_monthly(world, start=TODAY + timedelta(days=9), kind=MethodKind.BANK)
    world.provider.pay(
        world.provider.only_session().redirect.checkout_ref, kind=MethodKind.BANK, verified=False
    )
    world.service.complete_checkout(None, fetched(world), at=LATER)
    (method,) = world.givers.methods.values()
    (auth,) = world.ledger.authorizations.values()
    assert method.status is PaymentMethodStatus.PENDING_VERIFICATION
    assert auth.payment_method_id == method.id  # named, so it is not given up on
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.PENDING_SETUP
    assert world.service.expire_abandoned(None, at=LATER + timedelta(days=30)) == 0
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.PENDING_SETUP

    world.givers.set_payment_method_status(None, method.id, PaymentMethodStatus.ACTIVE, at=LATER)
    world.service.expire_abandoned(None, at=LATER + timedelta(days=31))
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.ACTIVE
    assert len(world.outbox.of(TemplateKind.SCHEDULE_CONFIRMATION)) == 1


def test_an_authorization_already_naming_another_method_is_not_changed(world: World) -> None:
    schedule_id = start_monthly(world, start=TODAY + timedelta(days=9))
    world.provider.pay(world.provider.only_session().redirect.checkout_ref)
    (auth,) = world.ledger.authorizations.values()
    giver_id = auth.giver_id
    from giving.contracts.provider import CardBrand, Funding, PaymentMethodState

    earlier = world.givers.save_payment_method(
        None,
        giver_id,
        PaymentMethodState(
            payment_method_ref=ref("pm"), customer_ref=None, kind=MethodKind.CARD,
            card_brand=CardBrand.VISA, bank_name=None, last4="4242", funding=Funding.DEBIT,
            mandate_ref=None, usable=True,
        ),
        vault=None,
        at=EPOCH,
    )  # fmt: skip
    auth.payment_method_id = earlier.id
    world.service.complete_checkout(None, fetched(world), at=LATER)
    assert auth.payment_method_id == earlier.id
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.PENDING_SETUP


def test_a_schedule_without_its_authorization_is_never_activated(world: World) -> None:
    schedule_id = start_monthly(world, start=TODAY + timedelta(days=9))
    world.provider.pay(world.provider.only_session().redirect.checkout_ref)
    for auth in world.ledger.authorizations.values():
        auth.revoked = RevocationReason.GIVER_STOPPED
    world.service.complete_checkout(None, fetched(world), at=LATER)
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.PENDING_SETUP


def test_an_expired_first_gift_cancels_its_schedule(world: World) -> None:
    schedule_id = start_monthly(world)
    (gift_id,) = world.ledger.gifts
    world.provider.expire(world.provider.only_session().redirect.checkout_ref)
    assert complete(world).already is False
    assert world.ledger.gifts[gift_id].status is GiftStatus.CANCELLED
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.CANCELLED
    assert complete(world).already is True


def test_a_method_the_processor_will_not_return_is_an_error(world: World) -> None:
    start_monthly(world, start=TODAY + timedelta(days=9))
    session = world.provider.pay(world.provider.only_session().redirect.checkout_ref)
    method_ref = session.payment_method_ref
    assert method_ref is not None
    world.provider.methods[method_ref] = replace(
        world.provider.methods[method_ref], payment_method_ref=ref("pm")
    )
    with pytest.raises(ProviderError):
        world.service.complete_checkout(None, fetched(world), at=LATER)


# --- The return page ---------------------------------------------------------------------------


def test_the_return_page_believes_nothing_in_its_address(world: World) -> None:
    gift_id = start_one_time(world)
    world.provider.pay(world.provider.only_session().redirect.checkout_ref)
    # A made-up checkout reference in the address is ignored for a gift.
    done = world.service.complete_from_return(
        None, reference=str(gift_id), checkout_ref="cs_FAKE_FORGED", at=LATER
    )
    assert done.already is False
    assert world.ledger.gifts[gift_id].status is GiftStatus.SUCCEEDED
    with pytest.raises(NotFound):
        from_return(world, GiftId(new_uuid()))
    with pytest.raises(InvalidId):
        world.service.complete_from_return(None, reference="1 or 1=1", checkout_ref=None, at=LATER)


def test_the_return_page_refuses_a_page_that_names_another_gift(world: World) -> None:
    gift_id = start_one_time(world)
    session = world.provider.only_session()
    session.request = replace(session.request, reference=str(new_uuid()))
    with pytest.raises(InvalidInput):
        from_return(world, gift_id)


def test_a_gift_without_a_page_has_nothing_to_return_to(world: World) -> None:
    world.provider.url_scheme = "http://"
    with pytest.raises(ProviderError):
        start_one_time(world)
    (gift_id,) = world.ledger.gifts
    with pytest.raises(NotFound):
        from_return(world, gift_id)


def test_the_return_page_finishes_a_set_up_only_through_the_processor(world: World) -> None:
    schedule_id = start_monthly(world, start=TODAY + timedelta(days=9))
    checkout_ref = world.provider.only_session().redirect.checkout_ref
    world.provider.pay(checkout_ref)
    no_ref = world.service.complete_from_return(
        None, reference=str(schedule_id), checkout_ref=None, at=LATER
    )
    assert no_ref == Completed(gift_id=None, schedule_id=schedule_id, already=False)
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.PENDING_SETUP
    done = world.service.complete_from_return(
        None, reference=str(schedule_id), checkout_ref=checkout_ref, at=LATER
    )
    assert done.already is False
    assert world.scheduler.rows[schedule_id].status is ScheduleStatus.ACTIVE


def test_the_return_page_refuses_a_set_up_page_of_another_schedule(world: World) -> None:
    first = start_monthly(world, start=TODAY + timedelta(days=9))
    first_ref = world.provider.only_session().redirect.checkout_ref
    second = start_monthly(world, start=TODAY + timedelta(days=10))
    world.provider.pay(first_ref)
    with pytest.raises(InvalidInput):
        world.service.complete_from_return(
            None, reference=str(second), checkout_ref=first_ref, at=LATER
        )
    assert world.scheduler.rows[second].status is ScheduleStatus.PENDING_SETUP
    assert world.scheduler.rows[first].status is ScheduleStatus.PENDING_SETUP
    one_time = start_one_time(world)
    del one_time
    pay_ref = world.provider.last_session().redirect.checkout_ref
    with pytest.raises(InvalidInput):
        world.service.complete_from_return(
            None, reference=str(second), checkout_ref=pay_ref, at=LATER
        )


def test_the_return_page_for_nothing_we_know(world: World) -> None:
    with pytest.raises(NotFound):
        world.service.complete_from_return(
            None, reference=str(new_uuid()), checkout_ref="cs_FAKE000001", at=LATER
        )
