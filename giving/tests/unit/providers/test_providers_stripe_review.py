# SPDX-License-Identifier: AGPL-3.0-or-later
"""``StripeProvider`` after the Phase 1 review (reviews/providers.md P04-1 to P04-20, decisions
29 to 33, contract-gaps 10 to 15 and 33): each fix against hand-written Stripe shapes, through
the real stripe library with its HTTP layer stubbed."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import stripe as stripe_library

from giving.contracts.provider import (
    ChargeStatus,
    CheckoutMode,
    CheckoutRequest,
    CursorExpired,
    DisputeStatus,
    FailureCode,
    LookupResult,
    MethodKind,
    ObjectGone,
    OutcomeUnknown,
    PaymentStatus,
    PayoutLineCategory,
    ProviderError,
    ProviderEvent,
    ProviderObjectKind,
    SavedChargeRequest,
)
from giving.core.clock import FakeClock
from giving.core.errors import ConfigError
from giving.core.money import Cents
from giving.providers import stripe_api
from giving.providers.stripe_provider import StripeProvider
from tests.unit.providers import stripe_fixtures as fx
from tests.unit.providers.stub_http import Disconnect, StubHttp, error, make_provider

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
PI = "post /v1/payment_intents"
BANK_PI = "get /v1/payment_intents/pi_FAKE002"


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(NOW)


@pytest.fixture
def stripe(clock: FakeClock) -> tuple[StripeProvider, StubHttp]:
    return make_provider(clock)


def saved(**changes: Any) -> SavedChargeRequest:
    values: dict[str, Any] = {
        "customer_ref": "cus_FAKE001",
        "payment_method_ref": "pm_FAKE001",
        "method_kind": MethodKind.CARD,
        "amount_cents": Cents(5000),
        "reference": "gift-1",
        "attempt_reference": "attempt-1",
        "description": "Gift gift-1",
    }
    values.update(changes)
    return SavedChargeRequest(**values)


def checkout_request(**changes: Any) -> CheckoutRequest:
    values: dict[str, Any] = {
        "mode": CheckoutMode.PAYMENT,
        "amount_cents": Cents(5000),
        "method_kinds": (MethodKind.CARD,),
        "reference": "gift-1",
        "attempt_reference": "attempt-1",
        "customer_ref": "cus_FAKE001",
        "success_url": "https://church.example.test/thanks?session_id={CHECKOUT_SESSION_ID}",
        "cancel_url": "https://church.example.test/give",
        "description": "Gift to General Fund",
        "save_method": False,
    }
    values.update(changes)
    return CheckoutRequest(**values)


def event_about(kind: ProviderObjectKind, ref: str) -> ProviderEvent:
    return ProviderEvent("evt_FAKE001", "x", kind, ref, False, NOW)


# --- P04-1, P04-9: a bank debit that fails before it succeeded ---------------------------------


def failed_bank_intent(**charge: Any) -> dict[str, Any]:
    return fx.bank_payment_intent(
        status="requires_payment_method",
        last_payment_error={"code": "payment_intent_payment_attempt_failed"},
        latest_charge=fx.bank_charge(
            status="failed",
            paid=False,
            failure_code="R01",
            failure_balance_transaction="txn_FAKE9",
            **charge,
        ),
    )


def test_a_debit_failing_before_success_with_a_reversal_is_failed_not_returned(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    """Review P04-1 (E3): the failure balance transaction alone does not mean returned."""
    provider, http = stripe
    http.on(BANK_PI, failed_bank_intent())
    state = provider.fetch_payment("pi_FAKE002")
    assert state.status is PaymentStatus.FAILED
    assert not state.returned_after_success
    # Review P04-9: the charge's code, not the PaymentIntent's generic one.
    assert (state.failure_code, state.processor_code) == (FailureCode.INSUFFICIENT_FUNDS, "R01")
    assert state.succeeded_at is None


def test_a_debit_with_no_charge_code_falls_back_to_the_intents_error(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider, http = stripe
    intent = fx.bank_payment_intent(
        status="requires_payment_method",
        last_payment_error={"code": "account_closed"},
        latest_charge=fx.bank_charge(status="failed", paid=False, failure_code=None),
    )
    http.on(BANK_PI, intent)
    assert provider.fetch_payment("pi_FAKE002").failure_code is FailureCode.ACCOUNT_CLOSED


def test_a_card_prefers_the_decline_code_on_the_intent(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider, http = stripe
    intent = fx.payment_intent(
        status="requires_payment_method",
        last_payment_error={"code": "card_declined", "decline_code": "expired_card"},
        latest_charge=fx.card_charge(status="failed", paid=False, failure_code="card_declined"),
    )
    http.on("get /v1/payment_intents/pi_FAKE001", intent)
    assert provider.fetch_payment("pi_FAKE001").failure_code is FailureCode.EXPIRED_CARD


@pytest.mark.parametrize(
    "intent",
    [
        # R12: a card charge is never "returned after success", whatever it carries.
        fx.payment_intent(
            status="requires_payment_method",
            latest_charge=fx.card_charge(
                status="failed", failure_code="card_declined", failure_balance_transaction="t"
            ),
        ),
        # A bank charge that is not failed is not returned.
        fx.bank_payment_intent(
            status="processing",
            latest_charge=fx.bank_charge(status="pending", failure_balance_transaction="t"),
        ),
        # A bank charge without the reversal is not returned.
        fx.bank_payment_intent(
            status="requires_payment_method",
            latest_charge=fx.bank_charge(status="failed", failure_code="R01"),
        ),
    ],
)
def test_only_a_paid_failed_bank_charge_with_its_reversal_is_returned(
    stripe: tuple[StripeProvider, StubHttp], intent: dict[str, Any]
) -> None:
    provider, http = stripe
    http.on(f"get /v1/payment_intents/{intent['id']}", intent)
    state = provider.fetch_payment(intent["id"])
    assert not state.returned_after_success
    assert state.status is not PaymentStatus.SUCCEEDED


def test_a_returned_debit_keeps_the_time_it_succeeded(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider, http = stripe
    charge = fx.bank_charge(
        status="failed", failure_code="R01", failure_balance_transaction="txn_FAKE9"
    )
    http.on(BANK_PI, fx.bank_payment_intent(status="requires_payment_method", latest_charge=charge))
    state = provider.fetch_payment("pi_FAKE002")
    assert state.returned_after_success
    assert state.succeeded_at == datetime.fromtimestamp(fx.CREATED + 2, UTC)


# --- Decision 1: the time the money was taken ----------------------------------------------


def test_succeeded_at_is_the_charge_time_and_only_when_succeeded(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider, http = stripe
    http.on("get /v1/payment_intents/pi_FAKE001", fx.payment_intent())
    assert provider.fetch_payment("pi_FAKE001").succeeded_at == datetime.fromtimestamp(
        fx.CREATED + 2, UTC
    )
    http.on("get /v1/payment_intents/pi_FAKE001", fx.payment_intent(latest_charge="ch_FAKE001"))
    assert provider.fetch_payment("pi_FAKE001").succeeded_at == datetime.fromtimestamp(
        fx.CREATED, UTC
    )  # the charge not expanded: the intent's time
    http.on("get /v1/payment_intents/pi_FAKE001", fx.payment_intent(status="processing"))
    assert provider.fetch_payment("pi_FAKE001").succeeded_at is None


# --- P04-8: disputes ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "expected", "withdrawn"),
    [
        ("needs_response", DisputeStatus.OPEN, True),
        ("under_review", DisputeStatus.OPEN, True),
        ("appeal_needs_response", DisputeStatus.OPEN, True),
        ("appeal_under_review", DisputeStatus.OPEN, True),
        ("won", DisputeStatus.WON, True),
        ("lost", DisputeStatus.LOST, True),
        ("warning_needs_response", DisputeStatus.INQUIRY, False),
        ("warning_under_review", DisputeStatus.INQUIRY, False),
        ("warning_closed", DisputeStatus.WON, False),
        ("prevented", DisputeStatus.PREVENTED, False),
    ],
)
def test_every_dispute_status_and_whether_money_moved(
    stripe: tuple[StripeProvider, StubHttp],
    status: str,
    expected: DisputeStatus,
    withdrawn: bool,
) -> None:
    provider, http = stripe
    http.on("get /v1/disputes/du_FAKE001", fx.dispute(status=status))
    dispute = provider.fetch_event_object(event_about(ProviderObjectKind.DISPUTE, "du_FAKE001"))
    assert dispute.dispute is not None
    assert (dispute.dispute.status, dispute.dispute.funds_withdrawn) == (expected, withdrawn)


@pytest.mark.parametrize(
    ("transactions", "withdrawn"),
    [
        ([], False),
        ([fx.balance_transaction(amount=-5000, fee=1500)], True),
        ([fx.balance_transaction(amount=-5000), fx.balance_transaction(amount=5000)], True),
        ([fx.balance_transaction(amount=0, fee=0)], False),
        (["txn_FAKE1"], True),  # not expanded: by the status
    ],
)
def test_funds_withdrawn_comes_from_the_disputes_balance_transactions(
    stripe: tuple[StripeProvider, StubHttp], transactions: list[Any], withdrawn: bool
) -> None:
    provider, http = stripe
    body = fx.dispute(status="needs_response", balance_transactions=transactions)
    http.on("get /v1/disputes/du_FAKE001", body)
    dispute = provider.fetch_event_object(event_about(ProviderObjectKind.DISPUTE, "du_FAKE001"))
    assert dispute.dispute is not None
    assert dispute.dispute.funds_withdrawn is withdrawn


def test_a_dispute_status_we_do_not_know_is_unreadable(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider, http = stripe
    http.on("get /v1/disputes/du_FAKE001", fx.dispute(status="charge_refunded"))
    with pytest.raises(ObjectGone):
        provider.fetch_event_object(event_about(ProviderObjectKind.DISPUTE, "du_FAKE001"))


# --- P04-2, P04-11: the events list ----------------------------------------------------------


def test_an_odd_event_in_a_page_is_other_and_the_page_goes_on(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider, http = stripe
    balance = fx.event("balance.available", {"object": "balance"}, id="evt_FAKE002")
    unreadable = {**fx.event("payout.paid", {"id": "po_FAKE1"}, id="evt_FAKE003"), "data": 5}
    normal = fx.event("payout.paid", {"id": "po_FAKE1"}, id="evt_FAKE004")
    http.on("get /v1/events", fx.listing([normal, unreadable, balance]))
    events = list(provider.list_events_since("evt_FAKE001"))
    assert [(e.event_id, e.object_kind, e.object_ref) for e in events] == [
        ("evt_FAKE002", ProviderObjectKind.OTHER, "evt_FAKE002"),
        ("evt_FAKE003", ProviderObjectKind.OTHER, "evt_FAKE003"),
        ("evt_FAKE004", ProviderObjectKind.PAYOUT, "po_FAKE1"),
    ]


@pytest.mark.parametrize(
    ("status", "code"), [(404, "resource_missing"), (400, "parameter_invalid_string")]
)
def test_a_cursor_stripe_no_longer_keeps_is_expired_at_once(
    stripe: tuple[StripeProvider, StubHttp], status: int, code: str
) -> None:
    provider, http = stripe
    http.on("get /v1/events", error(status, "invalid_request_error", code), status)
    with pytest.raises(CursorExpired):
        provider.list_events_since("evt_FAKEOLD")  # raised by the call, not on reading


@pytest.mark.parametrize(
    ("answer", "status"),
    [(error(500, "api_error"), 500), (Disconnect, 200), (error(401, "invalid_request_error"), 401)],
)
def test_other_failures_of_the_first_page_are_not_an_expired_cursor(
    stripe: tuple[StripeProvider, StubHttp], answer: Any, status: int
) -> None:
    provider, http = stripe
    http.on("get /v1/events", answer, status)
    with pytest.raises(ProviderError) as raised:
        provider.list_events_since("evt_FAKE001")
    assert not isinstance(raised.value, CursorExpired)


def test_a_first_page_we_cannot_read_is_an_error(stripe: tuple[StripeProvider, StubHttp]) -> None:
    provider, http = stripe
    http.on("get /v1/events", {"object": "list", "data": "x", "has_more": False})
    with pytest.raises(ProviderError):
        provider.list_events_since("evt_FAKE001")


# --- P04-12: a 200 for something else --------------------------------------------------------


@pytest.mark.parametrize(
    "answer",
    [
        fx.payment_intent(amount=999_999),
        fx.payment_intent(metadata={"giving_reference": "gift-1", "giving_attempt": "attempt-9"}),
        fx.payment_intent(metadata={"giving_reference": "gift-9", "giving_attempt": "attempt-1"}),
        fx.payment_intent(metadata={}),
    ],
)
def test_a_charge_answered_for_another_amount_or_attempt_is_unknown(
    stripe: tuple[StripeProvider, StubHttp], answer: dict[str, Any]
) -> None:
    provider, http = stripe
    http.on(PI, answer)
    with pytest.raises(OutcomeUnknown, match="not for the charge"):
        provider.charge_saved(saved(), idempotency_key="gift-1-1")


def test_a_charge_answered_for_exactly_ours_is_read(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider, http = stripe
    http.on(PI, fx.payment_intent())
    result = provider.charge_saved(saved(), idempotency_key="gift-1-1")
    assert result.status is ChargeStatus.SUCCEEDED


# --- P04-13, D33, gap 15: the hosted page ------------------------------------------------------


def test_a_page_without_an_expiry_sends_none_so_a_replay_is_identical(
    stripe: tuple[StripeProvider, StubHttp], clock: FakeClock
) -> None:
    provider, http = stripe
    http.on("post /v1/checkout/sessions", fx.open_session())
    http.on("post /v1/checkout/sessions", fx.open_session())
    provider.create_checkout(checkout_request(), idempotency_key="gift-1-1")
    clock.advance(timedelta(minutes=7))
    provider.create_checkout(checkout_request(), idempotency_key="gift-1-1")
    first, second = [s.params for s in http.sent]
    assert first == second
    assert "expires_at" not in first


def test_a_page_with_an_expiry_sends_it(stripe: tuple[StripeProvider, StubHttp]) -> None:
    provider, http = stripe
    http.on("post /v1/checkout/sessions", fx.open_session())
    expires = NOW + timedelta(hours=2)
    provider.create_checkout(checkout_request(expires_at=expires), idempotency_key="k")
    assert http.last("post /v1/checkout/sessions").params["expires_at"] == str(
        int(expires.timestamp())
    )


def test_a_card_only_page_asks_nothing_of_bank_verification(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider, http = stripe
    http.on("post /v1/checkout/sessions", fx.open_session())
    provider.create_checkout(checkout_request(), idempotency_key="k")
    params = http.last("post /v1/checkout/sessions").params
    assert not any(key.startswith("payment_method_options") for key in params)


def test_a_bank_page_asks_for_instant_verification_only(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    """Decision 33: no account awaiting micro-deposits, in either mode."""
    provider, http = stripe
    for request in (
        checkout_request(method_kinds=(MethodKind.BANK,)),
        checkout_request(
            mode=CheckoutMode.SETUP,
            amount_cents=None,
            attempt_reference=None,
            method_kinds=(MethodKind.BANK, MethodKind.CARD),
        ),
    ):
        http.on("post /v1/checkout/sessions", fx.open_session())
        provider.create_checkout(request, idempotency_key="k")
        params = http.last("post /v1/checkout/sessions").params
        assert params["payment_method_options[us_bank_account][verification_method]"] == "instant"


def test_the_success_url_is_passed_as_given(stripe: tuple[StripeProvider, StubHttp]) -> None:
    """Contract-gaps 15: P05 adds ``{CHECKOUT_SESSION_ID}``; we send it unchanged."""
    provider, http = stripe
    http.on("post /v1/checkout/sessions", fx.open_session())
    provider.create_checkout(checkout_request(), idempotency_key="k")
    sent = http.last("post /v1/checkout/sessions").params["success_url"]
    assert sent == "https://church.example.test/thanks?session_id={CHECKOUT_SESSION_ID}"


def complete(intent_status: str, **intent: Any) -> dict[str, Any]:
    return fx.checkout_session(payment_intent={**fx.payment_intent(status=intent_status), **intent})


@pytest.mark.parametrize(
    ("session", "ready"),
    [
        (complete("succeeded"), True),
        (complete("processing"), True),
        (complete("requires_action"), False),  # e.g. awaiting micro-deposits
        (complete("requires_payment_method"), False),
        (fx.checkout_session(payment_intent="pi_FAKE001"), False),  # cannot tell: not ready
        (fx.open_session(), False),
        (fx.setup_session(), True),
        (
            fx.setup_session(
                setup_intent={**fx.setup_session()["setup_intent"], "status": "requires_action"}
            ),
            False,
        ),
        (fx.setup_session(setup_intent="seti_FAKE001"), False),
    ],
)
def test_a_completed_page_says_whether_its_method_is_ready(
    stripe: tuple[StripeProvider, StubHttp], session: dict[str, Any], ready: bool
) -> None:
    provider, http = stripe
    http.on("get /v1/checkout/sessions/cs_test_FAKE001", session)
    assert provider.fetch_checkout("cs_test_FAKE001").method_ready is ready


def test_an_open_page_reports_no_payment_even_with_an_intent(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    """R13: ``payment_ref`` only once the page is complete."""
    provider, http = stripe
    session = fx.open_session(payment_intent=fx.payment_intent(status="requires_payment_method"))
    http.on("get /v1/checkout/sessions/cs_test_FAKE001", session)
    result = provider.fetch_checkout("cs_test_FAKE001")
    assert result.payment_ref is None
    assert result.payment_method_ref is None


def test_a_set_up_page_with_a_currency_must_be_dollars(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider, http = stripe
    http.on("get /v1/checkout/sessions/cs_test_FAKE001", fx.setup_session(currency="eur"))
    with pytest.raises(ObjectGone):
        provider.fetch_checkout("cs_test_FAKE001")
    http.on("get /v1/checkout/sessions/cs_test_FAKE001", fx.setup_session(currency="usd"))
    assert provider.fetch_checkout("cs_test_FAKE001").mode is CheckoutMode.SETUP


# --- P04-20: the currency Stripe always sends ------------------------------------------------


@pytest.mark.parametrize(
    ("route", "body", "read"),
    [
        ("get /v1/payment_intents/pi_FAKE001", fx.payment_intent(), "payment"),
        ("get /v1/checkout/sessions/cs_test_FAKE001", fx.checkout_session(), "checkout"),
        ("get /v1/refunds/re_FAKE001", fx.refund(), "refund"),
        ("get /v1/disputes/du_FAKE001", fx.dispute(), "dispute"),
        ("get /v1/payouts/po_FAKE001", fx.payout(), "payout"),
    ],
)
def test_an_object_without_its_currency_is_refused(
    stripe: tuple[StripeProvider, StubHttp], route: str, body: dict[str, Any], read: str
) -> None:
    provider, http = stripe
    body = {key: value for key, value in body.items() if key != "currency"}
    http.on(route, body)
    ref = route.rsplit("/", 1)[1]
    kinds = {
        "refund": ProviderObjectKind.REFUND,
        "dispute": ProviderObjectKind.DISPUTE,
        "payout": ProviderObjectKind.PAYOUT,
    }
    with pytest.raises(ObjectGone):
        if read == "payment":
            provider.fetch_payment(ref)
        elif read == "checkout":
            provider.fetch_checkout(ref)
        else:
            provider.fetch_event_object(event_about(kinds[read], ref))


def test_a_payout_line_without_its_currency_is_refused(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider, http = stripe
    row = {k: v for k, v in fx.balance_transaction().items() if k != "currency"}
    http.on("get /v1/balance_transactions", fx.listing([row]))
    with pytest.raises(ProviderError):
        list(provider.list_payout_lines("po_FAKE001"))


def test_a_payout_line_that_does_not_add_up_is_refused_by_the_line_itself(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    """R14: the shape's own check was redundant (``PayoutLine`` checks) and is gone."""
    provider, http = stripe
    http.on("get /v1/balance_transactions", fx.listing([fx.balance_transaction(net=1)]))
    with pytest.raises(ProviderError):
        list(provider.list_payout_lines("po_FAKE001"))


# --- Gap 33: the payout lines the books may not explain ----------------------------------------


@pytest.mark.parametrize(
    ("category", "expected"),
    [
        ("refund_failure", PayoutLineCategory.REFUND_FAILURE),
        ("payout_reversal", PayoutLineCategory.PAYOUT_REVERSAL),
        ("risk_reserved_funds", PayoutLineCategory.RESERVE),
    ],
)
def test_failed_refunds_resent_payouts_and_reserves_are_their_own_lines(
    stripe: tuple[StripeProvider, StubHttp], category: str, expected: PayoutLineCategory
) -> None:
    provider, http = stripe
    row = fx.balance_transaction(reporting_category=category, amount=-300, fee=0)
    http.on("get /v1/balance_transactions", fx.listing([row]))
    [line] = provider.list_payout_lines("po_FAKE001")
    assert line.category is expected


# --- Gap 12, decision 33: a saved method on its own --------------------------------------------


def test_an_unknown_payment_method_is_gone(stripe: tuple[StripeProvider, StubHttp]) -> None:
    provider, http = stripe
    http.on(
        "get /v1/payment_methods/pm_FAKE9",
        error(404, "invalid_request_error", "resource_missing"),
        404,
    )
    with pytest.raises(ObjectGone):
        provider.fetch_payment_method("pm_FAKE9")


def bank_method(**account: Any) -> dict[str, Any]:
    body = fx.bank_payment_method()
    return {**body, "us_bank_account": {**body["us_bank_account"], **account}}


@pytest.mark.parametrize(
    ("method", "verified", "usable"),
    [
        (bank_method(), True, True),
        (bank_method(financial_connections_account=None), False, True),
        (bank_method(status_details={"blocked": {"reason": "debit_not_authorized"}}), True, False),
        (bank_method(status_details={"blocked": None}), True, True),
        ({**bank_method(), "customer": None}, True, False),
        (fx.card_payment_method(), True, True),
    ],
)
def test_a_methods_state_comes_from_the_method_itself(
    stripe: tuple[StripeProvider, StubHttp], method: dict[str, Any], verified: bool, usable: bool
) -> None:
    provider, http = stripe
    http.on(f"get /v1/payment_methods/{method['id']}", method)
    state = provider.fetch_payment_method(method["id"])
    assert (state.verified, state.usable, state.mandate_ref) == (verified, usable, None)


def test_a_payment_method_event_is_read_like_fetch_payment_method(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider, http = stripe
    http.on("get /v1/payment_methods/pm_FAKE002", bank_method(financial_connections_account=None))
    found = provider.fetch_event_object(
        event_about(ProviderObjectKind.PAYMENT_METHOD, "pm_FAKE002")
    )
    assert found.payment_method is not None
    assert not found.payment_method.verified


# --- P04-14: the lookup never lets an error out ------------------------------------------------


def test_a_lookup_finding_a_malformed_id_cannot_tell(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider, http = stripe
    odd = fx.payment_intent(id="pi_FAKE/../x", latest_charge="ch_FAKE001")
    http.on("get /v1/payment_intents/search", fx.search([odd]))
    lookup = provider.find_payment_for_attempt("attempt-1", customer_ref=None, created_after=NOW)
    assert lookup.result is LookupResult.CANNOT_TELL


def test_a_lookup_whose_payment_reads_back_for_another_attempt_cannot_tell(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider, http = stripe
    http.on("get /v1/payment_intents/search", fx.search([fx.payment_intent()]))
    other = fx.payment_intent(metadata={"giving_reference": "gift-1", "giving_attempt": "a-9"})
    http.on("get /v1/payment_intents/pi_FAKE001", other)
    lookup = provider.find_payment_for_attempt("attempt-1", customer_ref=None, created_after=NOW)
    assert lookup.result is LookupResult.CANNOT_TELL


def test_the_lookup_reaches_back_exactly_as_far_as_asked(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    """P04-10: the caller's ``created_after`` (already ``LOOKUP_SLACK`` back), no tighter."""
    provider, http = stripe
    http.on("get /v1/payment_intents", fx.listing([]))
    since = NOW - timedelta(hours=48)
    provider.find_payment_for_attempt("attempt-1", customer_ref="cus_FAKE001", created_after=since)
    sent = http.last("get /v1/payment_intents").params["created[gte]"]
    assert sent == str(int(since.timestamp()))


# --- P04-18: the API version -------------------------------------------------------------------


def test_every_request_names_the_pinned_api_version(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider, http = stripe
    http.on("get /v1/payment_intents/pi_FAKE001", fx.payment_intent())
    provider.fetch_payment("pi_FAKE001")
    assert http.last("get /v1/payment_intents/pi_FAKE001").headers["Stripe-Version"] == (
        stripe_api.API_VERSION
    )
    assert stripe_library.api_version == stripe_api.API_VERSION  # the library's own shapes


# --- P04-5, decision 30: nothing personal in the logs ----------------------------------------


def test_the_librarys_logger_is_fixed_at_warning_and_kept_to_itself(
    stripe: tuple[StripeProvider, StubHttp], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)  # the root logger at its most talkative
    provider, http = stripe
    method = fx.card_payment_method()
    http.on("get /v1/payment_methods/pm_FAKE001", method)
    http.on("get /v1/payment_methods/pm_FAKE002", error(402, "card_error", message=fx.EMAIL), 402)
    provider.fetch_payment_method("pm_FAKE001")
    with pytest.raises(ProviderError):
        provider.fetch_payment_method("pm_FAKE002")
    assert fx.EMAIL not in caplog.text
    assert fx.NAME not in caplog.text
    assert json.dumps(method["billing_details"]) not in caplog.text
    logger = logging.getLogger("stripe")
    assert (logger.level, logger.propagate) == (logging.WARNING, False)


def test_the_logs_are_quiet_after_someone_loosened_them(
    stripe: tuple[StripeProvider, StubHttp], caplog: pytest.LogCaptureFixture
) -> None:
    logger = logging.getLogger("stripe")
    logger.setLevel(logging.DEBUG)
    logger.propagate = True
    try:
        provider, http = make_provider(FakeClock(NOW))  # making a client quiets it again
        caplog.set_level(logging.DEBUG)
        http.on("get /v1/payment_methods/pm_FAKE001", fx.card_payment_method())
        provider.fetch_payment_method("pm_FAKE001")
        assert fx.EMAIL not in caplog.text
    finally:
        stripe_api.quiet_stripe_logs()


def test_the_librarys_console_logging_refuses_to_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STRIPE_LOG", "debug")
    with pytest.raises(ConfigError, match="STRIPE_LOG"):
        stripe_api.quiet_stripe_logs()
    monkeypatch.delenv("STRIPE_LOG")
    monkeypatch.setattr(stripe_library, "log", "info")
    with pytest.raises(ConfigError):
        stripe_api.LibraryStripeApi.for_key("rk_test_FAKE001", http_client=StubHttp())


def test_the_version_stays_pinned_when_the_library_moves_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P04-18: a library upgrade (here, its default version changed) cannot change the
    shapes we are sent."""
    from stripe._api_version import _ApiVersion

    monkeypatch.setattr(_ApiVersion, "CURRENT", "2099-01-01.FAKE")
    provider, http = make_provider(FakeClock(NOW))
    http.on("get /v1/payment_intents/pi_FAKE001", fx.payment_intent())
    provider.fetch_payment("pi_FAKE001")
    sent = http.last("get /v1/payment_intents/pi_FAKE001").headers["Stripe-Version"]
    assert sent == stripe_api.API_VERSION


def test_building_the_factory_quiets_the_librarys_logger() -> None:
    """Decision 30: fixed at start-up, before any client is made."""
    from giving.providers.factory import DefaultProviderFactory
    from giving.vault import LocalKeyVault, open_sealed
    from tests.fixtures.strict import StrictAudit

    logger = logging.getLogger("stripe")
    logger.setLevel(logging.DEBUG)
    logger.propagate = True
    try:
        DefaultProviderFactory(
            vault=LocalKeyVault.from_spec(LocalKeyVault.generate_spec()),
            open_sealed=open_sealed,
            audit=StrictAudit(),
            clock=FakeClock(NOW),
        )
        assert (logger.level, logger.propagate) == (logging.WARNING, False)
    finally:
        stripe_api.quiet_stripe_logs()
