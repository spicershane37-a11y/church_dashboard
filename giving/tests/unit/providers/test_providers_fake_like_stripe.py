# SPDX-License-Identifier: AGPL-3.0-or-later
"""``FakeProvider`` does what Stripe does where the program could notice (review P04-7,
P04-15, contract-gaps 10 and 71): each clause of ``FAKE_BEHAVES_LIKE_STRIPE``, the scenarios
and faults added after the reviews, and the test controls for payouts and odd events."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from giving.contracts.fake_provider import FAKE_BEHAVES_LIKE_STRIPE, ChargeScript, Fault, Scenario
from giving.contracts.provider import (
    ChargeStatus,
    CheckoutMode,
    CheckoutRequest,
    CheckoutStatus,
    CursorExpired,
    DisputeStatus,
    FailureCode,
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
    SavedChargeRequest,
)
from giving.core.clock import FakeClock
from giving.core.errors import Conflict, InvalidInput
from giving.core.money import Cents
from giving.providers.fake import IDEMPOTENCY_KEPT, FakeProvider

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
S = Scenario


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(NOW)


@pytest.fixture
def fake(clock: FakeClock) -> FakeProvider:
    return FakeProvider(clock, account_ref="acct_FAKE001", webhook_secret="whsec_FAKE001")


def charge(kind: MethodKind = MethodKind.CARD, *, amount: int = 5000) -> SavedChargeRequest:
    bank = kind is MethodKind.BANK
    return SavedChargeRequest(
        customer_ref="cus_FAKE001",
        payment_method_ref="pm_FAKEBANK" if bank else "pm_FAKECARD",
        method_kind=kind,
        amount_cents=Cents(amount),
        reference="gift-1",
        attempt_reference="attempt-1",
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


def setup_page() -> CheckoutRequest:
    return page(
        mode=CheckoutMode.SETUP, amount_cents=None, attempt_reference=None, reference="schedule-1"
    )


def later(clock: FakeClock, fake: FakeProvider, delta: timedelta) -> None:
    clock.advance(delta)
    fake.advance()


def event_types(fake: FakeProvider) -> list[str]:
    return [fake.verify_webhook(e.body, e.headers).type for e in fake.take_events()]


# --- FAKE_BEHAVES_LIKE_STRIPE, clause by clause ------------------------------------------------

CLAUSES = [clause.strip() for clause in FAKE_BEHAVES_LIKE_STRIPE.split(";")]


def test_every_clause_of_the_promise_has_a_test_below() -> None:
    """A clause added to the contract without a test here fails this count."""
    assert len(CLAUSES) == 7


def test_clause_keys_are_kept_per_account_across_endpoints_for_a_day(
    fake: FakeProvider, clock: FakeClock
) -> None:
    assert "across every endpoint for 24 hours" in CLAUSES[0]
    redirect = fake.create_checkout(page(), idempotency_key="k1")
    clock.advance(IDEMPOTENCY_KEPT - timedelta(seconds=1))
    assert fake.create_checkout(page(), idempotency_key="k1") == redirect
    with pytest.raises(OutcomeUnknown):
        fake.charge_saved(charge(), idempotency_key="k1")
    clock.advance(timedelta(seconds=1))  # forgotten: the key is free again
    assert fake.charge_saved(charge(), idempotency_key="k1").status is ChargeStatus.SUCCEEDED


def test_clause_same_key_other_parameters_is_unknown_for_a_charge(fake: FakeProvider) -> None:
    assert "other parameters raises OutcomeUnknown for a charge" in CLAUSES[1]
    fake.charge_saved(charge(), idempotency_key="k1")
    with pytest.raises(OutcomeUnknown):
        fake.charge_saved(charge(amount=5001), idempotency_key="k1")
    fake.create_checkout(page(), idempotency_key="k2")
    with pytest.raises(ProviderError) as raised:  # a page: Stripe's 400, nothing new made
        fake.create_checkout(page(amount_cents=Cents(5001)), idempotency_key="k2")
    assert not isinstance(raised.value, OutcomeUnknown)


def test_clause_a_key_reused_on_another_endpoint_is_refused(fake: FakeProvider) -> None:
    assert "reused on another endpoint is refused" in CLAUSES[2]
    fake.charge_saved(charge(), idempotency_key="k1")
    with pytest.raises(ProviderError, match="another request"):
        fake.create_checkout(page(), idempotency_key="k1")
    fake.create_checkout(page(), idempotency_key="k2")
    with pytest.raises(OutcomeUnknown, match="another request"):
        fake.charge_saved(charge(), idempotency_key="k2")


def test_clause_a_stored_server_error_is_replayed(fake: FakeProvider, clock: FakeClock) -> None:
    assert "stored 5xx is replayed" in CLAUSES[3]
    fake.script_charges(ChargeScript(S.SERVER_ERROR))
    with pytest.raises(OutcomeUnknown, match="server error"):
        fake.charge_saved(charge(), idempotency_key="k1")
    clock.advance(timedelta(hours=20))
    with pytest.raises(OutcomeUnknown, match="server error"):  # the replay gets the same 5xx
        fake.charge_saved(charge(), idempotency_key="k1")
    lookup = fake.find_payment_for_attempt("attempt-1", customer_ref=None, created_after=NOW)
    assert lookup.result is LookupResult.NOT_FOUND  # nothing was charged
    clock.advance(IDEMPOTENCY_KEPT)
    assert fake.charge_saved(charge(), idempotency_key="k1").status is ChargeStatus.SUCCEEDED


def test_server_error_is_about_a_call_not_a_page(fake: FakeProvider) -> None:
    redirect = fake.create_checkout(page(), idempotency_key="k1")
    with pytest.raises(InvalidInput):
        fake.complete_checkout(
            redirect.checkout_ref,
            method_kind=MethodKind.CARD,
            script=ChargeScript(S.SERVER_ERROR),
        )


def test_clause_detaching_an_unknown_method_is_an_error(fake: FakeProvider) -> None:
    assert "detaching an unknown method raises ProviderError" in CLAUSES[4]
    with pytest.raises(ProviderError):
        fake.detach_payment_method("pm_FAKEGONE")


def test_clause_a_bank_refund_is_pending_before_it_succeeds(
    fake: FakeProvider, clock: FakeClock
) -> None:
    assert "bank refund is pending before it succeeds" in CLAUSES[5]
    fake.script_charges(ChargeScript(S.SUCCEEDS_THEN_REFUNDED, settle_after=timedelta(days=4)))
    fake.charge_saved(charge(MethodKind.BANK), idempotency_key="k1")
    later(clock, fake, timedelta(days=4))  # settles
    later(clock, fake, timedelta(days=1))  # refunded
    events = [fake.verify_webhook(e.body, e.headers) for e in fake.take_events()]
    created = next(e for e in events if e.type == "refund.created")
    refund = fake.fetch_event_object(created).refund
    assert refund is not None
    assert refund.status is RefundStatus.PENDING
    later(clock, fake, timedelta(days=1))
    updated = [fake.verify_webhook(e.body, e.headers) for e in fake.take_events()]
    assert [e.type for e in updated] == ["refund.updated"]
    settled = fake.fetch_event_object(updated[0]).refund
    assert settled is not None
    assert settled.status is RefundStatus.SUCCEEDED


def test_a_card_refund_succeeds_at_once(fake: FakeProvider, clock: FakeClock) -> None:
    fake.script_charges(ChargeScript(S.SUCCEEDS_THEN_REFUNDED))
    fake.charge_saved(charge(), idempotency_key="k1")
    later(clock, fake, timedelta(days=1))
    events = [fake.verify_webhook(e.body, e.headers) for e in fake.take_events()]
    refund = fake.fetch_event_object(events[-1]).refund
    assert refund is not None
    assert refund.status is RefundStatus.SUCCEEDED


def test_a_bank_refund_that_fails_goes_from_pending_to_failed(
    fake: FakeProvider, clock: FakeClock
) -> None:
    fake.script_charges(ChargeScript(S.SUCCEEDS_THEN_REFUND_FAILS, settle_after=timedelta(0)))
    fake.charge_saved(charge(MethodKind.BANK), idempotency_key="k1")
    fake.advance()
    later(clock, fake, timedelta(days=1))
    later(clock, fake, timedelta(days=1))
    events = [fake.verify_webhook(e.body, e.headers) for e in fake.take_events()]
    assert "refund.updated" not in [e.type for e in events]
    refund = fake.fetch_event_object(events[-1]).refund
    assert refund is not None
    assert refund.status is RefundStatus.FAILED


def test_clause_a_saved_bank_method_carries_no_mandate(fake: FakeProvider) -> None:
    assert "saved bank method's state carries no mandate" in CLAUSES[6]
    redirect = fake.create_checkout(setup_page(), idempotency_key="schedule-1-setup")
    result = fake.complete_checkout(redirect.checkout_ref, method_kind=MethodKind.BANK)
    assert result.mandate_ref is not None  # the checkout result has it
    assert result.payment_method_ref is not None
    state = fake.fetch_payment_method(result.payment_method_ref)
    assert state.mandate_ref is None  # Stripe's PaymentMethod has none (contract-gaps 10)
    assert state.verified
    # ... yet the mandate still has to match when the method is charged
    saved = SavedChargeRequest(
        customer_ref=result.customer_ref or "",
        payment_method_ref=result.payment_method_ref,
        method_kind=MethodKind.BANK,
        amount_cents=Cents(5000),
        reference="gift-2",
        attempt_reference="attempt-2",
        description="Gift gift-2",
        mandate_ref="mandate_FAKEOTHER",
    )
    with pytest.raises(ProviderError, match="mandate"):
        fake.charge_saved(saved, idempotency_key="k9")


# --- Scenarios added after the reviews --------------------------------------------------------


def test_a_bank_debit_that_fails_before_success_reads_failed_not_returned(
    fake: FakeProvider, clock: FakeClock
) -> None:
    """Review P04-1: the credit and its reversal are booked, but the payment is failed with
    its code, never succeeded and returned."""
    fake.script_charges(
        ChargeScript(S.BANK_FAILS_BEFORE_SUCCESS, failure_code=FailureCode.INSUFFICIENT_FUNDS)
    )
    result = fake.charge_saved(charge(MethodKind.BANK), idempotency_key="k1")
    assert result.status is ChargeStatus.PROCESSING
    assert result.payment_ref is not None
    later(clock, fake, timedelta(days=4))
    state = fake.fetch_payment(result.payment_ref)
    assert state.status is PaymentStatus.FAILED
    assert (state.failure_code, state.processor_code) == (FailureCode.INSUFFICIENT_FUNDS, "R01")
    assert not state.returned_after_success
    assert state.succeeded_at is None
    assert event_types(fake) == [
        "payment_intent.processing",
        "payment_intent.payment_failed",
        "charge.failed",
    ]
    lines = list(fake.list_payout_lines(fake.add_payout()))
    assert [(ln.category, ln.gross_cents, ln.payment_ref) for ln in lines[:2]] == [
        (PayoutLineCategory.CHARGE, 5000, result.payment_ref),
        (PayoutLineCategory.RETURN, -5000, result.payment_ref),
    ]
    assert sum(ln.net_cents for ln in lines[:2]) == 0


def test_bank_fails_before_success_needs_a_bank_and_a_code() -> None:
    with pytest.raises(InvalidInput):
        ChargeScript(S.BANK_FAILS_BEFORE_SUCCESS)


def test_bank_fails_before_success_is_for_a_bank(fake: FakeProvider) -> None:
    fake.script_charges(
        ChargeScript(S.BANK_FAILS_BEFORE_SUCCESS, failure_code=FailureCode.INSUFFICIENT_FUNDS)
    )
    with pytest.raises(InvalidInput, match="bank"):
        fake.charge_saved(charge(), idempotency_key="k1")


def test_an_inquiry_takes_no_money_and_closes(fake: FakeProvider, clock: FakeClock) -> None:
    fake.script_charges(ChargeScript(S.SUCCEEDS_THEN_INQUIRY))
    result = fake.charge_saved(charge(), idempotency_key="k1")
    later(clock, fake, timedelta(days=1))
    events = [fake.verify_webhook(e.body, e.headers) for e in fake.take_events()]
    assert [e.type for e in events] == ["payment_intent.succeeded", "charge.dispute.created"]
    dispute = fake.fetch_event_object(events[-1]).dispute
    assert dispute is not None
    assert (dispute.status, dispute.funds_withdrawn, dispute.payment_ref) == (
        DisputeStatus.INQUIRY,
        False,
        result.payment_ref,
    )
    later(clock, fake, timedelta(days=1))
    [closed_event] = [fake.verify_webhook(e.body, e.headers) for e in fake.take_events()]
    assert closed_event.type == "charge.dispute.closed"
    closed = fake.fetch_event_object(closed_event).dispute
    assert closed is not None
    assert (closed.status, closed.funds_withdrawn) == (DisputeStatus.WON, False)
    lines = list(fake.list_payout_lines(fake.add_payout()))
    assert {ln.category for ln in lines} == {PayoutLineCategory.CHARGE, PayoutLineCategory.PAYOUT}


def test_an_inquiry_is_for_a_card(fake: FakeProvider) -> None:
    fake.script_charges(ChargeScript(S.SUCCEEDS_THEN_INQUIRY))
    with pytest.raises(InvalidInput, match="card"):
        fake.charge_saved(charge(MethodKind.BANK), idempotency_key="k1")


def test_a_chargeback_withdraws_funds(fake: FakeProvider, clock: FakeClock) -> None:
    fake.script_charges(ChargeScript(S.SUCCEEDS_THEN_DISPUTE_LOST))
    fake.charge_saved(charge(), idempotency_key="k1")
    later(clock, fake, timedelta(days=1))
    events = [fake.verify_webhook(e.body, e.headers) for e in fake.take_events()]
    dispute = fake.fetch_event_object(events[-1]).dispute
    assert dispute is not None
    assert (dispute.status, dispute.funds_withdrawn) == (DisputeStatus.OPEN, True)


def test_the_time_the_money_was_taken_is_reported(fake: FakeProvider, clock: FakeClock) -> None:
    """Decision 1: ``succeeded_at`` exactly when succeeded, by the processor's clock."""
    card = fake.charge_saved(charge(), idempotency_key="k1")
    assert card.payment_ref is not None
    assert fake.fetch_payment(card.payment_ref).succeeded_at == NOW
    fake.script_charges(ChargeScript(S.BANK_SETTLES, settle_after=timedelta(days=3)))
    bank = fake.charge_saved(charge(MethodKind.BANK, amount=700), idempotency_key="k2")
    assert bank.payment_ref is not None
    assert fake.fetch_payment(bank.payment_ref).succeeded_at is None
    later(clock, fake, timedelta(days=3))
    assert fake.fetch_payment(bank.payment_ref).succeeded_at == NOW + timedelta(days=3)


def test_a_retry_on_the_page_forgets_the_earlier_success_time(fake: FakeProvider) -> None:
    redirect = fake.create_checkout(page(), idempotency_key="k1")
    declined = ChargeScript(S.DECLINE, failure_code=FailureCode.GENERIC_DECLINE)
    first = fake.complete_checkout(
        redirect.checkout_ref, method_kind=MethodKind.CARD, script=declined
    )
    assert first.status is CheckoutStatus.OPEN
    assert not first.method_ready
    done = fake.complete_checkout(redirect.checkout_ref, method_kind=MethodKind.CARD)
    assert done.method_ready
    assert done.payment_ref is not None
    assert fake.fetch_payment(done.payment_ref).succeeded_at == NOW


def test_lookup_honours_created_after(fake: FakeProvider) -> None:
    fake.charge_saved(charge(), idempotency_key="k1")
    found = fake.find_payment_for_attempt("attempt-1", customer_ref=None, created_after=NOW)
    assert found.result is LookupResult.FOUND
    later_bound = NOW + timedelta(seconds=1)
    missed = fake.find_payment_for_attempt(
        "attempt-1", customer_ref=None, created_after=later_bound
    )
    assert missed.result is LookupResult.NOT_FOUND


# --- Faults (contract-gaps 71) -----------------------------------------------------------------


@pytest.mark.parametrize("times", [0, -1, True])
def test_a_fault_applies_to_at_least_one_call(fake: FakeProvider, times: Any) -> None:
    with pytest.raises(InvalidInput):
        fake.inject(Fault.FETCH_FAILS, times=times)


@pytest.mark.parametrize(
    ("fault", "raised"),
    [
        (Fault.CHECKOUT_CREATE_FAILS, ProviderError),
        (Fault.CHECKOUT_CREATE_UNAVAILABLE, ProviderUnavailable),
    ],
)
def test_a_failing_checkout_creation_keeps_nothing(
    fake: FakeProvider, fault: Fault, raised: type[Exception]
) -> None:
    fake.inject(fault)
    with pytest.raises(raised):
        fake.create_checkout(page(), idempotency_key="k1")
    redirect = fake.create_checkout(page(), idempotency_key="k1")  # only the next call
    assert fake.fetch_checkout(redirect.checkout_ref).status is CheckoutStatus.OPEN


def test_a_failing_checkout_is_a_plain_error_not_unavailable(fake: FakeProvider) -> None:
    fake.inject(Fault.CHECKOUT_CREATE_FAILS)
    with pytest.raises(ProviderError) as raised:
        fake.create_checkout(page(), idempotency_key="k1")
    assert not isinstance(raised.value, ProviderUnavailable)


def test_a_lookup_that_cannot_tell(fake: FakeProvider) -> None:
    fake.charge_saved(charge(), idempotency_key="k1")
    fake.inject(Fault.LOOKUP_CANNOT_TELL, times=2)
    for _ in range(2):
        lookup = fake.find_payment_for_attempt("attempt-1", customer_ref=None, created_after=NOW)
        assert lookup.result is LookupResult.CANNOT_TELL
    lookup = fake.find_payment_for_attempt("attempt-1", customer_ref=None, created_after=NOW)
    assert lookup.result is LookupResult.FOUND


def fetchers(fake: FakeProvider, payment_ref: str, method_ref: str, checkout_ref: str) -> list[Any]:
    event = ProviderEvent("evt_FAKE1", "x", ProviderObjectKind.PAYMENT, payment_ref, False, NOW)
    return [
        lambda: fake.fetch_payment(payment_ref),
        lambda: fake.fetch_payment_method(method_ref),
        lambda: fake.fetch_checkout(checkout_ref),
        lambda: fake.fetch_event_object(event),
    ]


@pytest.mark.parametrize(
    ("fault", "raised"), [(Fault.FETCH_FAILS, ProviderError), (Fault.FETCH_GONE, ObjectGone)]
)
def test_reads_fail_or_find_nothing_when_told(
    fake: FakeProvider, fault: Fault, raised: type[Exception]
) -> None:
    redirect = fake.create_checkout(page(), idempotency_key="k1")
    result = fake.complete_checkout(redirect.checkout_ref, method_kind=MethodKind.CARD)
    assert result.payment_ref is not None
    assert result.payment_method_ref is not None
    reads = fetchers(fake, result.payment_ref, result.payment_method_ref, redirect.checkout_ref)
    fake.inject(fault, times=len(reads))
    for read in reads:
        with pytest.raises(raised) as error:
            read()
        assert isinstance(error.value, ObjectGone) is (fault is Fault.FETCH_GONE)
    for read in reads:
        read()  # used up


def test_an_object_it_does_not_have_is_gone(fake: FakeProvider) -> None:
    with pytest.raises(ObjectGone):
        fake.fetch_payment_method("pm_FAKEGONE")
    with pytest.raises(ObjectGone):
        fake.fetch_payment("pi_FAKEGONE")


def test_a_revoked_key_refuses_every_call_but_a_signature_check(fake: FakeProvider) -> None:
    fake.charge_saved(charge(), idempotency_key="k0")
    [delivery] = fake.take_events()
    calls = [
        fake.probe_capabilities,
        lambda: fake.create_checkout(page(), idempotency_key="k1"),
        lambda: fake.charge_saved(charge(), idempotency_key="k2"),
        lambda: fake.find_payment_for_attempt("a", customer_ref=None, created_after=NOW),
        lambda: fake.list_events_since(None),
        lambda: fake.list_payouts(NOW.date()),
        lambda: fake.fetch_payment("pi_FAKEGONE"),
        lambda: fake.detach_payment_method("pm_FAKEGONE"),
    ]
    fake.inject(Fault.KEY_REVOKED, times=len(calls))
    assert fake.verify_webhook(delivery.body, delivery.headers).type == "payment_intent.succeeded"
    for call in calls:
        with pytest.raises(ProviderError, match="revoked"):
            call()
    assert fake.probe_capabilities().is_usable()  # used up
    lookup = fake.find_payment_for_attempt("attempt-1", customer_ref=None, created_after=NOW)
    assert lookup.result is LookupResult.FOUND  # the refused charge k2 made nothing


def test_a_revoked_key_is_a_known_failure_for_a_charge(fake: FakeProvider) -> None:
    fake.inject(Fault.KEY_REVOKED)
    with pytest.raises(ProviderError) as raised:
        fake.charge_saved(charge(), idempotency_key="k1")
    assert not isinstance(raised.value, OutcomeUnknown)  # Stripe's 401: nothing happened


def test_an_expired_cursor(fake: FakeProvider) -> None:
    fake.charge_saved(charge(), idempotency_key="k1")
    [first] = list(fake.list_events_since(None))
    fake.inject(Fault.LIST_EVENTS_CURSOR_EXPIRED)
    assert list(fake.list_events_since(None)) == [first]  # no cursor: not used up
    with pytest.raises(CursorExpired):
        fake.list_events_since(first.event_id)
    assert list(fake.list_events_since(first.event_id)) == []
    with pytest.raises(CursorExpired):  # a cursor it never had is expired too
        fake.list_events_since("evt_FAKEGONE")


def test_an_unverified_bank_on_a_set_up_page_is_not_ready(fake: FakeProvider) -> None:
    fake.inject(Fault.BANK_UNVERIFIED)
    redirect = fake.create_checkout(setup_page(), idempotency_key="s1")
    result = fake.complete_checkout(redirect.checkout_ref, method_kind=MethodKind.BANK)
    assert result.status is CheckoutStatus.COMPLETE
    assert not result.method_ready
    assert result.payment_method_ref is not None
    assert not fake.fetch_payment_method(result.payment_method_ref).verified
    again = fake.create_checkout(setup_page(), idempotency_key="s2")  # used up
    ready = fake.complete_checkout(again.checkout_ref, method_kind=MethodKind.BANK)
    assert ready.method_ready


def test_an_unverified_bank_on_a_payment_page_takes_no_money(
    fake: FakeProvider, clock: FakeClock
) -> None:
    fake.inject(Fault.BANK_UNVERIFIED)
    redirect = fake.create_checkout(page(), idempotency_key="k1")
    card = fake.create_checkout(
        page(reference="gift-2", attempt_reference="a2"), idempotency_key="k2"
    )
    paid = fake.complete_checkout(card.checkout_ref, method_kind=MethodKind.CARD)
    assert paid.method_ready  # a card does not use the fault up
    result = fake.complete_checkout(redirect.checkout_ref, method_kind=MethodKind.BANK)
    assert result.status is CheckoutStatus.COMPLETE
    assert not result.method_ready
    assert result.payment_ref is not None
    later(clock, fake, timedelta(days=10))
    state = fake.fetch_payment(result.payment_ref)
    assert state.status is PaymentStatus.REQUIRES_ACTION  # awaiting micro-deposits
    assert state.succeeded_at is None
    lines = list(fake.list_payout_lines(fake.add_payout()))
    assert result.payment_ref not in {ln.payment_ref for ln in lines}


def test_an_open_or_expired_page_is_not_ready(fake: FakeProvider) -> None:
    redirect = fake.create_checkout(page(), idempotency_key="k1")
    assert not fake.fetch_checkout(redirect.checkout_ref).method_ready
    fake.expire_checkout(redirect.checkout_ref)
    assert not fake.fetch_checkout(redirect.checkout_ref).method_ready


# --- Controls for payouts and odd events (decision 8, 31) --------------------------------------


def test_an_event_about_an_object_with_no_id(fake: FakeProvider) -> None:
    event_id = fake.emit_objectless_event()
    [delivery] = fake.take_events()
    event = fake.verify_webhook(delivery.body, delivery.headers)
    assert (event.event_id, event.type) == (event_id, "balance.available")
    assert (event.object_kind, event.object_ref) == (ProviderObjectKind.OTHER, event_id)
    assert b'"id"' not in delivery.body.split(b'"object":{')[1].split(b"}")[0]
    assert [e.event_id for e in fake.list_events_since(None)] == [event_id]
    assert fake.fetch_event_object(event).kind is ProviderObjectKind.OTHER
    other = fake.emit_objectless_event("tax.settings.updated")
    assert [e.type for e in fake.list_events_since(event_id)] == ["tax.settings.updated"]
    assert other != event_id


@pytest.mark.parametrize("event_type", ["", " balance.available"])
def test_an_odd_event_still_has_a_type(fake: FakeProvider, event_type: str) -> None:
    with pytest.raises(InvalidInput):
        fake.emit_objectless_event(event_type)


def test_a_failed_payout_comes_back_in_the_next_one(fake: FakeProvider, clock: FakeClock) -> None:
    fake.charge_saved(charge(), idempotency_key="k1")
    first = fake.add_payout()
    later(clock, fake, timedelta(days=3))
    [summary] = list(fake.list_payouts(NOW.date()))
    assert summary.status is PayoutStatus.PAID
    fake.take_events()
    fake.fail_payout(first)
    assert event_types(fake) == ["payout.failed"]
    [failed] = list(fake.list_payouts(NOW.date()))
    assert failed.status is PayoutStatus.FAILED
    second = fake.add_payout()
    lines = list(fake.list_payout_lines(second))
    reversal = lines[0]
    assert (reversal.category, reversal.gross_cents, reversal.source_ref) == (
        PayoutLineCategory.PAYOUT_REVERSAL,
        summary.amount_cents,
        first,
    )
    [again] = [p for p in fake.list_payouts(NOW.date()) if p.payout_ref == second]
    assert again.amount_cents == summary.amount_cents
    with pytest.raises(Conflict):
        fake.fail_payout(first)
    with pytest.raises(InvalidInput):
        fake.fail_payout("po_FAKEGONE")


def test_a_reserve_is_held_and_released(fake: FakeProvider) -> None:
    fake.charge_saved(charge(), idempotency_key="k1")
    fake.add_reserve(-1000)
    fake.add_reserve(400)
    lines = list(fake.list_payout_lines(payout := fake.add_payout()))
    reserves = [ln for ln in lines if ln.category is PayoutLineCategory.RESERVE]
    assert [(ln.gross_cents, ln.payment_ref, ln.source_ref) for ln in reserves] == [
        (-1000, None, None),
        (400, None, None),
    ]
    [summary] = [p for p in fake.list_payouts(NOW.date()) if p.payout_ref == payout]
    assert summary.amount_cents == 5000 - 175 - 600


@pytest.mark.parametrize("amount", [0, True, 1.5])
def test_a_reserve_is_a_whole_number_of_cents(fake: FakeProvider, amount: Any) -> None:
    with pytest.raises(InvalidInput):
        fake.add_reserve(amount)


def test_a_bank_page_whose_debit_fails_later_is_no_longer_ready(
    fake: FakeProvider, clock: FakeClock
) -> None:
    """As Stripe's: the session stays complete, but its PaymentIntent is no longer
    succeeded or processing."""
    redirect = fake.create_checkout(page(), idempotency_key="k1")
    script = ChargeScript(S.BANK_FAILS, failure_code=FailureCode.ACCOUNT_CLOSED)
    first = fake.complete_checkout(
        redirect.checkout_ref, method_kind=MethodKind.BANK, script=script
    )
    assert first.method_ready  # processing
    later(clock, fake, timedelta(days=4))
    after = fake.fetch_checkout(redirect.checkout_ref)
    assert after.status is CheckoutStatus.COMPLETE
    assert not after.method_ready


def test_a_givers_customer_is_made_once_per_key_like_stripe(fake: FakeProvider) -> None:
    """Decision 5: the same key and reference give the same customer; the key reused for
    another reference is refused, as Stripe's idempotency_error is."""
    first = fake.create_customer(reference="giver-1", idempotency_key="giver-1-customer")
    again = fake.create_customer(reference="giver-1", idempotency_key="giver-1-customer")
    other = fake.create_customer(reference="giver-2", idempotency_key="giver-2-customer")
    assert first == again != other
    assert first.startswith("cus_")
    with pytest.raises(ProviderError):
        fake.create_customer(reference="giver-3", idempotency_key="giver-1-customer")


# --- A failed payment is not final until it is canceled (lead decision after I1-ops) ---------


def test_a_failed_or_waiting_payment_can_still_succeed_until_it_is_canceled(
    fake: FakeProvider,
) -> None:
    """As at Stripe: a declined or authentication-needing PaymentIntent goes back to waiting
    and can be confirmed later; only ``canceled`` (and ``succeeded``) is final."""
    fake.script_charges(ChargeScript(S.DECLINE, failure_code=FailureCode.GENERIC_DECLINE))
    failed = fake.charge_saved(charge(), idempotency_key="k1")
    assert failed.status is ChargeStatus.FAILED
    assert failed.payment_ref is not None
    late = fake.confirm_later(failed.payment_ref)
    assert late.status is PaymentStatus.SUCCEEDED
    assert late.failure_code is None
    assert "payment_intent.succeeded" in event_types(fake)
    with pytest.raises(Conflict, match="succeeded"):
        fake.confirm_later(failed.payment_ref)
    assert fake.cancel_payment(failed.payment_ref).status is PaymentStatus.SUCCEEDED


def test_a_canceled_payment_never_succeeds_and_canceling_again_is_harmless(
    fake: FakeProvider,
) -> None:
    fake.script_charges(ChargeScript(S.REQUIRES_ACTION))
    waiting = fake.charge_saved(charge(), idempotency_key="k1")
    ref = waiting.payment_ref
    assert ref is not None
    assert fake.cancel_payment(ref).status is PaymentStatus.CANCELED
    assert "payment_intent.canceled" in event_types(fake)
    assert fake.cancel_payment(ref).status is PaymentStatus.CANCELED
    assert event_types(fake) == []  # nothing new the second time
    with pytest.raises(Conflict, match="canceled"):
        fake.confirm_later(ref)
    assert fake.calls.count("cancel_payment") == 2


def test_a_payment_taking_money_is_not_canceled(fake: FakeProvider) -> None:
    fake.script_charges(ChargeScript(S.BANK_SETTLES))
    processing = fake.charge_saved(charge(MethodKind.BANK), idempotency_key="k1")
    assert processing.payment_ref is not None
    assert fake.cancel_payment(processing.payment_ref).status is PaymentStatus.PROCESSING
    with pytest.raises(Conflict):
        fake.confirm_later(processing.payment_ref)


def test_a_cancel_the_processor_does_not_answer_cancels_nothing(fake: FakeProvider) -> None:
    fake.script_charges(ChargeScript(S.DECLINE, failure_code=FailureCode.GENERIC_DECLINE))
    ref = fake.charge_saved(charge(), idempotency_key="k1").payment_ref
    assert ref is not None
    fake.inject(Fault.CANCEL_FAILS)
    with pytest.raises(ProviderError):
        fake.cancel_payment(ref)
    assert fake.fetch_payment(ref).status is PaymentStatus.FAILED
    with pytest.raises(ObjectGone):
        fake.cancel_payment("pi_FAKE_none")


def test_readiness_is_the_payments_or_the_set_ups_own_status_as_stripe_maps_it(
    fake: FakeProvider,
) -> None:
    """Fix-round-2 C7 (follow-ups shared problem 3): the Fake's ``method_ready`` follows the
    same rule as ``stripe_shapes.checkout_result``: a payment page by its payment (succeeded
    or processing), a set-up page by its set-up's status, never by the method's own flag."""
    redirect = fake.create_checkout(setup_page(), idempotency_key="r1")
    done = fake.complete_checkout(redirect.checkout_ref, method_kind=MethodKind.BANK)
    assert done.method_ready
    session = fake._checkouts[redirect.checkout_ref]
    assert session.method is not None
    session.method.verified = False  # the method's flag alone changes nothing
    assert fake.fetch_checkout(redirect.checkout_ref).method_ready
    session.setup_succeeded = False  # the set-up's own status does
    assert not fake.fetch_checkout(redirect.checkout_ref).method_ready
