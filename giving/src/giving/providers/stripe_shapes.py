# SPDX-License-Identifier: AGPL-3.0-or-later
"""Stripe's JSON objects turned into the contract's types (``contracts.provider``).

Each function reads only the fields it names, so a giver's name, email, address or phone
(``billing_details``, ``customer_details``, ``receipt_email`` ...) is never copied out of a
Stripe object: there is nowhere for it to go. ``tests/unit/providers`` feeds fixtures that
carry such fields and checks that none of them comes out.

Every assumption about Stripe's shapes is listed in ``docs/dev/verify-with-stripe.md`` for
the live-sandbox pass and marked ``VERIFY-WITH-STRIPE`` where the code relies on it; the
field names are checked against the pinned library's own type definitions by
``test_providers_stripe_fields.py``. Every object Stripe always sends with a currency must
carry ``usd`` (review P04-20).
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
# VERIFY-WITH-STRIPE: 18 - card decline codes and brands as on Stripe's pages.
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
# VERIFY-WITH-STRIPE: 7 - the words Stripe puts on charge.failure_code for each return.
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

# VERIFY-WITH-STRIPE: 12 - the reporting categories of each kind of payout line (contract-gaps
# 33: a failed refund, a failed payout's money re-sent, reserved funds).
_REPORTING_CATEGORIES: Final = {
    "charge": PayoutLineCategory.CHARGE,
    "refund": PayoutLineCategory.REFUND,
    "refund_failure": PayoutLineCategory.REFUND_FAILURE,
    "dispute": PayoutLineCategory.DISPUTE,
    "dispute_reversal": PayoutLineCategory.DISPUTE_REVERSAL,
    "charge_failure": PayoutLineCategory.RETURN,
    "fee": PayoutLineCategory.FEE,
    "payout": PayoutLineCategory.PAYOUT,
    "payout_reversal": PayoutLineCategory.PAYOUT_REVERSAL,
    "risk_reserved_funds": PayoutLineCategory.RESERVE,
    "other_adjustment": PayoutLineCategory.ADJUSTMENT,
    "partial_capture_reversal": PayoutLineCategory.ADJUSTMENT,
}

# VERIFY-WITH-STRIPE: 6 - warning_* are inquiries (no money taken), prevented closes with no
# money moved, appeal_* follow a lost dispute; funds moved show on balance_transactions.
_DISPUTE_STATUSES: Final = {
    "needs_response": DisputeStatus.OPEN,
    "under_review": DisputeStatus.OPEN,
    "appeal_needs_response": DisputeStatus.OPEN,
    "appeal_under_review": DisputeStatus.OPEN,
    "won": DisputeStatus.WON,
    "lost": DisputeStatus.LOST,
    "warning_needs_response": DisputeStatus.INQUIRY,
    "warning_under_review": DisputeStatus.INQUIRY,
    "warning_closed": DisputeStatus.WON,  # an inquiry closed without a chargeback
    "prevented": DisputeStatus.PREVENTED,
}
_NO_FUNDS_MOVED: Final = frozenset(
    {"warning_needs_response", "warning_under_review", "warning_closed", "prevented"}
)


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
    """The object's currency, which Stripe always sends on it, is US dollars."""
    if data.get("currency") != "usd":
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
    """Why the payment failed. For a bank debit the charge's ``failure_code`` comes first:
    the PaymentIntent's error can be generic for a debit that failed days later (P04-9)."""
    error = j.opt_obj(intent, "last_payment_error")
    charge_code = None if charge is None else j.opt_text(charge, "failure_code")
    code: str | None
    decline: str | None
    if charge_code is not None and (kind is MethodKind.BANK or error is None):
        code, decline = charge_code, None
    elif error is not None:
        code, decline = j.opt_text(error, "code"), j.opt_text(error, "decline_code")
    else:
        return None, None
    if kind is MethodKind.BANK:
        return bank_failure(decline or code), processor_code(code, decline)
    return card_failure(code, decline), processor_code(code, decline)


def _returned_after_success(kind: MethodKind | None, charge: j.Json | None) -> bool:
    """A bank debit that **had succeeded** and came back (review P04-1). The failure balance
    transaction alone does not say so: a debit credited to the pending balance and then
    failed before success carries one too. Only a charge Stripe marked ``paid`` (it
    succeeded) that is now ``failed`` with that reversal is a return after success."""
    # VERIFY-WITH-STRIPE: 1 - a return after success: charge failed, paid true, with a
    # failure_balance_transaction; a failure before success: paid false (with or without one).
    return (
        kind is MethodKind.BANK
        and charge is not None
        and charge.get("status") == "failed"
        and charge.get("paid") is True
        and charge.get("failure_balance_transaction") is not None
    )


def payment_state(intent: j.Json) -> PaymentState:
    """A PaymentIntent, retrieved with ``expand[]=latest_charge.balance_transaction``.

    The card's brand, country and funding, the bank or card kind and the fee are read from
    the latest charge. A bank debit that succeeded and was later returned
    (``_returned_after_success``) keeps the status ``succeeded`` with
    ``returned_after_success`` set, so the ledger records an adjustment and never changes the
    gift. A bank debit that failed **before** it succeeded is ``failed`` with its code, even
    when its charge carries a failure balance transaction (contract ``PaymentState``).
    ``succeeded_at`` is the charge's time (decision 1).
    """
    if intent.get("object") != "payment_intent":
        raise j.BadShape("not a payment intent")
    _usd(intent)
    charge = j.expanded(intent, "latest_charge")
    kind = _charge_kind(charge, intent)
    status = _intent_status(intent, charge)
    failure_code, raw_code = _failure(intent, charge, kind)
    returned = _returned_after_success(kind, charge)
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
    # R3 F5: the card's or bank account's fingerprint, for counting people; kept only as a
    # keyed hash (vault.payer_key_for).
    # VERIFY-WITH-STRIPE: 28 - payment_method_details.card.fingerprint and
    # payment_method_details.us_bank_account.fingerprint are set on the charge.
    used = (
        card
        if kind is MethodKind.CARD
        else (None if details is None else j.opt_obj(details, "us_bank_account"))
    )
    fingerprint = None if used is None else j.opt_text(used, "fingerprint")
    metadata = j.metadata(intent)
    created = j.instant(intent, "created")
    succeeded_at = None
    if status is PaymentStatus.SUCCEEDED:
        # The charge's time; for a bank debit the time it was made (Stripe states no
        # separate time of settling; the ledger dates bank gifts by created_at anyway).
        # VERIFY-WITH-STRIPE: 25 - a bank debit's charge time stands in for its settling.
        succeeded_at = created if charge is None else j.instant(charge, "created")
    return PaymentState(
        payment_ref=j.text(intent, "id"),
        status=status,
        amount_cents=_cents(intent, "amount"),
        reference=j.opt_text(metadata, REFERENCE_KEY),
        attempt_reference=j.opt_text(metadata, ATTEMPT_KEY),
        customer_ref=j.ref(intent, "customer"),
        payment_method_ref=j.ref(intent, "payment_method"),
        method_kind=kind,
        created_at=created,
        failure_code=failure_code,
        processor_code=raw_code,
        returned_after_success=returned,
        succeeded_at=succeeded_at,
        fee_cents=fee,
        fee_billed_separately=separately,
        card_brand=brand,
        card_country=country,
        funding=card_funding,
        fingerprint=fingerprint,
    )


def _fee(charge: j.Json | None) -> tuple[Cents | None, bool]:
    """The fee on the charge's balance transaction. ``None`` while Stripe has not set it
    (no balance transaction yet, or not expanded); zero means billed separately, never
    free (PLAN 3.2)."""
    # VERIFY-WITH-STRIPE: 11 - the fee is on the expanded balance transaction, null while
    # late (charge.updated follows), zero when fees are billed separately.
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


_READY_INTENT: Final = frozenset({"succeeded", "processing"})


def _ready(container: j.Json | None, ready: frozenset[str]) -> bool:
    """Whether an expanded Payment or SetupIntent is in a state that makes its method
    usable; an unexpanded one cannot show it, so it is not."""
    return container is not None and container.get("status") in ready


def checkout_result(session: j.Json) -> CheckoutResult:
    """A Checkout Session, retrieved with ``expand[]=payment_intent.payment_method``,
    ``expand[]=payment_intent.latest_charge`` and ``expand[]=setup_intent.payment_method``.

    ``method_ready`` (decision 33, contract-gaps 11) is true only for a complete session
    whose PaymentIntent is ``succeeded``/``processing`` (payment mode) or whose SetupIntent
    is ``succeeded`` (set-up mode): a bank account awaiting micro-deposits leaves its intent
    ``requires_action``, so it is not ready."""
    # VERIFY-WITH-STRIPE: 13 - these expansions; the mandate on the charge or SetupIntent,
    # not on the PaymentMethod; one PaymentIntent per session across the giver's retries.
    if session.get("object") != "checkout.session":
        raise j.BadShape("not a checkout session")
    if session.get("mode") not in {"payment", "setup"}:
        raise j.BadShape("a checkout session in a mode we never create")
    mode = CheckoutMode(j.text(session, "mode"))
    if mode is CheckoutMode.PAYMENT or session.get("currency") is not None:
        _usd(session)  # a set-up session may have no currency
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
        ready = _ready(intent, _READY_INTENT)
    else:
        kind = _pm_kind(setup)
        method_ref = None if setup is None else j.ref(setup, "payment_method")
        mandate = None if setup is None else j.ref(setup, "mandate")
        payment_ref = None
        ready = _ready(setup, frozenset({"succeeded"}))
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
        method_ready=status is CheckoutStatus.COMPLETE and ready,
    )


# --- Payment methods, refunds, disputes ----------------------------------------------------


def payment_method_state(method: j.Json) -> PaymentMethodState:
    """A PaymentMethod. Only kind, brand, last four, funding and (sealed later by P02) the
    bank's name are read; ``billing_details`` never is.

    A PaymentMethod carries no mandate (it is on the charge or SetupIntent), so
    ``mandate_ref`` is always ``None`` (contract-gaps 10). A bank account is ``verified`` only
    when it was linked through instant verification (it names its Financial Connections
    account); any other bank account may still await micro-deposits, so it is not (decision
    33). A method Stripe has blocked is not usable."""
    # VERIFY-WITH-STRIPE: 16 - an instantly verified bank account names its
    # financial_connections_account; one awaiting micro-deposits does not.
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
    details = j.opt_obj(bank, "status_details")
    blocked = details is not None and details.get("blocked") is not None
    return PaymentMethodState(
        payment_method_ref=j.text(method, "id"),
        customer_ref=customer,
        kind=kind,
        card_brand=None,
        bank_name=j.opt_text(bank, "bank_name"),
        last4=j.opt_text(bank, "last4"),
        funding=Funding.UNKNOWN,
        mandate_ref=None,
        usable=customer is not None and not blocked,
        verified=j.opt_text(bank, "financial_connections_account") is not None,
    )


_REFUND_STATUSES: Final = {
    "pending": RefundStatus.PENDING,
    "requires_action": RefundStatus.PENDING,
    "succeeded": RefundStatus.SUCCEEDED,
    "failed": RefundStatus.FAILED,
    "canceled": RefundStatus.CANCELED,
}


# VERIFY-WITH-STRIPE: 17 - refund statuses (requires_action is pending); a refund names its
# payment_intent; a bank refund is pending first.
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
    raw_status = j.text(dispute, "status")
    status = _DISPUTE_STATUSES.get(raw_status)
    if status is None:
        raise j.BadShape("a dispute status we do not know")
    return DisputeState(
        dispute_ref=j.text(dispute, "id"),
        payment_ref=payment,
        amount_cents=_cents(dispute, "amount"),
        status=status,
        created_at=j.instant(dispute, "created"),
        funds_withdrawn=_funds_withdrawn(dispute, raw_status),
    )


def _funds_withdrawn(dispute: j.Json, raw_status: str) -> bool:
    """Whether Stripe took money for the dispute (review P04-8): a negative balance
    transaction on it, or, if it lists none we can read, its status (an inquiry or a
    prevented dispute moves none; a chargeback does)."""
    transactions = dispute.get("balance_transactions")
    if isinstance(transactions, list) and all(isinstance(t, dict) for t in transactions):
        return any(j.integer(t, "amount") < 0 for t in transactions)
    return raw_status not in _NO_FUNDS_MOVED


# --- Payouts -------------------------------------------------------------------------------


_PAYOUT_STATUSES: Final = {status.value: status for status in PayoutStatus}


# VERIFY-WITH-STRIPE: 15 - a payout's arrival_date is midnight UTC of its day.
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
    """A balance transaction listed with ``payout=<ref>`` and ``expand[]=data.source``. Its
    net is checked by ``PayoutLine`` itself (a ``ProviderError`` through the caller)."""
    if transaction.get("object") != "balance_transaction":
        raise j.BadShape("not a balance transaction")
    _usd(transaction)
    category = _REPORTING_CATEGORIES.get(
        j.opt_text(transaction, "reporting_category") or "", PayoutLineCategory.OTHER
    )
    source_obj = j.expanded(transaction, "source")
    gross, fee, net = (j.integer(transaction, key) for key in ("amount", "fee", "net"))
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
