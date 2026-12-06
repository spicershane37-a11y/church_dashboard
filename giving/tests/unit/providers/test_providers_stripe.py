# SPDX-License-Identifier: AGPL-3.0-or-later
"""``StripeProvider`` against hand-written Stripe shapes, through the real stripe library
with its HTTP layer stubbed (no network)."""

from __future__ import annotations

import json
from dataclasses import fields
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest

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
    LookupResult,
    MethodKind,
    ObjectGone,
    OutcomeUnknown,
    PaymentProvider,
    PaymentStatus,
    PayoutLineCategory,
    PayoutStatus,
    ProviderError,
    ProviderEvent,
    ProviderObjectKind,
    ProviderUnavailable,
    RefundStatus,
    SavedChargeRequest,
    WebhookRejected,
)
from giving.core.clock import FakeClock
from giving.core.errors import InvalidInput
from giving.core.money import Cents
from giving.providers import signature
from giving.providers.keys import LiveKeyRefused
from giving.providers.stripe_provider import StripeProvider
from tests.unit.providers import stripe_fixtures as fx
from tests.unit.providers.stub_http import (
    LIVE_KEY,
    SECRET,
    Disconnect,
    StubHttp,
    error,
    make_provider,
)

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
PI = "post /v1/payment_intents"


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(NOW)


@pytest.fixture
def stripe(clock: FakeClock) -> tuple[StripeProvider, StubHttp]:
    return make_provider(clock)


def saved(kind: MethodKind = MethodKind.CARD) -> SavedChargeRequest:
    return SavedChargeRequest(
        customer_ref="cus_FAKE001",
        payment_method_ref="pm_FAKE001",
        method_kind=kind,
        amount_cents=Cents(5000),
        reference="gift-1",
        attempt_reference="attempt-1",
        description="Gift gift-1",
        mandate_ref="mandate_FAKE001" if kind is MethodKind.BANK else None,
    )


def checkout_request(**changes: Any) -> CheckoutRequest:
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
        "save_method": False,
    }
    values.update(changes)
    return CheckoutRequest(**values)


def everything_in(value: object) -> str:
    """Every field of a contract value, deeply, as text: for "nothing personal came out"."""
    if hasattr(value, "__dataclass_fields__"):
        return " ".join(everything_in(getattr(value, f.name)) for f in fields(value))  # type: ignore[arg-type]
    return str(value)


def test_it_is_a_payment_provider_and_hides_its_secrets(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider: PaymentProvider = stripe[0]
    assert "FAKE001" not in repr(provider)
    assert "hidden" in repr(provider)
    assert "mode=test" in repr(provider)
    assert "FAKE001" not in repr(stripe[0]._api)


@pytest.mark.parametrize("key", ["sk_test_FAKE001", "pk_test_FAKE001", "FAKE"])
def test_it_refuses_any_key_but_a_restricted_one(clock: FakeClock, key: str) -> None:
    with pytest.raises(InvalidInput, match="restricted"):
        make_provider(clock, key=key)


# --- Checkout --------------------------------------------------------------------------------


def test_a_payment_checkout_sends_our_references_and_makes_the_customer(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider, http = stripe
    http.on("post /v1/checkout/sessions", fx.open_session())
    redirect = provider.create_checkout(checkout_request(), idempotency_key="gift-1-1")
    assert redirect.checkout_ref == "cs_test_FAKE001"
    assert redirect.url.startswith("https://checkout.stripe.com/")
    assert redirect.expires_at == datetime.fromtimestamp(fx.CREATED + 86_400, UTC)
    sent = http.last("post /v1/checkout/sessions")
    assert sent.headers["Idempotency-Key"] == "gift-1-1"
    assert sent.params == {
        "mode": "payment",
        "payment_method_types[0]": "us_bank_account",
        "payment_method_types[1]": "card",
        "client_reference_id": "gift-1",
        "metadata[giving_reference]": "gift-1",
        "metadata[giving_attempt]": "attempt-1",
        "success_url": "https://church.example.test/thanks",
        "cancel_url": "https://church.example.test/give",
        "payment_method_options[us_bank_account][verification_method]": "instant",
        "line_items[0][price_data][currency]": "usd",
        "line_items[0][price_data][unit_amount]": "5000",
        "line_items[0][price_data][product_data][name]": "Gift to General Fund",
        "line_items[0][quantity]": "1",
        "payment_intent_data[metadata][giving_reference]": "gift-1",
        "payment_intent_data[metadata][giving_attempt]": "attempt-1",
        "payment_intent_data[description]": "Gift to General Fund",
        "customer_creation": "always",
    }


def test_a_checkout_that_saves_the_method_for_a_known_customer(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider, http = stripe
    http.on("post /v1/checkout/sessions", fx.open_session())
    expires = NOW + timedelta(hours=2)
    provider.create_checkout(
        checkout_request(
            customer_ref="cus_FAKE001",
            save_method=True,
            covers_fee=True,
            method_kinds=(MethodKind.CARD,),
            expires_at=expires,
        ),
        idempotency_key="gift-1-1",
    )
    params = http.last("post /v1/checkout/sessions").params
    assert params["customer"] == "cus_FAKE001"
    assert "customer_creation" not in params
    assert params["payment_intent_data[setup_future_usage]"] == "off_session"
    assert params["payment_method_types[0]"] == "card"
    assert "payment_method_types[1]" not in params
    assert params["expires_at"] == str(int(expires.timestamp()))


def test_a_set_up_checkout_makes_the_customer_first_without_a_name(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider, http = stripe
    http.on("post /v1/customers", {"id": "cus_FAKE009", "object": "customer"})
    http.on("post /v1/checkout/sessions", fx.open_session(mode="setup"))
    request = checkout_request(
        mode=CheckoutMode.SETUP,
        amount_cents=None,
        attempt_reference=None,
        reference="schedule-1",
        save_method=True,
    )
    provider.create_checkout(request, idempotency_key="schedule-1-setup")
    customer = http.last("post /v1/customers")
    assert customer.params == {"metadata[giving_reference]": "schedule-1"}
    assert customer.headers["Idempotency-Key"] == "schedule-1-setup-customer"
    params = http.last("post /v1/checkout/sessions").params
    assert params["mode"] == "setup"
    assert params["customer"] == "cus_FAKE009"
    assert params["setup_intent_data[metadata][giving_reference]"] == "schedule-1"
    assert "metadata[giving_attempt]" not in params
    assert not any(k.startswith(("line_items", "payment_intent_data")) for k in params)


def test_a_set_up_checkout_for_a_known_customer_makes_no_customer(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider, http = stripe
    http.on("post /v1/checkout/sessions", fx.open_session(mode="setup"))
    request = checkout_request(
        mode=CheckoutMode.SETUP,
        amount_cents=None,
        attempt_reference=None,
        customer_ref="cus_FAKE001",
    )
    provider.create_checkout(request, idempotency_key="schedule-1-setup")
    assert [s.path for s in http.sent] == ["/v1/checkout/sessions"]


@pytest.mark.parametrize(
    "answer",
    [
        fx.open_session(url="http://checkout.stripe.com/c/pay/x"),  # not https
        fx.open_session(url=None),
        {"id": "cs_FAKE1"},
    ],
)
def test_a_checkout_answer_we_cannot_use_is_an_error(
    stripe: tuple[StripeProvider, StubHttp], answer: dict[str, Any]
) -> None:
    provider, http = stripe
    http.on("post /v1/checkout/sessions", answer)
    with pytest.raises(ProviderError, match="expected shape"):
        provider.create_checkout(checkout_request(), idempotency_key="k")


def test_a_customer_answer_without_an_id_is_an_error(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider, http = stripe
    http.on("post /v1/customers", {"object": "customer"})
    request = checkout_request(mode=CheckoutMode.SETUP, amount_cents=None, attempt_reference=None)
    with pytest.raises(ProviderError):
        provider.create_checkout(request, idempotency_key="k")


def test_a_completed_payment_checkout_is_read_from_stripe(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider, http = stripe
    http.on("get /v1/checkout/sessions/cs_test_FAKE001", fx.checkout_session())
    result = provider.fetch_checkout("cs_test_FAKE001")
    assert http.last("get /v1/checkout/sessions/cs_test_FAKE001").params == {
        "expand[0]": "payment_intent.payment_method",
        "expand[1]": "payment_intent.latest_charge",
        "expand[2]": "setup_intent.payment_method",
    }
    assert result.status is CheckoutStatus.COMPLETE
    assert result.mode is CheckoutMode.PAYMENT
    assert result.reference == "gift-1"
    assert result.amount_cents == 5000
    assert result.payment_ref == "pi_FAKE001"
    assert result.payment_method_ref == "pm_FAKE001"
    assert result.customer_ref == "cus_FAKE001"
    assert result.method_kind is MethodKind.CARD
    assert result.mandate_ref is None
    assert fx.NAME not in everything_in(result)
    assert fx.EMAIL not in everything_in(result)


def test_a_bank_payment_checkout_reports_its_mandate(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider, http = stripe
    intent = {**fx.bank_payment_intent(), "payment_method": fx.bank_payment_method()}
    http.on("get /v1/checkout/sessions/cs_FAKE2", fx.checkout_session(payment_intent=intent))
    result = provider.fetch_checkout("cs_FAKE2")
    assert result.method_kind is MethodKind.BANK
    assert result.mandate_ref == "mandate_FAKE001"
    assert result.payment_ref == "pi_FAKE002"


def test_a_completed_set_up_checkout_names_the_saved_method_and_mandate(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider, http = stripe
    http.on("get /v1/checkout/sessions/cs_FAKE3", fx.setup_session())
    result = provider.fetch_checkout("cs_FAKE3")
    assert result.mode is CheckoutMode.SETUP
    assert result.payment_ref is None
    assert result.amount_cents is None
    assert result.payment_method_ref == "pm_FAKE002"
    assert result.method_kind is MethodKind.BANK
    assert result.mandate_ref == "mandate_FAKE001"
    assert result.reference == "schedule-1"


@pytest.mark.parametrize(
    ("session", "status"),
    [
        (fx.open_session(), CheckoutStatus.OPEN),
        (fx.open_session(status="expired"), CheckoutStatus.EXPIRED),
    ],
)
def test_an_unfinished_checkout_reports_nothing_paid(
    stripe: tuple[StripeProvider, StubHttp], session: dict[str, Any], status: CheckoutStatus
) -> None:
    provider, http = stripe
    http.on("get /v1/checkout/sessions/cs_FAKE4", session)
    result = provider.fetch_checkout("cs_FAKE4")
    assert result.status is status
    assert (result.payment_ref, result.payment_method_ref, result.method_kind) == (None, None, None)


def test_an_unexpanded_checkout_still_reads(stripe: tuple[StripeProvider, StubHttp]) -> None:
    provider, http = stripe
    http.on("get /v1/checkout/sessions/cs_FAKE5", fx.checkout_session(payment_intent="pi_FAKE001"))
    result = provider.fetch_checkout("cs_FAKE5")
    assert result.payment_ref == "pi_FAKE001"
    assert result.method_kind is None


@pytest.mark.parametrize(
    "session",
    [
        fx.checkout_session(mode="subscription"),
        fx.checkout_session(status="weird"),
        fx.checkout_session(currency="eur"),
        fx.checkout_session(object="payment_intent"),
        fx.checkout_session(amount_total=-1),
        fx.checkout_session(client_reference_id=None),
    ],
)
def test_a_checkout_we_never_make_is_refused(
    stripe: tuple[StripeProvider, StubHttp], session: dict[str, Any]
) -> None:
    provider, http = stripe
    http.on("get /v1/checkout/sessions/cs_FAKE6", session)
    with pytest.raises(ProviderError):
        provider.fetch_checkout("cs_FAKE6")


@pytest.mark.parametrize("ref", ["", "cs_FAKE/../../v1/refunds", "cs_FAKE?x=1", "cs FAKE", "cs_é"])
def test_a_reference_cannot_change_the_address(
    stripe: tuple[StripeProvider, StubHttp], ref: str
) -> None:
    provider, http = stripe
    with pytest.raises(InvalidInput):
        provider.fetch_checkout(ref)
    assert http.sent == []


# --- Saved charges ---------------------------------------------------------------------------


def test_a_saved_card_charge_sends_our_key_and_attempt(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider, http = stripe
    http.on(PI, fx.payment_intent())
    result = provider.charge_saved(saved(), idempotency_key="gift-1-1")
    assert result == ChargeResult(ChargeStatus.SUCCEEDED, "pi_FAKE001")
    sent = http.last(PI)
    assert sent.headers["Idempotency-Key"] == "gift-1-1"
    assert sent.params == {
        "amount": "5000",
        "currency": "usd",
        "customer": "cus_FAKE001",
        "payment_method": "pm_FAKE001",
        "payment_method_types[0]": "card",
        "off_session": "true",
        "confirm": "true",
        "description": "Gift gift-1",
        "metadata[giving_reference]": "gift-1",
        "metadata[giving_attempt]": "attempt-1",
    }


def test_a_bank_debit_sends_the_mandate_and_is_processing(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider, http = stripe
    http.on(PI, fx.bank_payment_intent(status="processing"))
    result = provider.charge_saved(saved(MethodKind.BANK), idempotency_key="gift-1-1")
    assert result == ChargeResult(ChargeStatus.PROCESSING, "pi_FAKE002")
    params = http.last(PI).params
    assert params["mandate"] == "mandate_FAKE001"
    assert params["payment_method_types[0]"] == "us_bank_account"


@pytest.mark.parametrize(
    ("decline", "code", "expected"),
    [
        ("insufficient_funds", "card_declined", FailureCode.INSUFFICIENT_FUNDS),
        ("do_not_honor", "card_declined", FailureCode.DO_NOT_HONOR),
        ("stolen_card", "card_declined", FailureCode.LOST_OR_STOLEN),
        ("something_new", "card_declined", FailureCode.GENERIC_DECLINE),
        ("something_new", "something_else", FailureCode.OTHER),
        ("", "expired_card", FailureCode.EXPIRED_CARD),
        ("", "incorrect_cvc", FailureCode.INCORRECT_DETAILS),
    ],
)
def test_a_card_decline_is_a_failed_charge_with_our_code(
    stripe: tuple[StripeProvider, StubHttp], decline: str, code: str, expected: FailureCode
) -> None:
    provider, http = stripe
    http.on(PI, fx.card_error(decline, code=code), 402)
    result = provider.charge_saved(saved(), idempotency_key="k")
    assert result.status is ChargeStatus.FAILED
    assert result.failure_code is expected
    assert result.payment_ref == "pi_FAKE001"
    assert result.processor_code == (f"{code}/{decline}" if decline else code)


def test_a_bank_decline_maps_bank_codes(stripe: tuple[StripeProvider, StubHttp]) -> None:
    provider, http = stripe
    intent = fx.bank_payment_intent(status="requires_payment_method")
    http.on(PI, fx.card_error("", code="account_closed", intent=intent), 402)
    result = provider.charge_saved(saved(MethodKind.BANK), idempotency_key="k")
    assert (result.status, result.failure_code) == (ChargeStatus.FAILED, FailureCode.ACCOUNT_CLOSED)


def test_a_decline_before_any_payment_existed_has_no_payment(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider, http = stripe
    http.on(PI, {"error": {"type": "card_error", "code": "card_declined"}}, 402)
    result = provider.charge_saved(saved(), idempotency_key="k")
    assert (result.status, result.payment_ref) == (ChargeStatus.FAILED, None)
    assert result.failure_code is FailureCode.GENERIC_DECLINE


def test_authentication_required_off_session_is_requires_action(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider, http = stripe
    http.on(PI, fx.card_error("authentication_required"), 402)
    result = provider.charge_saved(saved(), idempotency_key="k")
    assert result.status is ChargeStatus.REQUIRES_ACTION
    assert result.failure_code is FailureCode.AUTHENTICATION_REQUIRED


@pytest.mark.parametrize(
    ("answer", "status", "code"),
    [
        (
            fx.payment_intent(status="requires_action"),
            ChargeStatus.REQUIRES_ACTION,
            FailureCode.AUTHENTICATION_REQUIRED,
        ),
        (
            fx.payment_intent(
                status="requires_payment_method",
                last_payment_error={"code": "card_declined", "decline_code": "fraudulent"},
            ),
            ChargeStatus.FAILED,
            FailureCode.FRAUD_SUSPECTED,
        ),
        (fx.payment_intent(status="canceled"), ChargeStatus.FAILED, FailureCode.OTHER),
    ],
)
def test_a_charge_answered_without_an_error_status_is_read_from_the_payment(
    stripe: tuple[StripeProvider, StubHttp],
    answer: dict[str, Any],
    status: ChargeStatus,
    code: FailureCode,
) -> None:
    provider, http = stripe
    http.on(PI, answer)
    result = provider.charge_saved(saved(), idempotency_key="k")
    assert (result.status, result.failure_code) == (status, code)


@pytest.mark.parametrize(
    ("body", "status"),
    [
        (Disconnect, 0),  # timeout or dropped connection after sending
        (error(500, "api_error"), 500),
        (error(503, "api_error"), 503),
        (error(409, "idempotency_error"), 409),  # the same key is still running
        (error(400, "idempotency_error"), 400),  # Stripe's other spelling of the same
        ("<html>bad gateway</html>", 502),
        ("not json", 200),
        (json.dumps([1, 2]), 200),
        (fx.payment_intent(currency="eur"), 200),
        ({"object": "payment_intent"}, 200),
        (error(418, "teapot_error"), 418),
    ],
)
def test_a_charge_without_a_trustworthy_answer_is_outcome_unknown(
    stripe: tuple[StripeProvider, StubHttp], body: Any, status: int
) -> None:
    provider, http = stripe
    http.on(PI, body, status or 200)
    with pytest.raises(OutcomeUnknown) as raised:
        provider.charge_saved(saved(), idempotency_key="gift-1-1")
    assert raised.value.idempotency_key == "gift-1-1"
    assert raised.value.__cause__ is None
    assert "FAKE error message" not in str(raised.value)


@pytest.mark.parametrize(
    ("status", "error_type", "raised"),
    [
        (400, "invalid_request_error", ProviderError),
        (404, "invalid_request_error", ProviderError),
        (401, "invalid_request_error", ProviderError),
        (403, "invalid_request_error", ProviderError),
        (429, "rate_limit_error", ProviderUnavailable),
    ],
)
def test_a_charge_refused_before_it_ran_is_a_known_failure(
    stripe: tuple[StripeProvider, StubHttp], status: int, error_type: str, raised: type[Exception]
) -> None:
    provider, http = stripe
    http.on(PI, error(status, error_type), status)
    with pytest.raises(raised) as caught:
        provider.charge_saved(saved(), idempotency_key="k")
    assert not isinstance(caught.value, OutcomeUnknown)
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__


# --- Reading payments --------------------------------------------------------------------------


def test_a_card_payment_is_read_with_its_fee_and_card(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider, http = stripe
    http.on("get /v1/payment_intents/pi_FAKE001", fx.payment_intent())
    state = provider.fetch_payment("pi_FAKE001")
    assert http.last("get /v1/payment_intents/pi_FAKE001").params == {
        "expand[0]": "latest_charge.balance_transaction"
    }
    assert state.status is PaymentStatus.SUCCEEDED
    assert (state.reference, state.attempt_reference) == ("gift-1", "attempt-1")
    assert (state.customer_ref, state.payment_method_ref) == ("cus_FAKE001", "pm_FAKE001")
    assert state.method_kind is MethodKind.CARD
    assert (state.fee_cents, state.fee_billed_separately) == (175, False)
    assert (state.card_brand, state.card_country, state.funding) == (
        CardBrand.VISA,
        "US",
        Funding.DEBIT,
    )
    assert state.created_at == datetime.fromtimestamp(fx.CREATED, UTC)
    assert state.failure_code is None
    assert not state.returned_after_success
    assert fx.NAME not in everything_in(state)
    assert fx.EMAIL not in everything_in(state)


@pytest.mark.parametrize(
    ("charge", "fee", "separately"),
    [
        (fx.card_charge(balance_transaction=None), None, False),  # the fee is late
        (fx.card_charge(balance_transaction="txn_FAKE001"), None, False),  # not expanded
        (fx.card_charge(balance_transaction=fx.balance_transaction(fee=0)), 0, True),
    ],
)
def test_a_late_fee_is_unknown_and_a_zero_fee_is_never_free(
    stripe: tuple[StripeProvider, StubHttp],
    charge: dict[str, Any],
    fee: int | None,
    separately: bool,
) -> None:
    provider, http = stripe
    http.on("get /v1/payment_intents/pi_FAKE001", fx.payment_intent(latest_charge=charge))
    state = provider.fetch_payment("pi_FAKE001")
    assert (state.fee_cents, state.fee_billed_separately) == (fee, separately)


@pytest.mark.parametrize(
    ("card", "brand", "funding"),
    [
        ({"brand": "amex", "funding": "credit", "country": "GB"}, CardBrand.AMEX, Funding.CREDIT),
        ({"brand": "cartes_bancaires", "funding": "prepaid"}, CardBrand.OTHER, Funding.UNKNOWN),
        ({"brand": None, "funding": None}, None, Funding.UNKNOWN),
    ],
)
def test_card_brands_and_funding_are_our_words(
    stripe: tuple[StripeProvider, StubHttp],
    card: dict[str, Any],
    brand: CardBrand | None,
    funding: Funding,
) -> None:
    provider, http = stripe
    charge = fx.card_charge(payment_method_details={"type": "card", "card": card})
    http.on("get /v1/payment_intents/pi_FAKE001", fx.payment_intent(latest_charge=charge))
    state = provider.fetch_payment("pi_FAKE001")
    assert (state.card_brand, state.funding) == (brand, funding)


def test_a_bank_payment_has_no_card_details(stripe: tuple[StripeProvider, StubHttp]) -> None:
    provider, http = stripe
    http.on("get /v1/payment_intents/pi_FAKE002", fx.bank_payment_intent(status="processing"))
    state = provider.fetch_payment("pi_FAKE002")
    assert state.status is PaymentStatus.PROCESSING
    assert state.method_kind is MethodKind.BANK
    assert (state.card_brand, state.card_country, state.funding) == (None, None, None)


def test_a_failed_bank_debit_maps_its_return_code(stripe: tuple[StripeProvider, StubHttp]) -> None:
    provider, http = stripe
    charge = fx.bank_charge(
        status="failed", failure_code="debit_not_authorized", balance_transaction=None
    )
    intent = fx.bank_payment_intent(status="requires_payment_method", latest_charge=charge)
    http.on("get /v1/payment_intents/pi_FAKE002", intent)
    state = provider.fetch_payment("pi_FAKE002")
    assert state.status is PaymentStatus.FAILED
    assert state.failure_code is FailureCode.DEBIT_NOT_AUTHORIZED
    assert state.processor_code == "debit_not_authorized"
    assert not state.returned_after_success


def test_a_bank_debit_returned_after_success_stays_succeeded_and_is_flagged(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider, http = stripe
    charge = fx.bank_charge(
        status="failed", failure_code="insufficient_funds", failure_balance_transaction="txn_FAKE9"
    )
    intent = fx.bank_payment_intent(status="requires_payment_method", latest_charge=charge)
    http.on("get /v1/payment_intents/pi_FAKE002", intent)
    state = provider.fetch_payment("pi_FAKE002")
    assert state.status is PaymentStatus.SUCCEEDED
    assert state.returned_after_success
    assert state.failure_code is FailureCode.INSUFFICIENT_FUNDS


@pytest.mark.parametrize(
    ("intent", "status"),
    [
        (
            fx.payment_intent(status="requires_payment_method", latest_charge=None),
            PaymentStatus.REQUIRES_ACTION,
        ),
        (
            fx.payment_intent(status="requires_confirmation", latest_charge=None),
            PaymentStatus.REQUIRES_ACTION,
        ),
        (fx.payment_intent(status="canceled", latest_charge=None), PaymentStatus.CANCELED),
        (
            fx.payment_intent(
                status="requires_payment_method",
                latest_charge=None,
                payment_method_types=["card", "us_bank_account"],
            ),
            PaymentStatus.REQUIRES_ACTION,
        ),
    ],
)
def test_payment_statuses_are_our_words(
    stripe: tuple[StripeProvider, StubHttp], intent: dict[str, Any], status: PaymentStatus
) -> None:
    provider, http = stripe
    http.on("get /v1/payment_intents/pi_FAKE001", intent)
    state = provider.fetch_payment("pi_FAKE001")
    assert state.status is status
    assert state.failure_code is None


def test_a_payment_we_did_not_make_has_no_references(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider, http = stripe
    http.on("get /v1/payment_intents/pi_FAKE001", fx.payment_intent(metadata=None))
    state = provider.fetch_payment("pi_FAKE001")
    assert (state.reference, state.attempt_reference) == (None, None)


@pytest.mark.parametrize(
    "intent",
    [
        fx.payment_intent(currency="eur"),
        fx.payment_intent(amount=-5),
        fx.payment_intent(amount=True),
        fx.payment_intent(object="charge"),
        fx.payment_intent(metadata={"giving_attempt": 5}),
        fx.payment_intent(created="today"),
        fx.payment_intent(latest_charge=fx.card_charge(payment_method_details="card")),
    ],
)
def test_a_payment_in_a_shape_we_do_not_know_is_refused(
    stripe: tuple[StripeProvider, StubHttp], intent: dict[str, Any]
) -> None:
    provider, http = stripe
    http.on("get /v1/payment_intents/pi_FAKE001", intent)
    with pytest.raises(ObjectGone, match="shape"):  # asking again gives the same
        provider.fetch_payment("pi_FAKE001")


@pytest.mark.parametrize(
    ("body", "status", "raised"),
    [
        (Disconnect, 200, ProviderUnavailable),
        (error(429, "rate_limit_error"), 429, ProviderUnavailable),
        (error(404, "invalid_request_error", "resource_missing"), 404, ObjectGone),
        (error(400, "invalid_request_error", "parameter_invalid"), 400, ProviderError),
        (error(500, "api_error"), 500, ProviderError),
    ],
)
def test_a_read_that_fails_moves_nothing_and_says_so(
    stripe: tuple[StripeProvider, StubHttp], body: Any, status: int, raised: type[Exception]
) -> None:
    provider, http = stripe
    http.on("get /v1/payment_intents/pi_FAKE001", body, status)
    with pytest.raises(raised):
        provider.fetch_payment("pi_FAKE001")


# --- Finding a payment by its attempt (D32) ----------------------------------------------------

LIST = "get /v1/payment_intents"
SEARCH = "get /v1/payment_intents/search"


def mine(**more: Any) -> dict[str, Any]:
    return fx.payment_intent(latest_charge="ch_FAKE001", **more)


def test_with_the_customer_known_the_complete_list_is_read(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider, http = stripe
    other = mine(id="pi_FAKE007", metadata={"giving_attempt": "attempt-0"})
    http.on(LIST, fx.listing([other], has_more=True))
    http.on(LIST, fx.listing([mine()]))
    http.on("get /v1/payment_intents/pi_FAKE001", fx.payment_intent())
    after = NOW - timedelta(minutes=1)
    lookup = provider.find_payment_for_attempt(
        "attempt-1", customer_ref="cus_FAKE001", created_after=after
    )
    assert lookup.result is LookupResult.FOUND
    assert lookup.payment is not None
    assert lookup.payment.fee_cents == 175
    first, second = [s.params for s in http.sent if s.path == "/v1/payment_intents"]
    assert first == {
        "customer": "cus_FAKE001",
        "created[gte]": str(int(after.timestamp())),
        "limit": "100",
    }
    assert second["starting_after"] == "pi_FAKE007"


def test_a_complete_list_without_it_is_not_found(stripe: tuple[StripeProvider, StubHttp]) -> None:
    provider, http = stripe
    http.on(LIST, fx.listing([mine(metadata={"giving_attempt": "attempt-0"})]))
    lookup = provider.find_payment_for_attempt(
        "attempt-1", customer_ref="cus_FAKE001", created_after=NOW
    )
    assert lookup.result is LookupResult.NOT_FOUND


def test_without_the_customer_stripe_search_is_used(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider, http = stripe
    attempt = "3f1c2b9e-0d4a-4c51-9a7e-2f3b4c5d6e7f"
    http.on(SEARCH, fx.search([], next_page="page_FAKE2"))
    http.on(SEARCH, fx.search([mine(metadata={"giving_attempt": attempt})]))
    http.on(
        "get /v1/payment_intents/pi_FAKE001",
        fx.payment_intent(metadata={"giving_attempt": attempt}),
    )
    lookup = provider.find_payment_for_attempt(attempt, customer_ref=None, created_after=NOW)
    assert lookup.result is LookupResult.FOUND
    first, second = [s.params for s in http.sent if s.path == "/v1/payment_intents/search"]
    since = int(NOW.timestamp())
    assert first == {
        "query": f"metadata['giving_attempt']:'{attempt}' AND created>={since}",
        "limit": "100",
    }
    assert second["page"] == "page_FAKE2"


def test_an_empty_search_is_not_found(stripe: tuple[StripeProvider, StubHttp]) -> None:
    provider, http = stripe
    http.on(SEARCH, fx.search([]))
    lookup = provider.find_payment_for_attempt("attempt-1", customer_ref=None, created_after=NOW)
    assert lookup.result is LookupResult.NOT_FOUND


@pytest.mark.parametrize(
    "script",
    [
        [(SEARCH, Disconnect, 200)],
        [(SEARCH, error(500, "api_error"), 500)],
        [(SEARCH, fx.search([], next_page="p2")), (SEARCH, error(429, "rate_limit_error"), 429)],
        [(SEARCH, fx.search([mine(), mine(id="pi_FAKE002")]))],  # two payments for one attempt
        [(SEARCH, {"object": "search_result", "data": "nope", "has_more": False})],
        [(SEARCH, fx.search([mine()])), ("get /v1/payment_intents/pi_FAKE001", Disconnect, 200)],
    ],
)
def test_any_doubt_is_cannot_tell(
    stripe: tuple[StripeProvider, StubHttp], script: list[tuple[Any, ...]]
) -> None:
    provider, http = stripe
    for route, body, *status in script:
        http.on(route, body, *status)
    lookup = provider.find_payment_for_attempt("attempt-1", customer_ref=None, created_after=NOW)
    assert lookup.result is LookupResult.CANNOT_TELL
    assert lookup.payment is None


def test_a_search_term_cannot_be_injected(stripe: tuple[StripeProvider, StubHttp]) -> None:
    provider, http = stripe
    lookup = provider.find_payment_for_attempt(
        "x' OR status:'succeeded", customer_ref=None, created_after=NOW
    )
    assert lookup.result is LookupResult.CANNOT_TELL
    assert http.sent == []


def test_a_list_that_never_ends_is_cannot_tell(
    stripe: tuple[StripeProvider, StubHttp], monkeypatch: pytest.MonkeyPatch
) -> None:
    provider, http = stripe
    monkeypatch.setattr("giving.providers.stripe_provider.MAX_PAGES", 2)
    for n in range(2):
        http.on(LIST, fx.listing([mine(id=f"pi_FAKE10{n}", metadata={})], has_more=True))
        http.on(SEARCH, fx.search([], next_page=f"p{n}"))
    assert (
        provider.find_payment_for_attempt("a", customer_ref="cus_FAKE001", created_after=NOW).result
        is LookupResult.CANNOT_TELL
    )
    assert (
        provider.find_payment_for_attempt("a", customer_ref=None, created_after=NOW).result
        is LookupResult.CANNOT_TELL
    )


# --- Webhooks ----------------------------------------------------------------------------------


def signed(
    clock: FakeClock, event: dict[str, Any], secret: str = SECRET
) -> tuple[bytes, dict[str, str]]:
    raw = json.dumps(event).encode()
    return raw, signature.sign(raw, secret, at=clock.now())


def test_a_signed_event_is_verified_on_the_raw_body(
    stripe: tuple[StripeProvider, StubHttp], clock: FakeClock
) -> None:
    provider, http = stripe
    raw, headers = signed(clock, fx.event("payment_intent.succeeded", fx.payment_intent()))
    event = provider.verify_webhook(raw, headers)
    assert (event.object_kind, event.object_ref) == (ProviderObjectKind.PAYMENT, "pi_FAKE001")
    assert http.sent == []  # verifying never calls Stripe


@pytest.mark.parametrize("case", ["wrong_secret", "stale", "tampered", "unsigned", "live_event"])
def test_a_bad_event_is_refused(
    stripe: tuple[StripeProvider, StubHttp], clock: FakeClock, case: str
) -> None:
    provider, _ = stripe
    event = fx.event("payout.paid", fx.payout(), livemode=case == "live_event")
    raw, headers = signed(clock, event, "whsec_FAKE002" if case == "wrong_secret" else SECRET)
    if case == "stale":
        clock.advance(timedelta(minutes=6))
    if case == "tampered":
        raw = raw.replace(b"po_FAKE001", b"po_FAKE002")
    if case == "unsigned":
        headers = {}
    with pytest.raises(WebhookRejected):
        provider.verify_webhook(raw, headers)


def test_a_live_key_is_refused_and_a_test_account_refuses_live_events(clock: FakeClock) -> None:
    """Fix B item 2: no ``StripeProvider`` is ever built on a live key (defence in depth
    behind the accounts API and the factory), and a test account takes no live event."""
    with pytest.raises(LiveKeyRefused, match="Gate A"):
        make_provider(clock, key=LIVE_KEY)
    with pytest.raises(LiveKeyRefused):
        make_provider(clock, key="sk_live_FAKE001")
    provider, _ = make_provider(clock)
    assert repr(provider) == "StripeProvider(mode=test, key=<hidden>, webhook_secret=<hidden>)"
    raw, headers = signed(clock, fx.event("payout.paid", fx.payout(), livemode=True))
    with pytest.raises(WebhookRejected, match="mode"):
        provider.verify_webhook(raw, headers)


def test_an_account_without_a_secret_refuses_every_event(clock: FakeClock) -> None:
    provider, _ = make_provider(clock, secret=None)
    raw, headers = signed(clock, fx.event("payout.paid", fx.payout()))
    with pytest.raises(WebhookRejected):
        provider.verify_webhook(raw, headers)


def event_about(kind: ProviderObjectKind, ref: str) -> ProviderEvent:
    return ProviderEvent("evt_FAKE001", "x.y", kind, ref, False, NOW)


@pytest.mark.parametrize(
    ("kind", "ref", "route", "answer"),
    [
        (
            ProviderObjectKind.CHECKOUT,
            "cs_FAKE1",
            "get /v1/checkout/sessions/cs_FAKE1",
            fx.checkout_session(),
        ),
        (
            ProviderObjectKind.PAYMENT,
            "pi_FAKE001",
            "get /v1/payment_intents/pi_FAKE001",
            fx.payment_intent(),
        ),
        (
            ProviderObjectKind.PAYMENT_METHOD,
            "pm_FAKE001",
            "get /v1/payment_methods/pm_FAKE001",
            fx.card_payment_method(),
        ),
        (
            ProviderObjectKind.PAYMENT_METHOD,
            "pm_FAKE002",
            "get /v1/payment_methods/pm_FAKE002",
            fx.bank_payment_method(),
        ),
        (ProviderObjectKind.REFUND, "re_FAKE001", "get /v1/refunds/re_FAKE001", fx.refund()),
        (ProviderObjectKind.DISPUTE, "du_FAKE001", "get /v1/disputes/du_FAKE001", fx.dispute()),
        (ProviderObjectKind.PAYOUT, "po_FAKE001", "get /v1/payouts/po_FAKE001", fx.payout()),
    ],
)
def test_the_object_of_an_event_is_fetched_afresh(
    stripe: tuple[StripeProvider, StubHttp],
    kind: ProviderObjectKind,
    ref: str,
    route: str,
    answer: dict[str, Any],
) -> None:
    provider, http = stripe
    http.on(route, answer)
    found = provider.fetch_event_object(event_about(kind, ref))
    assert (found.kind, found.ref) == (kind, ref)
    assert len(http.sent) == 1
    assert fx.NAME not in everything_in(found)
    assert fx.EMAIL not in everything_in(found)


def test_an_event_about_nothing_we_follow_fetches_nothing(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider, http = stripe
    found = provider.fetch_event_object(event_about(ProviderObjectKind.OTHER, "cus_FAKE001"))
    assert (found.kind, found.payment) == (ProviderObjectKind.OTHER, None)
    assert http.sent == []


def test_payment_methods_are_read_without_names(stripe: tuple[StripeProvider, StubHttp]) -> None:
    provider, http = stripe
    http.on("get /v1/payment_methods/pm_FAKE001", fx.card_payment_method())
    http.on("get /v1/payment_methods/pm_FAKE002", fx.bank_payment_method(customer=None))
    card = provider.fetch_event_object(
        event_about(ProviderObjectKind.PAYMENT_METHOD, "pm_FAKE001")
    ).payment_method
    bank = provider.fetch_event_object(
        event_about(ProviderObjectKind.PAYMENT_METHOD, "pm_FAKE002")
    ).payment_method
    assert card is not None
    assert bank is not None
    assert (card.kind, card.card_brand, card.last4, card.funding, card.usable) == (
        MethodKind.CARD,
        CardBrand.MASTERCARD,
        "4444",
        Funding.CREDIT,
        True,
    )
    assert (bank.kind, bank.bank_name, bank.last4, bank.funding, bank.usable) == (
        MethodKind.BANK,
        "FAKE TEST BANK",
        "6789",
        Funding.UNKNOWN,
        False,
    )
    assert "FAKE TEST BANK" not in repr(bank)  # sealed-only, hidden from repr


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("needs_response", DisputeStatus.OPEN),
        ("under_review", DisputeStatus.OPEN),
        ("won", DisputeStatus.WON),
        ("warning_closed", DisputeStatus.WON),
        ("lost", DisputeStatus.LOST),
    ],
)
def test_dispute_statuses(
    stripe: tuple[StripeProvider, StubHttp], status: str, expected: DisputeStatus
) -> None:
    provider, http = stripe
    http.on("get /v1/disputes/du_FAKE001", fx.dispute(status=status))
    dispute = provider.fetch_event_object(
        event_about(ProviderObjectKind.DISPUTE, "du_FAKE001")
    ).dispute
    assert dispute is not None
    assert dispute.status is expected
    assert dispute.amount_cents == 5000


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("pending", RefundStatus.PENDING),
        ("requires_action", RefundStatus.PENDING),
        ("failed", RefundStatus.FAILED),
        ("canceled", RefundStatus.CANCELED),
        ("succeeded", RefundStatus.SUCCEEDED),
    ],
)
def test_refund_statuses(
    stripe: tuple[StripeProvider, StubHttp], status: str, expected: RefundStatus
) -> None:
    provider, http = stripe
    http.on("get /v1/refunds/re_FAKE001", fx.refund(status=status))
    refund = provider.fetch_event_object(
        event_about(ProviderObjectKind.REFUND, "re_FAKE001")
    ).refund
    assert refund is not None
    assert refund.status is expected
    assert refund.payment_ref == "pi_FAKE001"


@pytest.mark.parametrize(
    ("kind", "route", "answer"),
    [
        (
            ProviderObjectKind.PAYMENT_METHOD,
            "get /v1/payment_methods/pm_FAKE001",
            fx.card_payment_method(type="sepa_debit"),
        ),
        (
            ProviderObjectKind.PAYMENT_METHOD,
            "get /v1/payment_methods/pm_FAKE001",
            fx.card_payment_method(object="card"),
        ),
        (
            ProviderObjectKind.PAYMENT_METHOD,
            "get /v1/payment_methods/pm_FAKE001",
            fx.card_payment_method(card=None),
        ),
        (ProviderObjectKind.REFUND, "get /v1/refunds/pm_FAKE001", fx.refund(status="odd")),
        (ProviderObjectKind.REFUND, "get /v1/refunds/pm_FAKE001", fx.refund(payment_intent=None)),
        (ProviderObjectKind.REFUND, "get /v1/refunds/pm_FAKE001", fx.refund(object="charge")),
        (
            ProviderObjectKind.DISPUTE,
            "get /v1/disputes/pm_FAKE001",
            fx.dispute(payment_intent=None),
        ),
        (ProviderObjectKind.DISPUTE, "get /v1/disputes/pm_FAKE001", fx.dispute(object="charge")),
        (ProviderObjectKind.PAYOUT, "get /v1/payouts/pm_FAKE001", fx.payout(status="odd")),
        (ProviderObjectKind.PAYOUT, "get /v1/payouts/pm_FAKE001", fx.payout(object="charge")),
        (ProviderObjectKind.PAYOUT, "get /v1/payouts/pm_FAKE001", fx.payout(currency="cad")),
    ],
)
def test_objects_in_shapes_we_do_not_know_are_refused(
    stripe: tuple[StripeProvider, StubHttp],
    kind: ProviderObjectKind,
    route: str,
    answer: dict[str, Any],
) -> None:
    provider, http = stripe
    http.on(route, answer)
    with pytest.raises(ProviderError):
        provider.fetch_event_object(event_about(kind, "pm_FAKE001"))


def stripe_event(n: int) -> dict[str, Any]:
    return fx.event("payment_intent.succeeded", {"id": f"pi_FAKE{n:03d}"}, id=f"evt_FAKE{n:03d}")


def test_events_after_the_cursor_come_oldest_first(stripe: tuple[StripeProvider, StubHttp]) -> None:
    provider, http = stripe
    # Stripe pages backwards from the cursor, each page newest first.
    http.on("get /v1/events", fx.listing([stripe_event(3), stripe_event(2)], has_more=True))
    http.on("get /v1/events", fx.listing([stripe_event(5), stripe_event(4)]))
    events = list(provider.list_events_since("evt_FAKE001"))
    assert [e.event_id for e in events] == [f"evt_FAKE{n:03d}" for n in (2, 3, 4, 5)]
    first, second = [s.params for s in http.sent]
    assert first == {"limit": "100", "ending_before": "evt_FAKE001"}
    assert second["ending_before"] == "evt_FAKE003"


def test_with_no_cursor_every_retained_event_comes_oldest_first(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider, http = stripe
    http.on("get /v1/events", fx.listing([stripe_event(3), stripe_event(2)], has_more=True))
    http.on("get /v1/events", fx.listing([stripe_event(1)]))
    events = list(provider.list_events_since(None))
    assert [e.event_id for e in events] == ["evt_FAKE001", "evt_FAKE002", "evt_FAKE003"]
    assert http.sent[1].params["starting_after"] == "evt_FAKE002"


def test_an_empty_page_ends_the_list(stripe: tuple[StripeProvider, StubHttp]) -> None:
    provider, http = stripe
    http.on("get /v1/events", fx.listing([], has_more=True))
    assert list(provider.list_events_since("evt_FAKE001")) == []
    http.on("get /v1/events", fx.listing([], has_more=True))
    assert list(provider.list_events_since(None)) == []


def test_an_endless_event_list_is_an_error(
    stripe: tuple[StripeProvider, StubHttp], monkeypatch: pytest.MonkeyPatch
) -> None:
    provider, http = stripe
    monkeypatch.setattr("giving.providers.stripe_provider.MAX_PAGES", 1)
    http.on("get /v1/events", fx.listing([stripe_event(2)], has_more=True))  # read at once
    http.on("get /v1/events", fx.listing([stripe_event(3)], has_more=True))  # then one more
    with pytest.raises(ProviderError, match="did not end"):
        list(provider.list_events_since("evt_FAKE001"))
    http.on("get /v1/events", fx.listing([stripe_event(2)], has_more=True))
    with pytest.raises(ProviderError, match="did not end"):
        list(provider.list_events_since(None))


def test_a_malformed_listed_event_is_an_error(stripe: tuple[StripeProvider, StubHttp]) -> None:
    provider, http = stripe
    http.on("get /v1/events", fx.listing([{"id": "evt_FAKE9", "object": "event"}]))
    with pytest.raises(ProviderError):
        list(provider.list_events_since("evt_FAKE001"))


# --- Payouts -----------------------------------------------------------------------------------


def test_payouts_since_a_day_come_oldest_first(stripe: tuple[StripeProvider, StubHttp]) -> None:
    provider, http = stripe
    later = fx.payout(id="po_FAKE002", amount=-300, status="in_transit", automatic=False)
    http.on("get /v1/payouts", fx.listing([later, fx.payout()]))
    payouts = list(provider.list_payouts(date(2025, 12, 1)))
    assert [p.payout_ref for p in payouts] == ["po_FAKE001", "po_FAKE002"]
    assert payouts[0].arrival_date == date(2025, 12, 4)
    assert (payouts[0].status, payouts[0].amount_cents, payouts[0].automatic) == (
        PayoutStatus.PAID,
        4825,
        True,
    )
    assert (payouts[1].status, payouts[1].amount_cents) == (PayoutStatus.IN_TRANSIT, -300)
    since = int(datetime(2025, 12, 1, tzinfo=UTC).timestamp())
    assert http.last("get /v1/payouts").params == {"arrival_date[gte]": str(since), "limit": "100"}


def line(category: str, amount: int, fee: int, source: Any, n: int = 1) -> dict[str, Any]:
    return fx.balance_transaction(
        id=f"txn_FAKE{n:03d}",
        amount=amount,
        fee=fee,
        net=amount - fee,
        reporting_category=category,
        source=source,
    )


def test_payout_lines_name_their_payment(stripe: tuple[StripeProvider, StubHttp]) -> None:
    provider, http = stripe
    rows = [
        line("charge", 5000, 175, fx.card_charge(), 1),
        line("charge", 2000, 0, fx.card_charge(id="ch_FAKE003", payment_intent="pi_FAKE003"), 2),
        line("refund", -2000, 0, fx.refund(), 3),
        line("refund_failure", 2000, 0, fx.refund(status="failed"), 4),
        line("dispute", -5000, 1500, fx.dispute(), 5),
        line("dispute_reversal", 5000, 0, fx.dispute(status="won"), 6),
        line("charge_failure", -5000, 0, fx.bank_charge(), 7),
        line("fee", -500, 0, None, 8),
        line("other_adjustment", -10, 0, "adj_FAKE1", 9),
        line("payout", -4325, 0, fx.payout(), 10),
        line("tax", -1, 0, None, 11),
        line("charge", 1000, 59, {"id": "pi_FAKE004", "object": "payment_intent"}, 12),
    ]
    http.on("get /v1/balance_transactions", fx.listing(rows))
    lines = list(provider.list_payout_lines("po_FAKE001"))
    assert http.last("get /v1/balance_transactions").params == {
        "payout": "po_FAKE001",
        "expand[0]": "data.source",
        "limit": "100",
    }
    c = PayoutLineCategory
    assert [(ln.category, ln.payment_ref) for ln in lines] == [
        (c.CHARGE, "pi_FAKE001"),
        (c.CHARGE, "pi_FAKE003"),
        (c.REFUND, "pi_FAKE001"),
        (c.REFUND_FAILURE, "pi_FAKE001"),
        (c.DISPUTE, "pi_FAKE001"),
        (c.DISPUTE_REVERSAL, "pi_FAKE001"),
        (c.RETURN, "pi_FAKE002"),
        (c.FEE, None),
        (c.ADJUSTMENT, None),
        (c.PAYOUT, None),
        (c.OTHER, None),
        (c.CHARGE, "pi_FAKE004"),
    ]
    assert all(ln.payout_ref == "po_FAKE001" for ln in lines)
    assert [ln.fee_billed_separately for ln in lines[:3]] == [False, True, False]
    assert (lines[4].gross_cents, lines[4].fee_cents, lines[4].net_cents) == (-5000, 1500, -6500)
    assert lines[0].source_ref == "ch_FAKE001"
    assert lines[8].source_ref == "adj_FAKE1"


def test_a_payout_line_that_does_not_add_up_is_refused(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider, http = stripe
    bad = {**line("charge", 5000, 175, None), "net": 5000}
    http.on("get /v1/balance_transactions", fx.listing([bad]))
    with pytest.raises(ProviderError):
        list(provider.list_payout_lines("po_FAKE001"))


@pytest.mark.parametrize("row", [fx.payout(), {**line("charge", 1, 0, None), "currency": "eur"}])
def test_a_payout_line_of_another_kind_or_currency_is_refused(
    stripe: tuple[StripeProvider, StubHttp], row: dict[str, Any]
) -> None:
    provider, http = stripe
    http.on("get /v1/balance_transactions", fx.listing([row]))
    with pytest.raises(ProviderError):
        list(provider.list_payout_lines("po_FAKE001"))


# --- Detaching ---------------------------------------------------------------------------------


def test_detaching_a_method(stripe: tuple[StripeProvider, StubHttp]) -> None:
    provider, http = stripe
    http.on("post /v1/payment_methods/pm_FAKE001/detach", fx.card_payment_method(customer=None))
    provider.detach_payment_method("pm_FAKE001")
    assert [s.path for s in http.sent] == ["/v1/payment_methods/pm_FAKE001/detach"]


def test_detaching_an_already_detached_method_is_not_an_error(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider, http = stripe
    http.on("post /v1/payment_methods/pm_FAKE001/detach", error(400, "invalid_request_error"), 400)
    http.on("get /v1/payment_methods/pm_FAKE001", fx.card_payment_method(customer=None))
    provider.detach_payment_method("pm_FAKE001")


def test_a_refused_detach_of_an_attached_method_is_an_error(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider, http = stripe
    http.on("post /v1/payment_methods/pm_FAKE001/detach", error(400, "invalid_request_error"), 400)
    http.on("get /v1/payment_methods/pm_FAKE001", fx.card_payment_method())
    with pytest.raises(ProviderError, match="detach"):
        provider.detach_payment_method("pm_FAKE001")


def test_a_detach_without_an_answer_is_unavailable(stripe: tuple[StripeProvider, StubHttp]) -> None:
    provider, http = stripe
    http.on("post /v1/payment_methods/pm_FAKE001/detach", Disconnect)
    with pytest.raises(ProviderUnavailable):
        provider.detach_payment_method("pm_FAKE001")


# --- The library layer -------------------------------------------------------------------------


def test_the_kind_of_a_charge_without_details_comes_from_the_payment(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider, http = stripe
    charge = fx.card_charge(payment_method_details=None)
    http.on("get /v1/payment_intents/pi_FAKE001", fx.payment_intent(latest_charge=charge))
    state = provider.fetch_payment("pi_FAKE001")
    assert state.method_kind is MethodKind.CARD
    assert state.card_brand is None  # no details, no brand


def test_an_error_of_a_kind_the_library_adds_later_is_other_and_quotes_nothing() -> None:
    import stripe as library

    from giving.providers.stripe_api import FailureKind, failure_from

    failure = failure_from(library.QuotaExceededError("FAKE secret detail", None, 400, None))
    assert failure.kind is FailureKind.OTHER
    assert "FAKE secret detail" not in str(failure)
    weird = failure_from(library.CardError("m", None, None, None, 402, {"error": "flat"}))
    assert (weird.kind, weird.code, weird.payment_intent) == (FailureKind.CARD, None, None)


def test_a_payment_method_is_read_on_its_own(stripe: tuple[StripeProvider, StubHttp]) -> None:
    """``PaymentProvider.fetch_payment_method`` (contract-gaps 12): no made-up event needed."""
    provider, http = stripe
    http.on("get /v1/payment_methods/pm_FAKE001", fx.card_payment_method())
    state = provider.fetch_payment_method("pm_FAKE001")
    assert (state.payment_method_ref, state.kind) == ("pm_FAKE001", MethodKind.CARD)


def test_a_givers_customer_is_made_with_our_reference_only_and_their_key(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    """Decision 5: one customer per giver, made before any page, no name, no email."""
    provider, http = stripe
    http.on("post /v1/customers", {"id": "cus_FAKE010", "object": "customer"})
    made = provider.create_customer(reference="giver-1", idempotency_key="giver-1-customer")
    sent = http.last("post /v1/customers")
    assert made == "cus_FAKE010"
    assert sent.params == {"metadata[giving_reference]": "giver-1"}
    assert sent.headers["Idempotency-Key"] == "giver-1-customer"


def test_a_customer_answer_without_an_id_is_refused(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider, http = stripe
    http.on("post /v1/customers", {"object": "customer"})
    with pytest.raises(ProviderError):
        provider.create_customer(reference="giver-1", idempotency_key="giver-1-customer")


# --- cancel_payment (lead decision after I1-ops) -------------------------------------------------


def test_a_failed_payment_is_canceled_through_the_one_door(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider, http = stripe
    http.on("post /v1/payment_intents/pi_FAKE001/cancel", fx.payment_intent(status="canceled"))
    state = provider.cancel_payment("pi_FAKE001")
    assert state.status is PaymentStatus.CANCELED
    sent = http.last("post /v1/payment_intents/pi_FAKE001/cancel")
    assert sent.params == {"expand[0]": "latest_charge.balance_transaction"}
    assert sent.headers["Idempotency-Key"] == "cancel-pi_FAKE001"
    assert [s.path for s in http.sent] == ["/v1/payment_intents/pi_FAKE001/cancel"]


def test_a_payment_stripe_will_not_cancel_is_read_back_as_it_is(
    stripe: tuple[StripeProvider, StubHttp],
) -> None:
    provider, http = stripe
    http.on(
        "post /v1/payment_intents/pi_FAKE001/cancel",
        error(400, "invalid_request_error", "payment_intent_unexpected_state"),
        400,
    )
    http.on("get /v1/payment_intents/pi_FAKE001", fx.payment_intent())
    assert provider.cancel_payment("pi_FAKE001").status is PaymentStatus.SUCCEEDED


@pytest.mark.parametrize(
    ("body", "status"),
    [(error(404, "invalid_request_error", "resource_missing"), 404),
     (error(500, "api_error"), 500)],
)  # fmt: skip
def test_a_cancel_without_a_clear_answer_is_an_error(
    stripe: tuple[StripeProvider, StubHttp], body: Any, status: int
) -> None:
    provider, http = stripe
    http.on("post /v1/payment_intents/pi_FAKE001/cancel", body, status)
    with pytest.raises(ProviderError):
        provider.cancel_payment("pi_FAKE001")
    assert [s.path for s in http.sent] == ["/v1/payment_intents/pi_FAKE001/cancel"]
