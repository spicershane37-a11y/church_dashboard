# SPDX-License-Identifier: AGPL-3.0-or-later
"""Stripe objects written by hand from Stripe's API reference (no network, no recordings).

Shapes follow the reference pages for Checkout Session, PaymentIntent, Charge,
PaymentMethod, SetupIntent, Refund, Dispute, Payout, BalanceTransaction, Event and the list
and search envelopes. Each carries the fields our code reads plus some it must ignore,
including a giver's name and email (always the obvious fakes), so tests can prove nothing
personal is copied out. Every value is fake: ids say ``FAKE``, keys are ``rk_test_FAKE``,
emails end in ``example.test``. ``test_providers_stripe_fields.py`` guards that no fixture
holds anything that looks like a live secret.

**Every shape here is an assumption until the live-sandbox pass** (``providers.md``).
"""

from __future__ import annotations

from typing import Any

NAME = "Test Giver 001"
EMAIL = "giver001@example.test"
CREATED = 1_764_590_400  # 2025-12-01 12:00 UTC

type Obj = dict[str, Any]


def billing() -> Obj:
    return {
        "name": NAME,
        "email": EMAIL,
        "phone": "555-0100",
        "address": {"line1": "1 Test Street", "city": "Testville", "postal_code": "00000"},
    }


def balance_transaction(fee: int = 175, amount: int = 5000, **more: Any) -> Obj:
    return {
        "id": "txn_FAKE001",
        "object": "balance_transaction",
        "amount": amount,
        "fee": fee,
        "net": amount - fee,
        "currency": "usd",
        "created": CREATED,
        "reporting_category": "charge",
        "type": "charge",
        "status": "available",
        **more,
    }


def card_charge(**more: Any) -> Obj:
    return {
        "id": "ch_FAKE001",
        "object": "charge",
        "amount": 5000,
        "currency": "usd",
        "status": "succeeded",
        "paid": True,
        "created": CREATED + 2,
        "payment_intent": "pi_FAKE001",
        "billing_details": billing(),
        "receipt_email": EMAIL,
        "balance_transaction": balance_transaction(),
        "failure_code": None,
        "failure_balance_transaction": None,
        "payment_method_details": {
            "type": "card",
            "card": {
                "brand": "visa",
                "country": "US",
                "funding": "debit",
                "last4": "4242",
                "exp_month": 12,
                "exp_year": 2030,
            },
        },
        **more,
    }


def bank_charge(**more: Any) -> Obj:
    return {
        **card_charge(),
        "id": "ch_FAKE002",
        "payment_intent": "pi_FAKE002",
        "payment_method_details": {
            "type": "us_bank_account",
            "us_bank_account": {
                "bank_name": "FAKE TEST BANK",
                "last4": "6789",
                "account_holder_type": "individual",
                "mandate": "mandate_FAKE001",
            },
        },
        "balance_transaction": balance_transaction(fee=40),
        **more,
    }


def payment_intent(**more: Any) -> Obj:
    return {
        "id": "pi_FAKE001",
        "object": "payment_intent",
        "amount": 5000,
        "amount_received": 5000,
        "currency": "usd",
        "status": "succeeded",
        "created": CREATED,
        "customer": "cus_FAKE001",
        "payment_method": "pm_FAKE001",
        "payment_method_types": ["card"],
        "description": "Gift FAKE",
        "receipt_email": EMAIL,
        "metadata": {"giving_reference": "gift-1", "giving_attempt": "attempt-1"},
        "last_payment_error": None,
        "latest_charge": card_charge(),
        "livemode": False,
        **more,
    }


def bank_payment_intent(**more: Any) -> Obj:
    return {
        **payment_intent(),
        "id": "pi_FAKE002",
        "payment_method": "pm_FAKE002",
        "payment_method_types": ["us_bank_account"],
        "latest_charge": bank_charge(),
        **more,
    }


def card_payment_method(**more: Any) -> Obj:
    return {
        "id": "pm_FAKE001",
        "object": "payment_method",
        "type": "card",
        "customer": "cus_FAKE001",
        "billing_details": billing(),
        "card": {"brand": "mastercard", "last4": "4444", "funding": "credit", "country": "US"},
        "created": CREATED,
        "livemode": False,
        **more,
    }


def bank_payment_method(**more: Any) -> Obj:
    return {
        "id": "pm_FAKE002",
        "object": "payment_method",
        "type": "us_bank_account",
        "customer": "cus_FAKE001",
        "billing_details": billing(),
        "us_bank_account": {
            "bank_name": "FAKE TEST BANK",
            "last4": "6789",
            "account_holder_type": "individual",
            "account_type": "checking",
            "routing_number": "110000000",
            "financial_connections_account": "fca_FAKE001",
            "status_details": None,
        },
        "created": CREATED,
        "livemode": False,
        **more,
    }


def checkout_session(**more: Any) -> Obj:
    return {
        "id": "cs_test_FAKE001",
        "object": "checkout.session",
        "mode": "payment",
        "status": "complete",
        "payment_status": "paid",
        "client_reference_id": "gift-1",
        "metadata": {"giving_reference": "gift-1", "giving_attempt": "attempt-1"},
        "amount_total": 5000,
        "currency": "usd",
        "customer": "cus_FAKE001",
        "customer_details": {"name": NAME, "email": EMAIL, "phone": None},
        "customer_email": None,
        "payment_intent": {
            **payment_intent(),
            "payment_method": card_payment_method(),
        },
        "setup_intent": None,
        "url": None,
        "expires_at": CREATED + 86_400,
        "created": CREATED,
        "livemode": False,
        **more,
    }


def setup_session(**more: Any) -> Obj:
    return {
        **checkout_session(),
        "mode": "setup",
        "payment_status": "no_payment_required",
        "amount_total": None,
        "currency": None,
        "client_reference_id": "schedule-1",
        "payment_intent": None,
        "setup_intent": {
            "id": "seti_FAKE001",
            "object": "setup_intent",
            "status": "succeeded",
            "customer": "cus_FAKE001",
            "payment_method": bank_payment_method(),
            "mandate": "mandate_FAKE001",
        },
        **more,
    }


def open_session(**more: Any) -> Obj:
    return {
        **checkout_session(),
        "status": "open",
        "payment_status": "unpaid",
        "payment_intent": None,
        "customer": None,
        "customer_details": None,
        "url": "https://checkout.stripe.com/c/pay/cs_test_FAKE001",
        **more,
    }


def refund(**more: Any) -> Obj:
    return {
        "id": "re_FAKE001",
        "object": "refund",
        "amount": 2000,
        "currency": "usd",
        "status": "succeeded",
        "payment_intent": "pi_FAKE001",
        "charge": "ch_FAKE001",
        "created": CREATED,
        "reason": "requested_by_customer",
        **more,
    }


def dispute(**more: Any) -> Obj:
    return {
        "id": "du_FAKE001",
        "object": "dispute",
        "amount": 5000,
        "currency": "usd",
        "status": "needs_response",
        "payment_intent": "pi_FAKE001",
        "charge": "ch_FAKE001",
        "created": CREATED,
        "reason": "fraudulent",
        "evidence": {"customer_name": NAME, "customer_email_address": EMAIL},
        **more,
    }


def payout(**more: Any) -> Obj:
    return {
        "id": "po_FAKE001",
        "object": "payout",
        "amount": 4825,
        "currency": "usd",
        "arrival_date": 1_764_806_400,  # 2025-12-04 00:00 UTC
        "status": "paid",
        "automatic": True,
        "created": CREATED,
        "method": "standard",
        "type": "bank_account",
        "destination": "ba_FAKE001",
        **more,
    }


def event(event_type: str, data_object: Obj, **more: Any) -> Obj:
    return {
        "id": "evt_FAKE001",
        "object": "event",
        "api_version": "2026-11-18.endive",
        "type": event_type,
        "created": CREATED,
        "livemode": False,
        "pending_webhooks": 1,
        "request": {"id": None, "idempotency_key": None},
        "data": {"object": data_object},
        **more,
    }


def listing(items: list[Obj], *, has_more: bool = False, url: str = "/v1/x") -> Obj:
    return {"object": "list", "data": items, "has_more": has_more, "url": url}


def search(items: list[Obj], *, next_page: str | None = None) -> Obj:
    return {
        "object": "search_result",
        "data": items,
        "has_more": next_page is not None,
        "next_page": next_page,
        "url": "/v1/payment_intents/search",
    }


def card_error(decline_code: str, *, intent: Obj | None = None, code: str = "card_declined") -> Obj:
    return {
        "error": {
            "type": "card_error",
            "code": code,
            "decline_code": decline_code,
            "message": "Your card was declined.",
            "payment_intent": intent
            or payment_intent(
                status="requires_payment_method",
                last_payment_error={"code": code, "decline_code": decline_code},
            ),
        }
    }


ALL_FIXTURES: tuple[Obj, ...] = (
    balance_transaction(),
    card_charge(),
    bank_charge(),
    payment_intent(),
    bank_payment_intent(),
    card_payment_method(),
    bank_payment_method(),
    checkout_session(),
    setup_session(),
    open_session(),
    refund(),
    dispute(),
    payout(),
    event("payment_intent.succeeded", {"id": "pi_FAKE001", "object": "payment_intent"}),
    card_error("insufficient_funds"),
)
