# SPDX-License-Identifier: AGPL-3.0-or-later
"""Stripe's JSON objects turned into the contract's types (``contracts.provider``).

Each function reads only the fields it names, so a giver's name, email, address or phone
(``billing_details``, ``customer_details``, ``receipt_email`` ...) is never copied out of a
Stripe object: there is nowhere for it to go. ``tests/unit/providers`` feeds fixtures that
carry such fields and checks that none of them comes out.

Every assumption about Stripe's shapes is listed in ``docs/build-notes/providers.md`` for the
live-sandbox pass; the field names are checked against the pinned library's own type
definitions by ``test_providers_stripe_fields.py``.
"""

from __future__ import annotations

from datetime import UTC
from typing import Final

from giving.contracts.provider import (
    CardBrand,
    CheckoutMode,
    CheckoutResult,
    CheckoutStatus,
    DisputeState,
    DisputeStatus,
    FailureCode,
    Funding,
    MethodKind,
    PaymentMethodState,
    PaymentState,
    PaymentStatus,
    PayoutLine,
    PayoutLineCategory,
    PayoutStatus,
    PayoutSummary,
    RefundState,
    RefundStatus,
)
from giving.core.money import Cents, SignedCents
from giving.providers import _json as j

REFERENCE_KEY: Final = "giving_reference"
ATTEMPT_KEY: Final = "giving_attempt"

STRIPE_METHOD_TYPES: Final = {MethodKind.CARD: "card", MethodKind.BANK: "us_bank_account"}
_METHOD_KINDS: Final = {value: kind for kind, value in STRIPE_METHOD_TYPES.items()}

# Card decline codes and error codes (Stripe "Decline codes" and "Error codes" pages).
_CARD_CODES: Final = {
    "insufficient_funds": FailureCode.INSUFFICIENT_FUNDS,
    "generic_decline": FailureCode.GENERIC_DECLINE,
    "card_declined": FailureCode.GENERIC_DECLINE,
    "do_not_honor": FailureCode.DO_NOT_HONOR,
    "try_again_later": FailureCode.TRY_AGAIN_LATER,
    "processing_error": FailureCode.PROCESSING_ERROR,
    "expired_card": FailureCode.EXPIRED_CARD,
    "incorrect_number": FailureCode.INCORRECT_DETAILS,
    "invalid_number": FailureCode.INCORRECT_DETAILS,
    "incorrect_cvc": FailureCode.INCORRECT_DETAILS,
    "invalid_cvc": FailureCode.INCORRECT_DETAILS,
    "incorrect_zip": FailureCode.INCORRECT_DETAILS,
    "invalid_expiry_month": FailureCode.INCORRECT_DETAILS,
    "invalid_expiry_year": FailureCode.INCORRECT_DETAILS,
    "lost_card": FailureCode.LOST_OR_STOLEN,
    "stolen_card": FailureCode.LOST_OR_STOLEN,
    "pickup_card": FailureCode.LOST_OR_STOLEN,
    "fraudulent": FailureCode.FRAUD_SUSPECTED,
    "merchant_blacklist": FailureCode.FRAUD_SUSPECTED,
    "authentication_required": FailureCode.AUTHENTICATION_REQUIRED,
    "card_not_supported": FailureCode.CARD_NOT_SUPPORTED,
    "currency_not_supported": FailureCode.CARD_NOT_SUPPORTED,
}
# US bank debit failures: Stripe's ACH failure codes and the NACHA return codes behind them.
_BANK_CODES: Final = {
    "insufficient_funds": FailureCode.INSUFFICIENT_FUNDS,
    "R01": FailureCode.INSUFFICIENT_FUNDS,
    "R09": FailureCode.INSUFFICIENT_FUNDS,
    "account_closed": FailureCode.ACCOUNT_CLOSED,
    "R02": FailureCode.ACCOUNT_CLOSED,
    "no_account": FailureCode.NO_ACCOUNT,
    "R03": FailureCode.NO_ACCOUNT,
    "invalid_account_number": FailureCode.INVALID_ACCOUNT,
    "R04": FailureCode.INVALID_ACCOUNT,
    "debit_not_authorized": FailureCode.DEBIT_NOT_AUTHORIZED,
    "bank_account_restricted": FailureCode.DEBIT_NOT_AUTHORIZED,
    "R05": FailureCode.DEBIT_NOT_AUTHORIZED,
    "R10": FailureCode.DEBIT_NOT_AUTHORIZED,
    "R29": FailureCode.DEBIT_NOT_AUTHORIZED,
    "R07": FailureCode.AUTHORIZATION_REVOKED,
    "R08": FailureCode.PAYMENT_STOPPED,
    "account_frozen": FailureCode.ACCOUNT_FROZEN,
    "R16": FailureCode.ACCOUNT_FROZEN,
}

_BRANDS: Final = {brand.value: brand for brand in CardBrand if brand is not CardBrand.OTHER}
_FUNDING: Final = {"debit": Funding.DEBIT, "credit": Funding.CREDIT}

_REPORTING_CATEGORIES: Final = {
    "charge": PayoutLineCategory.CHARGE,
    "refund": PayoutLineCategory.REFUND,
    "refund_failure": PayoutLineCategory.REFUND,
    "dispute": PayoutLineCategory.DISPUTE,
    "dispute_reversal": PayoutLineCategory.DISPUTE_REVERSAL,
    "charge_failure": PayoutLineCategory.RETURN,
    "fee": PayoutLineCategory.FEE,
    "payout": PayoutLineCategory.PAYOUT,
    "payout_reversal": PayoutLineCategory.PAYOUT,
    "other_adjustment": PayoutLineCategory.ADJUSTMENT,
    "partial_capture_reversal": PayoutLineCategory.ADJUSTMENT,
}

_DISPUTE_STATUSES: Final = {
    "won": DisputeStatus.WON,
    "warning_closed": DisputeStatus.WON,  # an inquiry closed without a chargeback
    "lost": DisputeStatus.LOST,
}


def method_kind(stripe_type: str | None) -> MethodKind | None:
    return None if stripe_type is None else _METHOD_KINDS.get(stripe_type)


def card_brand(value: str | None) -> CardBrand | None:
    return None if value is None else _BRANDS.get(value, CardBrand.OTHER)


def funding(value: str | None) -> Funding:
    """Stripe's ``prepaid`` and ``unknown`` (and anything else) are ``unknown``."""
    return Funding.UNKNOWN if value is None else _FUNDING.get(value, Funding.UNKNOWN)


def card_failure(code: str | None, decline_code: str | None) -> FailureCode:
    for candidate in (decline_code, code):
        if candidate is not None and candidate in _CARD_CODES:
            return _CARD_CODES[candidate]
    return FailureCode.OTHER


def bank_failure(code: str | None) -> FailureCode:
    return FailureCode.OTHER if code is None else _BANK_CODES.get(code, FailureCode.OTHER)


def processor_code(code: str | None, decline_code: str | None) -> str | None:
    if code and decline_code:
        return f"{code}/{decline_code}"
    return code or decline_code


def _usd(data: j.Json) -> None:
    currency = data.get("currency")
    if currency is not None and currency != "usd":
        raise j.BadShape("only US dollars are supported")


def _cents(data: j.Json, key: str) -> Cents:
    value = j.integer(data, key)
    if value < 0:
        raise j.BadShape(f"{key} is negative")
    return Cents(value)


def _opt_cents(data: j.Json, key: str) -> Cents | None:
    return None if data.get(key) is None else _cents(data, key)


# --- Payments ------------------------------------------------------------------------------


def _charge_kind(charge: j.Json | None, intent: j.Json) -> MethodKind | None:
    if charge is not None:
        details = j.opt_obj(charge, "payment_method_details")
        if details is not None:
            return method_kind(j.opt_text(details, "type"))
    types = intent.get("payment_method_types")
    if isinstance(types, list) and len(types) == 1 and isinstance(types[0], str):
        return method_kind(types[0])
    return None


def _intent_status(intent: j.Json, charge: j.Json | None) -> PaymentStatus:
    status = j.text(intent, "status")
    if status == "succeeded":
        return PaymentStatus.SUCCEEDED
    if status == "processing":
        return PaymentStatus.PROCESSING
    if status == "canceled":
        return PaymentStatus.CANCELED
    if status == "requires_payment_method" and (
        intent.get("last_payment_error") is not None
        or (charge is not None and charge.get("status") == "failed")
    ):
        return PaymentStatus.FAILED
    # requires_payment_method (never tried), requires_confirmation, requires_action,
    # requires_capture: the giver (or a capture we never ask for) is needed.
    return PaymentStatus.REQUIRES_ACTION


def _failure(
    intent: j.Json, charge: j.Json | None, kind: MethodKind | None
) -> tuple[FailureCode | None, str | None]:
    error = j.opt_obj(intent, "last_payment_error")
    if error is not None:
        code, decline = j.opt_text(error, "code"), j.opt_text(error, "decline_code")
    elif charge is not None and charge.get("failure_code") is not None:
        code, decline = j.opt_text(charge, "failure_code"), None
    else:
        return None, None
    if kind is MethodKind.BANK:
        return bank_failure(decline or code), processor_code(code, decline)
    return card_failure(code, decline), processor_code(code, decline)


def payment_state(intent: j.Json) -> PaymentState:
    """A PaymentIntent, retrieved with ``expand[]=latest_charge.balance_transaction``.

    The card's brand, country and funding, the bank or card kind and the fee are read from
    the latest charge. A bank debit that succeeded and was later returned is recognised by
    its charge's ``failure_balance_transaction`` (the reversal of money already credited):
    its status stays ``succeeded`` and ``returned_after_success`` is set, so the ledger
    records an adjustment and never changes the gift.
    """
    if intent.get("object") != "payment_intent":
        raise j.BadShape("not a payment intent")
    _usd(intent)
    charge = j.expanded(intent, "latest_charge")
    kind = _charge_kind(charge, intent)
    status = _intent_status(intent, charge)
    failure_code, raw_code = _failure(intent, charge, kind)
    returned = (
        kind is MethodKind.BANK
        and charge is not None
        and charge.get("failure_balance_transaction") is not None
    )
    if returned:
        status = PaymentStatus.SUCCEEDED
    elif status is not PaymentStatus.FAILED:
        failure_code, raw_code = None, None
    fee, separately = _fee(charge)
    brand = country = None
    card_funding: Funding | None = None
    details = None if charge is None else j.opt_obj(charge, "payment_method_details")
    card = None if details is None else j.opt_obj(details, "card")
    if kind is MethodKind.CARD and card is not None:
        brand = card_brand(j.opt_text(card, "brand"))
        country = j.opt_text(card, "country")
        card_funding = funding(j.opt_text(card, "funding"))
    metadata = j.metadata(intent)
    return PaymentState(
        payment_ref=j.text(intent, "id"),
        status=status,
        amount_cents=_cents(intent, "amount"),
        reference=j.opt_text(metadata, REFERENCE_KEY),
        attempt_reference=j.opt_text(metadata, ATTEMPT_KEY),
        customer_ref=j.ref(intent, "customer"),
        payment_method_ref=j.ref(intent, "payment_method"),
        method_kind=kind,
        created_at=j.instant(intent, "created"),
        failure_code=failure_code,
        processor_code=raw_code,
        returned_after_success=returned,
        fee_cents=fee,
        fee_billed_separately=separately,
        card_brand=brand,
        card_country=country,
        funding=card_funding,
    )


def _fee(charge: j.Json | None) -> tuple[Cents | None, bool]:
    """The fee on the charge's balance transaction. ``None`` while Stripe has not set it
    (no balance transaction yet, or not expanded); zero means billed separately, never
    free (PLAN 3.2)."""
    transaction = None if charge is None else j.expanded(charge, "balance_transaction")
    if transaction is None:
        return None, False
    fee = _cents(transaction, "fee")
    return fee, fee == 0


# --- Checkout ------------------------------------------------------------------------------


_CHECKOUT_STATUSES: Final = {
    "open": CheckoutStatus.OPEN,
    "complete": CheckoutStatus.COMPLETE,
    "expired": CheckoutStatus.EXPIRED,
}


def _pm_kind(container: j.Json | None) -> MethodKind | None:
    """The kind of an expanded ``payment_method`` inside ``container``."""
    method = None if container is None else j.expanded(container, "payment_method")
    return None if method is None else method_kind(j.opt_text(method, "type"))


def checkout_result(session: j.Json) -> CheckoutResult:
    """A Checkout Session, retrieved with ``expand[]=payment_intent.payment_method``,
    ``expand[]=payment_intent.latest_charge`` and ``expand[]=setup_intent.payment_method``."""
    if session.get("object") != "checkout.session":
        raise j.BadShape("not a checkout session")
    _usd(session)
    if session.get("mode") not in {"payment", "setup"}:
        raise j.BadShape("a checkout session in a mode we never create")
    mode = CheckoutMode(j.text(session, "mode"))
    status = _CHECKOUT_STATUSES.get(j.text(session, "status"))
    if status is None:
        raise j.BadShape("unknown checkout status")
    intent = j.expanded(session, "payment_intent")
    setup = j.expanded(session, "setup_intent")
    if mode is CheckoutMode.PAYMENT:
        kind = _pm_kind(intent)
        method_ref = None if intent is None else j.ref(intent, "payment_method")
        charge = None if intent is None else j.expanded(intent, "latest_charge")
        details = None if charge is None else j.opt_obj(charge, "payment_method_details")
        bank = None if details is None else j.opt_obj(details, "us_bank_account")
        mandate = None if bank is None else j.opt_text(bank, "mandate")
        payment_ref = (
            j.ref(session, "payment_intent") if status is CheckoutStatus.COMPLETE else None
        )
    else:
        kind = _pm_kind(setup)
        method_ref = None if setup is None else j.ref(setup, "payment_method")
        mandate = None if setup is None else j.ref(setup, "mandate")
        payment_ref = None
    return CheckoutResult(
        checkout_ref=j.text(session, "id"),
        reference=j.text(session, "client_reference_id"),
        mode=mode,
        status=status,
        amount_cents=_opt_cents(session, "amount_total") if mode is CheckoutMode.PAYMENT else None,
        payment_ref=payment_ref,
        payment_method_ref=method_ref if status is CheckoutStatus.COMPLETE else None,
        customer_ref=j.ref(session, "customer"),
        method_kind=kind if status is CheckoutStatus.COMPLETE else None,
        mandate_ref=mandate if status is CheckoutStatus.COMPLETE else None,
    )


# --- Payment methods, refunds, disputes ----------------------------------------------------


def payment_method_state(method: j.Json) -> PaymentMethodState:
    """A PaymentMethod. Only kind, brand, last four, funding and (sealed later by P02) the
    bank's name are read; ``billing_details`` never is."""
    if method.get("object") != "payment_method":
        raise j.BadShape("not a payment method")
    kind = method_kind(j.opt_text(method, "type"))
    if kind is None:
        raise j.BadShape("a payment method of a kind we never offer")
    customer = j.ref(method, "customer")
    if kind is MethodKind.CARD:
        card = j.obj(method.get("card"), "card")
        return PaymentMethodState(
            payment_method_ref=j.text(method, "id"),
            customer_ref=customer,
            kind=kind,
            card_brand=card_brand(j.opt_text(card, "brand")),
            bank_name=None,
            last4=j.opt_text(card, "last4"),
            funding=funding(j.opt_text(card, "funding")),
            mandate_ref=None,
            usable=customer is not None,
        )
    bank = j.obj(method.get("us_bank_account"), "us_bank_account")
    return PaymentMethodState(
        payment_method_ref=j.text(method, "id"),
        customer_ref=customer,
        kind=kind,
        card_brand=None,
        bank_name=j.opt_text(bank, "bank_name"),
        last4=j.opt_text(bank, "last4"),
        funding=Funding.UNKNOWN,
        mandate_ref=None,
        usable=customer is not None,
    )


_REFUND_STATUSES: Final = {
    "pending": RefundStatus.PENDING,
    "requires_action": RefundStatus.PENDING,
    "succeeded": RefundStatus.SUCCEEDED,
    "failed": RefundStatus.FAILED,
    "canceled": RefundStatus.CANCELED,
}


def refund_state(refund: j.Json) -> RefundState:
    if refund.get("object") != "refund":
        raise j.BadShape("not a refund")
    _usd(refund)
    status = _REFUND_STATUSES.get(j.text(refund, "status"))
    payment = j.ref(refund, "payment_intent")
    if status is None or payment is None:
        raise j.BadShape("a refund we cannot place")
    return RefundState(
        refund_ref=j.text(refund, "id"),
        payment_ref=payment,
        amount_cents=_cents(refund, "amount"),
        status=status,
        created_at=j.instant(refund, "created"),
    )


def dispute_state(dispute: j.Json) -> DisputeState:
    if dispute.get("object") != "dispute":
        raise j.BadShape("not a dispute")
    _usd(dispute)
    payment = j.ref(dispute, "payment_intent")
    if payment is None:
        raise j.BadShape("a dispute we cannot place")
    return DisputeState(
        dispute_ref=j.text(dispute, "id"),
        payment_ref=payment,
        amount_cents=_cents(dispute, "amount"),
        status=_DISPUTE_STATUSES.get(j.text(dispute, "status"), DisputeStatus.OPEN),
        created_at=j.instant(dispute, "created"),
    )


# --- Payouts -------------------------------------------------------------------------------


_PAYOUT_STATUSES: Final = {status.value: status for status in PayoutStatus}


def payout_summary(payout: j.Json) -> PayoutSummary:
    if payout.get("object") != "payout":
        raise j.BadShape("not a payout")
    _usd(payout)
    status = _PAYOUT_STATUSES.get(j.text(payout, "status"))
    if status is None:
        raise j.BadShape("unknown payout status")
    arrival = j.instant(payout, "arrival_date")
    return PayoutSummary(
        payout_ref=j.text(payout, "id"),
        amount_cents=SignedCents(j.integer(payout, "amount")),
        arrival_date=arrival.astimezone(UTC).date(),
        status=status,
        created_at=j.instant(payout, "created"),
        automatic=j.boolean(payout, "automatic"),
    )


def _line_payment(source: j.Json | None) -> str | None:
    """The payment a balance transaction's (expanded) source belongs to."""
    if source is None:
        return None
    if source.get("object") == "payment_intent":
        return j.opt_text(source, "id")
    return j.ref(source, "payment_intent")


def payout_line(transaction: j.Json, payout_ref: str) -> PayoutLine:
    """A balance transaction listed with ``payout=<ref>`` and ``expand[]=data.source``."""
    if transaction.get("object") != "balance_transaction":
        raise j.BadShape("not a balance transaction")
    _usd(transaction)
    category = _REPORTING_CATEGORIES.get(
        j.opt_text(transaction, "reporting_category") or "", PayoutLineCategory.OTHER
    )
    source_obj = j.expanded(transaction, "source")
    gross, fee, net = (j.integer(transaction, key) for key in ("amount", "fee", "net"))
    if net != gross - fee:
        raise j.BadShape("a balance transaction whose net is not gross minus fee")
    return PayoutLine(
        line_ref=j.text(transaction, "id"),
        payout_ref=payout_ref,
        category=category,
        gross_cents=SignedCents(gross),
        fee_cents=SignedCents(fee),
        net_cents=SignedCents(net),
        payment_ref=_line_payment(source_obj),
        source_ref=j.ref(transaction, "source"),
        fee_billed_separately=category is PayoutLineCategory.CHARGE and fee == 0,
        created_at=j.instant(transaction, "created"),
    )
