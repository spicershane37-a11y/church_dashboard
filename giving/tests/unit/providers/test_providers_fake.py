# SPDX-License-Identifier: AGPL-3.0-or-later
"""``FakeProvider``: every scripted outcome, and Stripe's behaviour where the program could
notice the difference (idempotency, attempt lookup, signed events, payouts)."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest

from giving.contracts.fake_provider import ChargeScript, EventOrder, Scenario
from giving.contracts.provider import (
    CardBrand,
    ChargeResult,
    ChargeStatus,
    CheckoutMode,
    CheckoutRequest,
    CheckoutStatus,
    DisputeStatus,
    FailureCode,
    Funding,
    KeyKind,
    LookupResult,
    MethodKind,
    ObjectGone,
    OutcomeUnknown,
    PaymentStatus,
    PayoutLineCategory,
    PayoutStatus,
    ProviderError,
    ProviderEvent,
    ProviderObjectKind,
    ProviderUnavailable,
    RefundStatus,
    Resolution,
    ResolverAction,
    SavedChargeRequest,
    WebhookRejected,
    resolve_lookup,
    resolver_action,
)
from giving.core.clock import FakeClock
from giving.core.errors import Conflict, InvalidInput
from giving.core.money import Cents
from giving.providers.fake import (
    DISPUTE_FEE,
    IDEMPOTENCY_KEPT,
    FakeProvider,
    safe_capabilities,
)

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
SECRET = "whsec_FAKE001"
S = Scenario


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(NOW)


@pytest.fixture
def fake(clock: FakeClock) -> FakeProvider:
    return FakeProvider(clock, account_ref="acct_FAKE001", webhook_secret=SECRET)


def charge(
    kind: MethodKind = MethodKind.CARD,
    *,
    attempt: str = "attempt-1",
    amount: int = 5000,
    method: str | None = None,
    customer: str = "cus_FAKE001",
) -> SavedChargeRequest:
    bank = kind is MethodKind.BANK
    return SavedChargeRequest(
        customer_ref=customer,
        payment_method_ref=method or ("pm_FAKEBANK" if bank else "pm_FAKECARD"),
        method_kind=kind,
        amount_cents=Cents(amount),
        reference="gift-1",
        attempt_reference=attempt,
        description="Gift gift-1",
        mandate_ref="mandate_FAKE1" if bank else None,
    )


def page(**changes: Any) -> CheckoutRequest:
    values: dict[str, Any] = {
        "mode": CheckoutMode.PAYMENT,
        "amount_cents": Cents(5000),
        "method_kinds": (MethodKind.BANK, MethodKind.CARD),
        "reference": "gift-1",
        "attempt_reference": "attempt-1",
        "customer_ref": None,
        "success_url": "https://church.example.test/thanks",
        "cancel_url": "https://church.example.test/give",
        "description": "Gift to General Fund",
        "save_method": True,
    }
    values.update(changes)
    return CheckoutRequest(**values)


def setup_page(**changes: Any) -> CheckoutRequest:
    return page(
        mode=CheckoutMode.SETUP,
        amount_cents=None,
        attempt_reference=None,
        reference="schedule-1",
        **changes,
    )


def types(fake: FakeProvider) -> list[str]:
    return [fake.verify_webhook(e.body, e.headers).type for e in fake.take_events()]


def later(clock: FakeClock, fake: FakeProvider, delta: timedelta) -> None:
    clock.advance(delta)
    fake.advance()


# --- Saved charges, one scenario at a time -----------------------------------------------------


def test_an_unscripted_card_charge_succeeds_with_stripes_fee(fake: FakeProvider) -> None:
    result = fake.charge_saved(charge(), idempotency_key="k1")
    assert result.status is ChargeStatus.SUCCEEDED
    assert result.payment_ref
    state = fake.fetch_payment(result.payment_ref)
    assert state.status is PaymentStatus.SUCCEEDED
    assert (state.reference, state.attempt_reference) == ("gift-1", "attempt-1")
    assert state.fee_cents == 175  # 2.9% of $50.00 + 30 cents
    assert (state.card_brand, state.funding, state.card_country) == (
        CardBrand.VISA,
        Funding.DEBIT,
        "US",
    )
    assert state.created_at == NOW
    assert types(fake) == ["payment_intent.succeeded"]
    assert fake.calls == ["charge_saved", "fetch_payment", "verify_webhook"]


def test_a_scripted_card_describes_the_payment(fake: FakeProvider) -> None:
    fake.script_charges(
        ChargeScript(card_brand=CardBrand.AMEX, funding=Funding.CREDIT, card_country="GB")
    )
    result = fake.charge_saved(charge(), idempotency_key="k1")
    assert result.payment_ref is not None
    state = fake.fetch_payment(result.payment_ref)
    assert (state.card_brand, state.funding, state.card_country) == (
        CardBrand.AMEX,
        Funding.CREDIT,
        "GB",
    )


@pytest.mark.parametrize(
    "code", [FailureCode.INSUFFICIENT_FUNDS, FailureCode.EXPIRED_CARD, FailureCode.DO_NOT_HONOR]
)
def test_a_decline_fails_with_its_code_and_moves_no_money(
    fake: FakeProvider, code: FailureCode
) -> None:
    fake.script_charges(ChargeScript(S.DECLINE, failure_code=code))
    result = fake.charge_saved(charge(), idempotency_key="k1")
    assert (result.status, result.failure_code) == (ChargeStatus.FAILED, code)
    assert result.processor_code == f"card_declined/{code.value}"
    assert result.payment_ref is not None
    assert fake.fetch_payment(result.payment_ref).status is PaymentStatus.FAILED
    assert types(fake) == ["payment_intent.payment_failed"]
    with pytest.raises(Conflict):
        fake.add_payout()


def test_authentication_required_off_session(fake: FakeProvider) -> None:
    fake.script_charges(ChargeScript(S.REQUIRES_ACTION))
    result = fake.charge_saved(charge(), idempotency_key="k1")
    assert result.status is ChargeStatus.REQUIRES_ACTION
    assert result.failure_code is FailureCode.AUTHENTICATION_REQUIRED
    assert types(fake) == ["payment_intent.requires_action"]


def test_a_bank_debit_processes_then_settles(fake: FakeProvider, clock: FakeClock) -> None:
    fake.script_charges(ChargeScript(S.BANK_SETTLES, settle_after=timedelta(days=4)))
    result = fake.charge_saved(charge(MethodKind.BANK), idempotency_key="k1")
    assert result.status is ChargeStatus.PROCESSING
    assert result.payment_ref
    later(clock, fake, timedelta(days=3, hours=23))
    assert fake.fetch_payment(result.payment_ref).status is PaymentStatus.PROCESSING
    later(clock, fake, timedelta(hours=1))
    state = fake.fetch_payment(result.payment_ref)
    assert state.status is PaymentStatus.SUCCEEDED
    assert state.fee_cents == 40  # 0.8% of $50.00
    assert (state.card_brand, state.funding, state.method_kind) == (None, None, MethodKind.BANK)
    assert types(fake) == ["payment_intent.processing", "payment_intent.succeeded"]


def test_an_unscripted_bank_debit_also_settles_rather_than_succeeding_at_once(
    fake: FakeProvider, clock: FakeClock
) -> None:
    result = fake.charge_saved(charge(MethodKind.BANK), idempotency_key="k1")
    assert result.status is ChargeStatus.PROCESSING
    later(clock, fake, timedelta(days=4))
    assert result.payment_ref
    assert fake.fetch_payment(result.payment_ref).status is PaymentStatus.SUCCEEDED


def test_the_bank_fee_is_capped(fake: FakeProvider, clock: FakeClock) -> None:
    result = fake.charge_saved(charge(MethodKind.BANK, amount=1_000_000), idempotency_key="k1")
    later(clock, fake, timedelta(days=4))
    assert result.payment_ref
    assert fake.fetch_payment(result.payment_ref).fee_cents == 500


def test_a_bank_debit_that_fails_days_later(fake: FakeProvider, clock: FakeClock) -> None:
    fake.script_charges(ChargeScript(S.BANK_FAILS, failure_code=FailureCode.ACCOUNT_CLOSED))
    result = fake.charge_saved(charge(MethodKind.BANK), idempotency_key="k1")
    later(clock, fake, timedelta(days=4))
    assert result.payment_ref is not None
    state = fake.fetch_payment(result.payment_ref)
    assert (state.status, state.failure_code, state.processor_code) == (
        PaymentStatus.FAILED,
        FailureCode.ACCOUNT_CLOSED,
        "R02",
    )
    assert types(fake) == ["payment_intent.processing", "payment_intent.payment_failed"]


def test_a_bank_failure_without_a_nacha_code_keeps_ours(
    fake: FakeProvider, clock: FakeClock
) -> None:
    fake.script_charges(ChargeScript(S.BANK_FAILS, failure_code=FailureCode.OTHER))
    result = fake.charge_saved(charge(MethodKind.BANK), idempotency_key="k1")
    later(clock, fake, timedelta(days=4))
    assert result.payment_ref
    assert fake.fetch_payment(result.payment_ref).processor_code == "other"


def test_a_bank_debit_returned_after_success(fake: FakeProvider, clock: FakeClock) -> None:
    fake.script_charges(ChargeScript(S.SUCCEEDS_THEN_RETURNED, delay=timedelta(days=2)))
    result = fake.charge_saved(charge(MethodKind.BANK), idempotency_key="k1")
    assert result.payment_ref is not None
    later(clock, fake, timedelta(days=4))
    assert not fake.fetch_payment(result.payment_ref).returned_after_success
    later(clock, fake, timedelta(days=2))
    state = fake.fetch_payment(result.payment_ref)
    assert state.status is PaymentStatus.SUCCEEDED
    assert state.returned_after_success
    assert (state.failure_code, state.processor_code) == (FailureCode.INSUFFICIENT_FUNDS, "R01")
    events = [fake.verify_webhook(e.body, e.headers) for e in fake.take_events()]
    assert [e.type for e in events][-1] == "charge.failed"
    assert (events[-1].object_kind, events[-1].object_ref) == (
        ProviderObjectKind.PAYMENT,
        result.payment_ref,
    )
    payout = fake.add_payout()
    lines = list(fake.list_payout_lines(payout))
    assert [ln.category for ln in lines] == [
        PayoutLineCategory.CHARGE,
        PayoutLineCategory.RETURN,
        PayoutLineCategory.PAYOUT,
    ]
    assert lines[1].gross_cents == -5000


@pytest.mark.parametrize(
    ("scenario", "status"),
    [
        (S.SUCCEEDS_THEN_DISPUTE_WON, DisputeStatus.WON),
        (S.SUCCEEDS_THEN_DISPUTE_LOST, DisputeStatus.LOST),
    ],
)
def test_a_dispute_opens_then_closes(
    fake: FakeProvider, clock: FakeClock, scenario: Scenario, status: DisputeStatus
) -> None:
    fake.script_charges(ChargeScript(scenario, delay=timedelta(days=10)))
    result = fake.charge_saved(charge(), idempotency_key="k1")
    later(clock, fake, timedelta(days=10))
    events = [fake.verify_webhook(e.body, e.headers) for e in fake.take_events()]
    dispute_event = events[1]
    assert dispute_event.type == "charge.dispute.created"
    opened = fake.fetch_event_object(dispute_event).dispute
    assert opened is not None
    assert opened.status is DisputeStatus.OPEN
    assert (opened.payment_ref, opened.amount_cents) == (result.payment_ref, 5000)
    later(clock, fake, timedelta(days=10))
    closed = fake.fetch_event_object(dispute_event).dispute
    assert closed is not None
    assert closed.status is status
    tail = [e.type for e in (fake.verify_webhook(x.body, x.headers) for x in fake.take_events())]
    won = status is DisputeStatus.WON
    assert tail == (["charge.dispute.funds_reinstated"] if won else []) + ["charge.dispute.closed"]
    lines = list(fake.list_payout_lines(fake.add_payout()))
    categories = [ln.category for ln in lines]
    assert PayoutLineCategory.DISPUTE in categories
    assert (PayoutLineCategory.DISPUTE_REVERSAL in categories) is won
    dispute_line = lines[categories.index(PayoutLineCategory.DISPUTE)]
    assert (dispute_line.gross_cents, dispute_line.fee_cents) == (-5000, DISPUTE_FEE)


@pytest.mark.parametrize("refund_cents", [None, Cents(2000)])
def test_a_refund_made_in_the_dashboard(
    fake: FakeProvider, clock: FakeClock, refund_cents: Cents | None
) -> None:
    fake.script_charges(ChargeScript(S.SUCCEEDS_THEN_REFUNDED, refund_cents=refund_cents))
    result = fake.charge_saved(charge(), idempotency_key="k1")
    later(clock, fake, timedelta(days=1))
    events = [fake.verify_webhook(e.body, e.headers) for e in fake.take_events()]
    assert [e.type for e in events] == [
        "payment_intent.succeeded",
        "charge.refunded",
        "refund.created",
    ]
    assert events[1].object_ref == result.payment_ref  # charge events are about the payment
    refund = fake.fetch_event_object(events[2]).refund
    assert refund is not None
    assert (refund.amount_cents, refund.status, refund.payment_ref) == (
        refund_cents or 5000,
        RefundStatus.SUCCEEDED,
        result.payment_ref,
    )


def test_a_refund_that_fails_later(fake: FakeProvider, clock: FakeClock) -> None:
    fake.script_charges(ChargeScript(S.SUCCEEDS_THEN_REFUND_FAILS))
    fake.charge_saved(charge(), idempotency_key="k1")
    later(clock, fake, timedelta(days=1))
    later(clock, fake, timedelta(days=1))
    events = [fake.verify_webhook(e.body, e.headers) for e in fake.take_events()]
    assert [e.type for e in events][-1] == "refund.failed"
    refund = fake.fetch_event_object(events[-1]).refund
    assert refund is not None
    assert refund.status is RefundStatus.FAILED
    lines = list(fake.list_payout_lines(fake.add_payout()))
    refunds = [
        (ln.category, ln.gross_cents, ln.source_ref)
        for ln in lines
        if ln.category in {PayoutLineCategory.REFUND, PayoutLineCategory.REFUND_FAILURE}
    ]
    assert refunds == [
        (PayoutLineCategory.REFUND, -5000, refund.refund_ref),
        (PayoutLineCategory.REFUND_FAILURE, 5000, refund.refund_ref),  # contract-gaps 33
    ]


def test_a_refund_larger_than_the_payment_cannot_be_scripted(fake: FakeProvider) -> None:
    fake.script_charges(ChargeScript(S.SUCCEEDS_THEN_REFUNDED, refund_cents=Cents(5001)))
    with pytest.raises(InvalidInput):
        fake.charge_saved(charge(), idempotency_key="k1")


# --- Calls that fail, time out or answer late (D19, D32) ---------------------------------------


def test_unavailable_means_nothing_happened_and_a_retry_charges_once(fake: FakeProvider) -> None:
    fake.script_charges(ChargeScript(S.UNAVAILABLE))
    with pytest.raises(ProviderUnavailable):
        fake.charge_saved(charge(), idempotency_key="k1")
    assert (
        fake.find_payment_for_attempt("attempt-1", customer_ref=None, created_after=NOW).result
        is LookupResult.NOT_FOUND
    )
    assert fake.charge_saved(charge(), idempotency_key="k1").status is ChargeStatus.SUCCEEDED


def test_a_timeout_after_the_charge_is_unknown_and_the_replay_returns_it(
    fake: FakeProvider,
) -> None:
    fake.script_charges(ChargeScript(S.TIMEOUT_AFTER_CHARGE))
    with pytest.raises(OutcomeUnknown) as raised:
        fake.charge_saved(charge(), idempotency_key="k1")
    assert raised.value.idempotency_key == "k1"
    found = fake.find_payment_for_attempt(
        "attempt-1", customer_ref="cus_FAKE001", created_after=NOW
    )
    assert found.result is LookupResult.FOUND
    assert found.payment is not None
    replay = fake.charge_saved(charge(), idempotency_key="k1")
    assert replay == ChargeResult(ChargeStatus.SUCCEEDED, found.payment.payment_ref)
    assert len([e for e in fake.take_events() if b"payment_intent.succeeded" in e.body]) == 1


def test_a_timeout_before_the_charge_is_unknown_and_the_replay_performs_it(
    fake: FakeProvider,
) -> None:
    fake.script_charges(
        ChargeScript(S.TIMEOUT_NO_CHARGE),
        ChargeScript(S.DECLINE, failure_code=FailureCode.GENERIC_DECLINE),
    )
    with pytest.raises(OutcomeUnknown):
        fake.charge_saved(charge(), idempotency_key="k1")
    assert (
        fake.find_payment_for_attempt("attempt-1", customer_ref=None, created_after=NOW).result
        is LookupResult.NOT_FOUND
    )
    # The replay is the first real request: it consumes the next script.
    assert fake.charge_saved(charge(), idempotency_key="k1").status is ChargeStatus.FAILED


def test_a_slow_answer_lands_later_and_a_replay_meanwhile_is_still_unknown(
    fake: FakeProvider, clock: FakeClock
) -> None:
    fake.script_charges(ChargeScript(S.SLOW_ANSWER, delay=timedelta(minutes=2)))
    with pytest.raises(OutcomeUnknown):
        fake.charge_saved(charge(), idempotency_key="k1")
    with pytest.raises(OutcomeUnknown, match="still running"):
        fake.charge_saved(charge(), idempotency_key="k1")
    assert (
        fake.find_payment_for_attempt("attempt-1", customer_ref=None, created_after=NOW).result
        is LookupResult.NOT_FOUND
    )
    later(clock, fake, timedelta(minutes=2))
    replay = fake.charge_saved(charge(), idempotency_key="k1")
    assert replay.status is ChargeStatus.SUCCEEDED
    found = fake.find_payment_for_attempt("attempt-1", customer_ref=None, created_after=NOW)
    assert found.payment is not None
    assert found.payment.payment_ref == replay.payment_ref


def test_a_replay_with_other_parameters_is_unknown_because_the_first_did_run(
    fake: FakeProvider,
) -> None:
    """Review P04-7: as StripeProvider reads Stripe's 400 idempotency_error."""
    first = fake.charge_saved(charge(), idempotency_key="k1")
    with pytest.raises(OutcomeUnknown, match="another request"):
        fake.charge_saved(charge(amount=5001), idempotency_key="k1")
    assert fake.charge_saved(charge(), idempotency_key="k1") == first  # the key still holds it


def test_a_key_is_forgotten_after_a_day_and_a_late_replay_charges_twice(
    fake: FakeProvider, clock: FakeClock
) -> None:
    """Why the resolver must not replay after its window (decision D32)."""
    first = fake.charge_saved(charge(), idempotency_key="k1")
    clock.advance(IDEMPOTENCY_KEPT - timedelta(seconds=1))
    assert fake.charge_saved(charge(), idempotency_key="k1") == first
    clock.advance(timedelta(seconds=1))
    second = fake.charge_saved(charge(), idempotency_key="k1")
    assert second.payment_ref != first.payment_ref
    lookup = fake.find_payment_for_attempt("attempt-1", customer_ref=None, created_after=NOW)
    assert lookup.result is LookupResult.CANNOT_TELL


def test_the_contract_resolver_and_the_fake_agree_on_a_lost_answer(
    fake: FakeProvider, clock: FakeClock
) -> None:
    fake.script_charges(ChargeScript(S.TIMEOUT_AFTER_CHARGE))
    with pytest.raises(OutcomeUnknown):
        fake.charge_saved(charge(), idempotency_key="k1")
    clock.advance(timedelta(hours=21))
    assert (
        resolver_action(now=clock.now(), started_at=NOW, still_wanted=True)
        is ResolverAction.LOOK_UP
    )
    lookup = fake.find_payment_for_attempt(
        "attempt-1", customer_ref="cus_FAKE001", created_after=NOW - timedelta(minutes=1)
    )
    assert resolve_lookup(lookup, now=clock.now(), started_at=NOW) is Resolution.PAYMENT_FOUND


def test_lookup_filters_by_customer_and_time(fake: FakeProvider, clock: FakeClock) -> None:
    fake.charge_saved(charge(), idempotency_key="k1")
    assert (
        fake.find_payment_for_attempt(
            "attempt-1", customer_ref="cus_FAKE999", created_after=NOW
        ).result
        is LookupResult.NOT_FOUND
    )
    assert (
        fake.find_payment_for_attempt(
            "attempt-1", customer_ref=None, created_after=NOW + timedelta(seconds=1)
        ).result
        is LookupResult.NOT_FOUND
    )


@pytest.mark.parametrize(
    ("scenario", "kind"),
    [
        (S.BANK_SETTLES, MethodKind.CARD),
        (S.BANK_FAILS, MethodKind.CARD),
        (S.SUCCEEDS_THEN_RETURNED, MethodKind.CARD),
        (S.REQUIRES_ACTION, MethodKind.BANK),
    ],
)
def test_an_impossible_script_is_a_test_mistake(
    fake: FakeProvider, scenario: Scenario, kind: MethodKind
) -> None:
    code = FailureCode.OTHER if scenario is S.BANK_FAILS else None
    fake.script_charges(ChargeScript(scenario, failure_code=code))
    with pytest.raises(InvalidInput):
        fake.charge_saved(charge(kind), idempotency_key="k1")


# --- Payment methods ---------------------------------------------------------------------------


def test_a_method_the_fake_never_saw_is_adopted_for_the_customer(fake: FakeProvider) -> None:
    fake.charge_saved(charge(MethodKind.BANK), idempotency_key="k1")
    with pytest.raises(ProviderError, match="not attached to this customer"):
        fake.charge_saved(
            charge(MethodKind.BANK, customer="cus_FAKE999", attempt="a2"), idempotency_key="k2"
        )
    with pytest.raises(ProviderError, match="kind"):
        fake.charge_saved(
            charge(MethodKind.CARD, method="pm_FAKEBANK", attempt="a3"), idempotency_key="k3"
        )
    other_mandate = SavedChargeRequest(
        customer_ref="cus_FAKE001",
        payment_method_ref="pm_FAKEBANK",
        method_kind=MethodKind.BANK,
        amount_cents=Cents(100),
        reference="g",
        attempt_reference="a4",
        description="Gift g",
        mandate_ref="mandate_FAKE2",
    )
    with pytest.raises(ProviderError, match="mandate"):
        fake.charge_saved(other_mandate, idempotency_key="k4")


def test_a_detached_method_cannot_be_charged(fake: FakeProvider) -> None:
    fake.charge_saved(charge(), idempotency_key="k1")
    fake.take_events()
    fake.detach_payment_method("pm_FAKECARD")
    fake.detach_payment_method("pm_FAKECARD")  # again: not an error, no second event
    assert types(fake) == ["payment_method.detached"]
    with pytest.raises(ProviderError):
        fake.charge_saved(charge(attempt="a2"), idempotency_key="k2")
    event = ProviderEvent(
        "evt_FAKE1",
        "payment_method.detached",
        ProviderObjectKind.PAYMENT_METHOD,
        "pm_FAKECARD",
        False,
        NOW,
    )
    state = fake.fetch_event_object(event).payment_method
    assert state is not None
    assert not state.usable
    assert state.customer_ref is None


def test_detaching_a_method_it_never_had_is_an_error_like_stripes_404(
    fake: FakeProvider,
) -> None:
    with pytest.raises(ProviderError, match="no such payment method"):
        fake.detach_payment_method("pm_FAKEGONE")
    assert fake.take_events() == []


# --- Hosted checkout ---------------------------------------------------------------------------


def test_a_card_checkout_makes_the_customer_and_pays(fake: FakeProvider) -> None:
    redirect = fake.create_checkout(page(), idempotency_key="gift-1-1")
    assert redirect.url.startswith("https://")
    assert redirect.expires_at == NOW + timedelta(hours=24)
    assert fake.fetch_checkout(redirect.checkout_ref).status is CheckoutStatus.OPEN
    result = fake.complete_checkout(redirect.checkout_ref, method_kind=MethodKind.CARD)
    assert result.status is CheckoutStatus.COMPLETE
    assert result.customer_ref
    assert result.payment_ref
    assert result.payment_method_ref
    assert (result.method_kind, result.mandate_ref, result.amount_cents) == (
        MethodKind.CARD,
        None,
        5000,
    )
    assert fake.fetch_checkout(redirect.checkout_ref) == result
    payment = fake.fetch_payment(result.payment_ref)
    assert (payment.reference, payment.attempt_reference, payment.status) == (
        "gift-1",
        "attempt-1",
        PaymentStatus.SUCCEEDED,
    )
    assert types(fake) == [
        "payment_intent.succeeded",
        "checkout.session.completed",
        "payment_method.attached",
    ]
    # The saved method can be charged off-session later.
    later_charge = SavedChargeRequest(
        customer_ref=result.customer_ref,
        payment_method_ref=result.payment_method_ref,
        method_kind=MethodKind.CARD,
        amount_cents=Cents(1000),
        reference="gift-2",
        attempt_reference="attempt-2",
        description="Gift gift-2",
    )
    assert (
        fake.charge_saved(later_charge, idempotency_key="gift-2-1").status is ChargeStatus.SUCCEEDED
    )


def test_the_same_checkout_asked_twice_is_one_page(fake: FakeProvider) -> None:
    first = fake.create_checkout(page(), idempotency_key="gift-1-1")
    assert fake.create_checkout(page(), idempotency_key="gift-1-1") == first
    with pytest.raises(ProviderError):
        fake.create_checkout(page(amount_cents=Cents(6000)), idempotency_key="gift-1-1")


def test_a_bank_checkout_completes_then_settles_asynchronously(
    fake: FakeProvider, clock: FakeClock
) -> None:
    redirect = fake.create_checkout(page(customer_ref="cus_FAKE001"), idempotency_key="k")
    result = fake.complete_checkout(redirect.checkout_ref, method_kind=MethodKind.BANK)
    assert (result.customer_ref, result.method_kind) == ("cus_FAKE001", MethodKind.BANK)
    assert result.mandate_ref
    assert result.payment_ref
    assert fake.fetch_payment(result.payment_ref).status is PaymentStatus.PROCESSING
    later(clock, fake, timedelta(days=4))
    assert types(fake)[-2:] == [
        "payment_intent.succeeded",
        "checkout.session.async_payment_succeeded",
    ]


def test_a_bank_checkout_that_fails_later(fake: FakeProvider, clock: FakeClock) -> None:
    redirect = fake.create_checkout(page(), idempotency_key="k")
    script = ChargeScript(S.BANK_FAILS, failure_code=FailureCode.INSUFFICIENT_FUNDS)
    fake.complete_checkout(redirect.checkout_ref, method_kind=MethodKind.BANK, script=script)
    later(clock, fake, timedelta(days=4))
    assert types(fake)[-2:] == [
        "payment_intent.payment_failed",
        "checkout.session.async_payment_failed",
    ]


def test_a_declined_card_on_the_page_leaves_it_open_and_a_retry_reuses_the_payment(
    fake: FakeProvider,
) -> None:
    redirect = fake.create_checkout(page(), idempotency_key="k")
    fake.script_charges(ChargeScript(S.DECLINE, failure_code=FailureCode.INSUFFICIENT_FUNDS))
    first = fake.complete_checkout(redirect.checkout_ref, method_kind=MethodKind.CARD)
    assert first.status is CheckoutStatus.OPEN
    assert first.payment_ref is None
    second = fake.complete_checkout(redirect.checkout_ref, method_kind=MethodKind.CARD)
    assert second.status is CheckoutStatus.COMPLETE
    lookup = fake.find_payment_for_attempt("attempt-1", customer_ref=None, created_after=NOW)
    assert lookup.result is LookupResult.FOUND  # one payment, as Stripe keeps one PaymentIntent
    assert lookup.payment is not None
    assert lookup.payment.payment_ref == second.payment_ref


def test_paying_in_two_tabs_makes_a_second_payment_for_the_same_gift(fake: FakeProvider) -> None:
    redirect = fake.create_checkout(page(), idempotency_key="k")
    fake.complete_checkout(redirect.checkout_ref, method_kind=MethodKind.CARD, pay_twice=True)
    events = [fake.verify_webhook(e.body, e.headers) for e in fake.take_events()]
    sessions = [e.object_ref for e in events if e.type == "checkout.session.completed"]
    assert len(sessions) == 2
    results = [fake.fetch_checkout(ref) for ref in sessions]
    assert {r.reference for r in results} == {"gift-1"}
    assert results[0].payment_ref != results[1].payment_ref
    assert (
        fake.find_payment_for_attempt("attempt-1", customer_ref=None, created_after=NOW).result
        is LookupResult.CANNOT_TELL
    )


def test_a_set_up_checkout_saves_a_method_and_takes_no_money_or_script(fake: FakeProvider) -> None:
    fake.script_charges(ChargeScript(S.DECLINE, failure_code=FailureCode.GENERIC_DECLINE))
    redirect = fake.create_checkout(setup_page(), idempotency_key="schedule-1-setup")
    assert fake.fetch_checkout(redirect.checkout_ref).customer_ref  # made first
    result = fake.complete_checkout(redirect.checkout_ref, method_kind=MethodKind.BANK)
    assert result.mode is CheckoutMode.SETUP
    assert result.status is CheckoutStatus.COMPLETE
    assert result.payment_ref is None
    assert result.amount_cents is None
    assert result.payment_method_ref
    assert result.mandate_ref
    # The queued decline is still there for the next real charge.
    bank = SavedChargeRequest(
        customer_ref=result.customer_ref or "",
        payment_method_ref=result.payment_method_ref,
        method_kind=MethodKind.BANK,
        amount_cents=Cents(100),
        reference="g",
        attempt_reference="a",
        description="Gift g",
        mandate_ref=result.mandate_ref,
    )
    assert fake.charge_saved(bank, idempotency_key="g-1").status is ChargeStatus.FAILED


def test_a_set_up_checkout_cannot_be_paid_twice(fake: FakeProvider) -> None:
    redirect = fake.create_checkout(setup_page(), idempotency_key="k")
    with pytest.raises(InvalidInput):
        fake.complete_checkout(redirect.checkout_ref, method_kind=MethodKind.CARD, pay_twice=True)


@pytest.mark.parametrize(
    "scenario", [S.UNAVAILABLE, S.TIMEOUT_AFTER_CHARGE, S.TIMEOUT_NO_CHARGE, S.SLOW_ANSWER]
)
def test_call_failures_cannot_script_a_page(fake: FakeProvider, scenario: Scenario) -> None:
    redirect = fake.create_checkout(page(), idempotency_key="k")
    with pytest.raises(InvalidInput, match="call"):
        fake.complete_checkout(
            redirect.checkout_ref, method_kind=MethodKind.CARD, script=ChargeScript(scenario)
        )


def test_a_page_only_takes_what_it_offered(fake: FakeProvider) -> None:
    redirect = fake.create_checkout(
        page(method_kinds=(MethodKind.CARD,), covers_fee=True), idempotency_key="k"
    )
    with pytest.raises(InvalidInput, match="offer"):
        fake.complete_checkout(redirect.checkout_ref, method_kind=MethodKind.BANK)


def test_pages_expire_by_hand_or_with_time(fake: FakeProvider, clock: FakeClock) -> None:
    by_hand = fake.create_checkout(page(), idempotency_key="k1")
    fake.expire_checkout(by_hand.checkout_ref)
    fake.expire_checkout(by_hand.checkout_ref)  # again: nothing more
    assert fake.fetch_checkout(by_hand.checkout_ref).status is CheckoutStatus.EXPIRED
    with pytest.raises(Conflict):
        fake.complete_checkout(by_hand.checkout_ref, method_kind=MethodKind.CARD)
    timed = fake.create_checkout(page(expires_at=NOW + timedelta(hours=1)), idempotency_key="k2")
    clock.advance(timedelta(hours=1))
    with pytest.raises(Conflict):
        fake.complete_checkout(timed.checkout_ref, method_kind=MethodKind.CARD)
    ticking = fake.create_checkout(page(), idempotency_key="k3")
    later(clock, fake, timedelta(hours=24))
    assert fake.fetch_checkout(ticking.checkout_ref).status is CheckoutStatus.EXPIRED
    assert types(fake) == ["checkout.session.expired"] * 3


def test_a_completed_page_cannot_expire_and_unknown_pages_are_refused(fake: FakeProvider) -> None:
    redirect = fake.create_checkout(page(), idempotency_key="k")
    fake.complete_checkout(redirect.checkout_ref, method_kind=MethodKind.CARD)
    with pytest.raises(Conflict):
        fake.expire_checkout(redirect.checkout_ref)
    with pytest.raises(InvalidInput):
        fake.expire_checkout("cs_FAKEGONE")
    with pytest.raises(InvalidInput):
        fake.complete_checkout("cs_FAKEGONE", method_kind=MethodKind.CARD)
    with pytest.raises(ProviderError):
        fake.fetch_checkout("cs_FAKEGONE")


@pytest.mark.parametrize("expires", [timedelta(minutes=29), timedelta(hours=24, seconds=1)])
def test_a_page_lasts_from_half_an_hour_to_a_day(fake: FakeProvider, expires: timedelta) -> None:
    with pytest.raises(ProviderError):
        fake.create_checkout(page(expires_at=NOW + expires), idempotency_key="k")


# --- Fees and payouts --------------------------------------------------------------------------


def test_a_late_fee_arrives_with_charge_updated(fake: FakeProvider, clock: FakeClock) -> None:
    fake.script_charges(ChargeScript(fee_late=True, delay=timedelta(hours=1)))
    result = fake.charge_saved(charge(), idempotency_key="k1")
    assert result.payment_ref
    assert fake.fetch_payment(result.payment_ref).fee_cents is None
    with pytest.raises(Conflict):
        fake.add_payout()  # nothing in the balance until the fee is known
    later(clock, fake, timedelta(hours=1))
    assert fake.fetch_payment(result.payment_ref).fee_cents == 175
    events = [fake.verify_webhook(e.body, e.headers) for e in fake.take_events()]
    assert events[-1].type == "charge.updated"
    assert (events[-1].object_kind, events[-1].object_ref) == (
        ProviderObjectKind.PAYMENT,
        result.payment_ref,
    )


def test_fees_billed_separately_read_zero_and_are_flagged_never_free(fake: FakeProvider) -> None:
    fake.script_charges(
        ChargeScript(fee_billed_separately=True), ChargeScript(fee_billed_separately=True)
    )
    first = fake.charge_saved(charge(), idempotency_key="k1")
    fake.charge_saved(charge(attempt="a2", amount=1000), idempotency_key="k2")
    assert first.payment_ref
    state = fake.fetch_payment(first.payment_ref)
    assert (state.fee_cents, state.fee_billed_separately) == (0, True)
    lines = list(fake.list_payout_lines(fake.add_payout(fees_billed_separately=True)))
    charges = [ln for ln in lines if ln.category is PayoutLineCategory.CHARGE]
    assert all(ln.fee_cents == 0 and ln.fee_billed_separately for ln in charges)
    lump = [ln for ln in lines if ln.category is PayoutLineCategory.FEE]
    assert [(ln.gross_cents, ln.fee_billed_separately) for ln in lump] == [(-(175 + 59), True)]


def test_a_payout_holds_every_line_and_arrives_later(fake: FakeProvider, clock: FakeClock) -> None:
    fake.charge_saved(charge(), idempotency_key="k1")
    fake.charge_saved(charge(attempt="a2", amount=1000), idempotency_key="k2")
    fake.take_events()
    ref = fake.add_payout()
    payouts = list(fake.list_payouts(NOW.date()))
    assert [(p.payout_ref, p.status, p.amount_cents) for p in payouts] == [
        (ref, PayoutStatus.PENDING, (5000 - 175) + (1000 - 59))
    ]
    assert payouts[0].arrival_date == date(2026, 12, 3)
    lines = list(fake.list_payout_lines(ref))
    assert sum(ln.net_cents for ln in lines) == 0  # the payout line balances the rest
    assert all(ln.payout_ref == ref for ln in lines)
    assert list(fake.list_payouts(date(2026, 12, 4))) == []
    later(clock, fake, timedelta(days=2))
    assert next(iter(fake.list_payouts(NOW.date()))).status is PayoutStatus.PAID
    events = [fake.verify_webhook(e.body, e.headers) for e in fake.take_events()]
    assert [e.type for e in events] == ["payout.created", "payout.paid"]
    payout = fake.fetch_event_object(events[-1]).payout
    assert payout is not None
    assert payout.status is PayoutStatus.PAID
    with pytest.raises(Conflict):
        fake.add_payout()  # the balance went out with the first
    with pytest.raises(ProviderError):
        list(fake.list_payout_lines("po_FAKEGONE"))


def test_a_payout_with_no_separately_billed_fees_adds_no_lump(fake: FakeProvider) -> None:
    fake.charge_saved(charge(), idempotency_key="k1")
    lines = list(fake.list_payout_lines(fake.add_payout(fees_billed_separately=True)))
    assert [ln.category for ln in lines] == [PayoutLineCategory.CHARGE, PayoutLineCategory.PAYOUT]


def test_other_rates_can_be_set(clock: FakeClock) -> None:
    from giving.core.money import BasisPoints

    nonprofit = FakeProvider(
        clock, account_ref="a", webhook_secret=SECRET, card_rate=(BasisPoints(220), Cents(30), None)
    )
    result = nonprofit.charge_saved(charge(amount=1000), idempotency_key="k")
    assert result.payment_ref
    assert nonprofit.fetch_payment(result.payment_ref).fee_cents == 52


# --- Events ------------------------------------------------------------------------------------


def three_events(fake: FakeProvider) -> None:
    for n in range(3):
        fake.charge_saved(charge(attempt=f"a{n}"), idempotency_key=f"k{n}")


def test_events_are_signed_like_stripes_and_carry_no_state(fake: FakeProvider) -> None:
    fake.charge_saved(charge(), idempotency_key="k1")
    [delivery] = fake.take_events()
    body = json.loads(delivery.body)
    assert set(body) == {"id", "object", "type", "created", "livemode", "account", "data"}
    assert body["data"]["object"] == {
        "id": body["data"]["object"]["id"],
        "object": "payment_intent",
    }
    assert delivery.event_id == body["id"]
    assert delivery.headers["Stripe-Signature"].startswith("t=")
    assert fake.verify_webhook(delivery.body, delivery.headers).account_ref == "acct_FAKE001"


def test_taken_events_are_gone_but_stay_in_the_event_list(fake: FakeProvider) -> None:
    three_events(fake)
    taken = fake.take_events()
    assert fake.take_events() == []
    listed = list(fake.list_events_since(None))
    assert [e.event_id for e in listed] == [t.event_id for t in taken]
    assert [e.event_id for e in fake.list_events_since(listed[0].event_id)] == [
        t.event_id for t in taken[1:]
    ]
    assert list(fake.list_events_since(listed[-1].event_id)) == []
    with pytest.raises(ProviderError):
        fake.list_events_since("evt_FAKEGONE")


def test_events_can_be_delivered_out_of_order_or_twice(fake: FakeProvider) -> None:
    three_events(fake)
    ids = [e.event.event_id for e in fake._log]
    assert [e.event_id for e in fake.take_events(EventOrder.REVERSED)] == ids[::-1]
    three_events(fake)
    ids = [e.event.event_id for e in fake._log[3:]]
    assert [e.event_id for e in fake.take_events(EventOrder.EACH_TWICE)] == [
        i for i in ids for _ in (0, 1)
    ]


def test_a_shuffle_is_fixed_by_its_seed(clock: FakeClock) -> None:
    orders = []
    for _ in range(2):
        fake = FakeProvider(clock, account_ref="a", webhook_secret=SECRET)
        for n in range(8):
            fake.charge_saved(charge(attempt=f"a{n}"), idempotency_key=f"k{n}")
        positions = {e.event.event_id: i for i, e in enumerate(fake._log)}
        orders.append(
            [positions[e.event_id] for e in fake.take_events(EventOrder.SHUFFLED, seed=7)]
        )
    assert orders[0] == orders[1]
    assert sorted(orders[0]) == list(range(8))
    assert orders[0] != list(range(8))


def test_an_event_taken_then_held_too_long_is_stale(fake: FakeProvider, clock: FakeClock) -> None:
    fake.charge_saved(charge(), idempotency_key="k1")
    [delivery] = fake.take_events()
    clock.advance(timedelta(minutes=6))
    with pytest.raises(WebhookRejected):
        fake.verify_webhook(delivery.body, delivery.headers)


def test_an_event_signed_for_another_account_is_refused(
    fake: FakeProvider, clock: FakeClock
) -> None:
    other = FakeProvider(clock, account_ref="acct_FAKE002", webhook_secret="whsec_FAKE002")
    other.charge_saved(charge(), idempotency_key="k1")
    [delivery] = other.take_events()
    with pytest.raises(WebhookRejected):
        fake.verify_webhook(delivery.body, delivery.headers)


def test_an_account_without_a_secret_signs_nothing_verifiable(clock: FakeClock) -> None:
    fake = FakeProvider(clock, account_ref="a", webhook_secret=None)
    fake.charge_saved(charge(), idempotency_key="k1")
    [delivery] = fake.take_events()
    with pytest.raises(WebhookRejected):
        fake.verify_webhook(delivery.body, delivery.headers)


def test_unknown_objects_are_refused_and_other_events_fetch_nothing(fake: FakeProvider) -> None:
    for kind in [k for k in ProviderObjectKind if k is not ProviderObjectKind.OTHER]:
        with pytest.raises(ObjectGone):
            fake.fetch_event_object(ProviderEvent("evt_FAKE1", "x", kind, "x_FAKEGONE", False, NOW))
    other = fake.fetch_event_object(
        ProviderEvent("evt_FAKE1", "x", ProviderObjectKind.OTHER, "cus_FAKE1", False, NOW)
    )
    assert other.kind is ProviderObjectKind.OTHER


# --- Capabilities ------------------------------------------------------------------------------


def test_the_probe_reports_what_the_test_set(fake: FakeProvider) -> None:
    assert fake.probe_capabilities() == safe_capabilities()
    unsafe = safe_capabilities()
    unsafe = type(unsafe)(True, False, False, False, True, KeyKind.RESTRICTED, False)
    fake.set_capabilities(unsafe)
    assert fake.probe_capabilities() == unsafe
    assert fake.calls == ["probe_capabilities", "probe_capabilities"]
    assert "FAKE001" not in repr(fake).replace("acct_FAKE001", "")


def test_a_saved_method_is_read_on_its_own(fake: FakeProvider) -> None:
    """``PaymentProvider.fetch_payment_method`` (contract-gaps 12)."""
    redirect = fake.create_checkout(setup_page(), idempotency_key="schedule-2-setup")
    result = fake.complete_checkout(redirect.checkout_ref, method_kind=MethodKind.CARD)
    assert result.payment_method_ref is not None
    state = fake.fetch_payment_method(result.payment_method_ref)
    assert (state.payment_method_ref, state.kind) == (result.payment_method_ref, MethodKind.CARD)
    assert "fetch_payment_method" in fake.calls
