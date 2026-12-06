# SPDX-License-Identifier: AGPL-3.0-or-later
"""The payment processor interface (BUILD.md 4.4, decisions D11, D12, D15, D19, D20).

Everything the program knows about a processor goes through ``PaymentProvider``. There are
two implementations, both built by P04: ``FakeProvider`` (in memory, used by every test) and
``StripeProvider`` (hosted Checkout by redirect and saved payment methods charged
off-session; no Stripe Billing, no Connect).

**The interface can start a gift and read what happened. It cannot move money.** There is
deliberately no method to refund, pay out, transfer, or touch a bank account, and
``tests/unit/test_contracts_provider.py`` fails if one is ever added (names containing
``refund``, ``transfer``, ``bank`` or ``payout``, except ``list_payouts`` and
``list_payout_lines``, which only read).

Conventions for every type here:

* Amounts are whole US cents (``Cents`` for amounts that are never negative,
  ``SignedCents`` where the processor can report a negative). The currency is always
  ``"usd"``; anything else is refused.
* ``..._ref`` fields are the processor's own ids (for Stripe: ``cs_...``, ``pi_...``,
  ``pm_...``, ``cus_...``, ``evt_...``, ``po_...``, ``txn_...``, ``re_...``, ``du_...``).
  They are opaque strings: never parse them.
* ``reference`` is **our** id, given to the processor when we create something (Stripe:
  ``client_reference_id`` and ``metadata["giving_reference"]``) and read back. For a gift it
  is the gift id; for a set-up-only checkout it is the schedule id.
* ``attempt_reference`` is our attempt id (``gift_attempts.id``). **Every payment we cause
  carries it** (Stripe: ``metadata["giving_attempt"]`` on the PaymentIntent, set through
  ``payment_intent_data.metadata`` for a hosted checkout), so a payment can be found by it
  after the idempotency window has passed (decision D32, ``find_payment_for_attempt``).
* Times are aware UTC ``datetime`` values.
* Nothing here carries a giver's name, email or address. A ``StripeProvider`` must not copy
  them out of processor objects.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Final, Literal, Protocol

from giving.contracts.states import ProcessorName, ProviderMode
from giving.core.errors import GivingError, InvalidInput
from giving.core.ids import ProviderAccountId, TenantId
from giving.core.money import Cents, SignedCents

if TYPE_CHECKING:
    from giving.contracts.authz import Principal
    from giving.db.pool import Conn, Pool

Currency = Literal["usd"]


def _require_aware(value: datetime, name: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise InvalidInput(f"{name} must be timezone-aware")


def _require_text(value: str, name: str) -> None:
    if not value or value != value.strip():
        raise InvalidInput(f"{name} must be a non-empty string without surrounding spaces")


def _require_positive(value: int, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise InvalidInput(f"{name} must be a whole number of cents above zero")


# --- Errors ------------------------------------------------------------------------------


class ProviderError(GivingError):
    """The processor call failed in a way whose outcome **is** known: nothing happened.

    For example the request was refused before it was sent, or the processor answered with
    an error saying it did nothing. Safe to try again later with the same idempotency key.
    """


class ProviderUnavailable(ProviderError):  # noqa: N818 - reads plainly when raised
    """The processor could not be reached and the request certainly was not received
    (for example the connection was refused before any byte was sent)."""


class WebhookRejected(ProviderError):  # noqa: N818 - "raise WebhookRejected" reads plainly
    """``verify_webhook`` refused a message: bad or missing signature, stale timestamp,
    wrong secret, malformed body, or test/live mode not matching the account."""


class ObjectGone(ProviderError):  # noqa: N818 - "raise ObjectGone" reads plainly
    """The processor answered that the object does not exist, or answered with something we
    can never read (a permanent failure: asking again gives the same). Webhooks record the
    event ``failed`` and alert after ``EVENT_SET_ASIDE_AFTER_TRIES`` tries instead of retrying
    for ever (review webhooks F2). Every other ``ProviderError`` may be transient."""


class CursorExpired(ProviderError):  # noqa: N818
    """``list_events_since`` was given a cursor the processor no longer keeps (Stripe keeps
    events 30 days). The catch-up job resets its cursor to ``None``, reads what is kept, and
    alerts (review providers P04-11)."""


class OutcomeUnknown(ProviderError):  # noqa: N818
    """The call may or may not have happened (decision D19, ENGINEERING-STANDARDS M5).

    Raised when a request was sent but no trustworthy answer came back: a timeout after
    sending, a dropped connection, a server error that does not promise nothing happened.
    The caller marks the attempt and the gift ``unknown`` and **never retries blindly**: the
    resolver follows ``resolver_action`` and ``resolve_lookup`` below (decision D32).
    """

    def __init__(self, idempotency_key: str, detail: str) -> None:
        super().__init__(f"outcome unknown for request {idempotency_key}: {detail}")
        self.idempotency_key = idempotency_key
        self.detail = detail


# --- Capabilities and keys ---------------------------------------------------------------


class KeyKind(StrEnum):
    """What kind of processor key the church supplied."""

    RESTRICTED = "restricted"  # Stripe "rk_": the only kind accepted (decision D12)
    UNRESTRICTED = "unrestricted"  # Stripe secret key "sk_": full power; always refused
    PUBLISHABLE = "publishable"  # Stripe "pk_": cannot charge; refused
    UNKNOWN = "unknown"


def classify_key(key: str) -> KeyKind:
    """The kind of a Stripe-style key, from its prefix alone. Never logs or returns the key."""
    for prefix, kind in (
        ("rk_", KeyKind.RESTRICTED),
        ("sk_", KeyKind.UNRESTRICTED),
        ("pk_", KeyKind.PUBLISHABLE),
    ):
        if key.startswith(prefix):
            return kind
    return KeyKind.UNKNOWN


def key_is_live(key: str) -> bool:
    """True for a live-mode key (``rk_live_``, ``sk_live_``, ``pk_live_``)."""
    return key[3:8] == "live_"


class MoneyRoute(StrEnum):
    """Every route by which a processor key could move money or change where it goes
    (decision 29). The probe tries each in a way that cannot succeed harmfully."""

    REFUND = "refund"  # POST /v1/refunds
    CHARGE_REFUND = "charge_refund"  # POST /v1/charges/{id}/refunds (Charges: Write)
    CHARGE_UPDATE = "charge_update"  # POST /v1/charges/{id}
    PAYOUT = "payout"  # POST /v1/payouts and /v1/payouts/{id}/cancel
    TRANSFER = "transfer"  # POST /v1/transfers
    TOPUP = "topup"  # POST /v1/topups
    BALANCE_TRANSFER = "balance_transfer"  # POST /v1/balance_transfers
    BANK_ACCOUNT = "bank_account"  # external accounts
    ACCOUNT_UPDATE = "account_update"  # POST /v1/accounts/{own}
    APPLICATION_FEE_REFUND = "application_fee_refund"
    ISSUING = "issuing"  # POST /v1/issuing/cards
    TREASURY_OUTBOUND_PAYMENT = "treasury_outbound_payment"
    TREASURY_OUTBOUND_TRANSFER = "treasury_outbound_transfer"


ALL_MONEY_ROUTES: Final[frozenset[MoneyRoute]] = frozenset(MoneyRoute)


@dataclass(frozen=True, slots=True)
class Capabilities:
    """What a key can do, as proved by ``probe_capabilities`` (decision D12, decision 29).

    ``refused_routes``: the money routes the probe tried and that the processor refused
    **with an answer stating the permission is missing** (Stripe: a 403 whose message says the
    key lacks the required permission). Any other answer (404 "no such object", 400, 5xx, a
    timeout) proves nothing and leaves the route out. **A key is safe only when every route in
    ``ALL_MONEY_ROUTES`` is refused** and the four summary flags are false; anything else
    leaves the account ``pending``.

    Stored as JSON in ``provider_accounts.capabilities`` using ``to_json``. The database
    refuses to mark an account ``active`` unless all four ``can_*`` money-moving flags are
    false, ``key_kind`` is ``restricted`` (migration 0001) and ``refused_routes`` holds every
    route (migration 0002).
    """

    can_refund: bool
    can_payout: bool
    can_transfer: bool
    can_edit_bank: bool
    can_create_payments: bool
    key_kind: KeyKind
    livemode: bool
    refused_routes: frozenset[MoneyRoute] = frozenset()

    def is_safe(self) -> bool:
        """A restricted key that cannot refund, pay out, transfer or edit a bank account, and
        that the processor refused on every money route (decision 29)."""
        return (
            self.key_kind is KeyKind.RESTRICTED
            and not (self.can_refund or self.can_payout or self.can_transfer or self.can_edit_bank)
            and self.refused_routes >= ALL_MONEY_ROUTES
        )

    def is_usable(self) -> bool:
        """Safe, and able to take gifts. Only such an account may become active."""
        return self.is_safe() and self.can_create_payments

    def to_json(self) -> dict[str, bool | str | list[str]]:
        """The exact JSON object stored in ``provider_accounts.capabilities``."""
        return {
            "can_refund": self.can_refund,
            "can_payout": self.can_payout,
            "can_transfer": self.can_transfer,
            "can_edit_bank": self.can_edit_bank,
            "can_create_payments": self.can_create_payments,
            "key_kind": self.key_kind.value,
            "livemode": self.livemode,
            "refused_routes": sorted(r.value for r in self.refused_routes),
        }

    @classmethod
    def from_json(cls, data: Mapping[str, object]) -> Capabilities:
        """Read back ``to_json`` output. Refuses missing keys and wrong types."""
        flags = ("can_refund", "can_payout", "can_transfer", "can_edit_bank")
        values: dict[str, bool] = {}
        for name in (*flags, "can_create_payments", "livemode"):
            value = data.get(name)
            if not isinstance(value, bool):
                raise InvalidInput(f"capabilities.{name} must be true or false")
            values[name] = value
        kind = data.get("key_kind")
        if not isinstance(kind, str) or kind not in {k.value for k in KeyKind}:
            raise InvalidInput("capabilities.key_kind is not a known key kind")
        routes = data.get("refused_routes", [])  # absent in rows probed before 0002: none
        known = {r.value for r in MoneyRoute}
        if not isinstance(routes, list) or not all(r in known for r in routes):
            raise InvalidInput("capabilities.refused_routes lists unknown routes")
        return cls(
            key_kind=KeyKind(kind),
            refused_routes=frozenset(MoneyRoute(r) for r in routes),
            **values,
        )


# --- Checkout ----------------------------------------------------------------------------


class CheckoutMode(StrEnum):
    PAYMENT = "payment"  # take a gift now (optionally also saving the method)
    SETUP = "setup"  # save a payment method only (a recurring gift starting later)


class MethodKind(StrEnum):
    CARD = "card"
    BANK = "bank"  # US bank account debit (ACH)


class CardBrand(StrEnum):
    """Card networks, as stored in ``payment_methods.card_brand`` and ``gifts.card_brand``.
    Anything else the processor reports is ``other``. A bank's name is never stored in
    plain text (decision D27): it is sealed (``SealPurpose.BANK_NAME``)."""

    VISA = "visa"
    MASTERCARD = "mastercard"
    AMEX = "amex"
    DISCOVER = "discover"
    DINERS = "diners"
    JCB = "jcb"
    UNIONPAY = "unionpay"
    OTHER = "other"


class Funding(StrEnum):
    """Card funding type (``gifts.funding``, ``payment_methods.funding``). Stripe's
    ``prepaid`` and anything else are recorded as ``unknown``.
    Bank accounts are always ``unknown``."""

    DEBIT = "debit"
    CREDIT = "credit"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class CheckoutRequest:
    """Ask the processor for a hosted checkout page and send the giver there.

    ``amount_cents`` is the total to charge (gift plus any covered fee) and is required in
    ``payment`` mode and must be ``None`` in ``setup`` mode. ``save_method`` asks the processor
    to keep the payment method for later off-session charges (payment mode only; set-up mode
    always saves). ``method_kinds`` lists what the giver may use, in display order (bank
    first, PLAN 4.1). **A checkout that covers the fee (``covers_fee``) offers exactly one
    method kind**, chosen by the giver on our page first, because the covered amount is
    worked out with that method's rate (review H7). ``description`` is the line shown on the
    hosted page, for example ``"Gift to General Fund"``; never a person's name.
    ``expires_at``: when an unpaid page stops working (``None``: the processor's default).

    ``reference`` is the gift id (payment mode) or the schedule id (set-up mode);
    ``attempt_reference`` is the attempt id (payment mode; ``None`` in set-up mode, where no
    money moves). A payment-mode checkout is always attempt ``n`` of its gift: P05 writes the
    attempt row (kind ``checkout``) before calling ``create_checkout``.

    **Who creates the processor customer (review M9): the provider does.** ``customer_ref``
    is the giver's existing processor customer (``givers.processor_customer_ref``), or
    ``None``; with ``None`` the provider makes one as part of the checkout (Stripe: payment
    mode with ``customer_creation="always"``; set-up mode creates the customer first), and
    ``CheckoutResult.customer_ref`` is always set once the checkout is complete. P05 then
    stores it on the giver with ``GiversApi.set_customer_ref`` (set once).
    """

    mode: CheckoutMode
    amount_cents: Cents | None
    method_kinds: tuple[MethodKind, ...]
    reference: str
    attempt_reference: str | None
    customer_ref: str | None
    success_url: str
    cancel_url: str
    description: str
    save_method: bool
    covers_fee: bool = False
    expires_at: datetime | None = None
    currency: Currency = "usd"

    def __post_init__(self) -> None:
        if self.mode is CheckoutMode.PAYMENT:
            if self.amount_cents is None:
                raise InvalidInput("a payment checkout needs an amount")
            _require_positive(self.amount_cents, "amount_cents")
            if self.attempt_reference is None:
                raise InvalidInput("a payment checkout is an attempt and names it")
            _require_text(self.attempt_reference, "attempt_reference")
        else:
            if self.amount_cents is not None or self.attempt_reference is not None:
                raise InvalidInput("a set-up checkout takes no amount and is no attempt")
            if self.covers_fee:
                raise InvalidInput("a set-up checkout takes no money, so covers no fee")
        if not self.method_kinds or len(set(self.method_kinds)) != len(self.method_kinds):
            raise InvalidInput("method_kinds must list at least one kind, each once")
        if self.covers_fee and len(self.method_kinds) != 1:
            raise InvalidInput("a checkout that covers the fee offers exactly one method kind")
        _require_text(self.reference, "reference")
        _require_text(self.description, "description")
        for name, url in (("success_url", self.success_url), ("cancel_url", self.cancel_url)):
            if not url.startswith("https://"):
                raise InvalidInput(f"{name} must be an https:// address")
        if self.expires_at is not None:
            _require_aware(self.expires_at, "expires_at")
        if self.currency != "usd":
            raise InvalidInput("only US dollars are supported")


@dataclass(frozen=True, slots=True)
class CheckoutRedirect:
    """Where to send the giver. ``url`` is on the processor's own site."""

    checkout_ref: str
    url: str
    expires_at: datetime


class CheckoutStatus(StrEnum):
    OPEN = "open"  # the giver has not finished
    COMPLETE = "complete"  # finished: a payment exists (payment mode) or a method was saved
    EXPIRED = "expired"  # abandoned; nothing will happen


@dataclass(frozen=True, slots=True)
class CheckoutResult:
    """The state of a hosted checkout, read from the processor (never from the return URL).

    When ``status`` is ``complete``: in payment mode ``payment_ref`` is set (the payment may
    still be ``processing``, as bank debits are for days); in set-up mode
    ``payment_method_ref`` is set and ``payment_ref`` is ``None``. ``customer_ref`` is always
    set when complete. ``method_kind`` is what the giver actually chose. ``mandate_ref`` is
    the bank debit mandate, when one was made (Stripe keeps it on the payment or SetupIntent,
    not on the PaymentMethod: P05 saves a bank method with ``mandate_ref`` from here when the
    method state has none, contract-gaps 10). Card brand and funding come from the payment
    (``fetch_payment``) or the saved method (``PaymentMethodState``), not from here.
    """

    checkout_ref: str
    reference: str
    mode: CheckoutMode
    status: CheckoutStatus
    amount_cents: Cents | None
    payment_ref: str | None
    payment_method_ref: str | None
    customer_ref: str | None
    method_kind: MethodKind | None
    mandate_ref: str | None
    method_ready: bool = True
    """False when the method the giver chose is not usable yet: a bank account awaiting
    micro-deposits, or a payment/SetupIntent not ``succeeded``/``processing``. This build uses
    instant bank verification only (decision 33): P05 refuses such a completion with a plain
    message and never activates a schedule on it (contract-gaps 11). The provider sets it;
    StripeProvider asks Checkout for ``verification_method=instant``."""


# --- Charging a saved method -------------------------------------------------------------


class FailureCode(StrEnum):
    """Why a charge failed, in our own words. ``StripeProvider`` maps Stripe's decline codes
    and bank return codes onto these; the retry rules (``contracts.scheduler``) use them."""

    INSUFFICIENT_FUNDS = "insufficient_funds"  # card: insufficient_funds; bank: R01, R09
    GENERIC_DECLINE = "generic_decline"
    DO_NOT_HONOR = "do_not_honor"
    TRY_AGAIN_LATER = "try_again_later"
    PROCESSING_ERROR = "processing_error"
    EXPIRED_CARD = "expired_card"
    INCORRECT_DETAILS = "incorrect_details"  # wrong number, CVC, postcode
    LOST_OR_STOLEN = "lost_or_stolen"
    FRAUD_SUSPECTED = "fraud_suspected"
    AUTHENTICATION_REQUIRED = "authentication_required"  # off-session charge needs the giver
    CARD_NOT_SUPPORTED = "card_not_supported"
    ACCOUNT_CLOSED = "account_closed"  # bank R02
    NO_ACCOUNT = "no_account"  # bank R03
    INVALID_ACCOUNT = "invalid_account"  # bank R04
    DEBIT_NOT_AUTHORIZED = "debit_not_authorized"  # bank R05, R10, R29
    AUTHORIZATION_REVOKED = "authorization_revoked"  # bank R07
    PAYMENT_STOPPED = "payment_stopped"  # bank R08
    ACCOUNT_FROZEN = "account_frozen"  # bank R16
    OTHER = "other"


class ChargeStatus(StrEnum):
    SUCCEEDED = "succeeded"
    PROCESSING = "processing"  # accepted; the money is not confirmed yet (bank debits)
    FAILED = "failed"
    REQUIRES_ACTION = "requires_action"  # the giver must act; treated as a failure off-session


@dataclass(frozen=True, slots=True)
class SavedChargeRequest:
    """Charge a saved payment method without the giver present (a recurring gift).

    ``reference`` is the gift id and ``attempt_reference`` the attempt id; both are stored
    with the payment (Stripe metadata). The idempotency key is passed separately to
    ``charge_saved`` and is always ``contracts.ledger.idempotency_key_for(gift, attempt_no)``.
    ``mandate_ref`` is required for bank debits.

    **Rebuilt identically on replay** (decision D32): every field comes from the attempt and
    gift rows, which cannot change while the attempt is open; ``description`` is
    ``saved_charge_description(gift_id)``. A processor compares a replayed request with the
    first one and refuses a different one.
    """

    customer_ref: str
    payment_method_ref: str
    method_kind: MethodKind
    amount_cents: Cents
    reference: str
    attempt_reference: str
    description: str
    mandate_ref: str | None = None
    currency: Currency = "usd"

    def __post_init__(self) -> None:
        _require_positive(self.amount_cents, "amount_cents")
        for name in ("customer_ref", "payment_method_ref", "reference", "attempt_reference"):
            _require_text(getattr(self, name), name)
        _require_text(self.description, "description")
        if self.method_kind is MethodKind.BANK and not self.mandate_ref:
            raise InvalidInput("a bank debit needs the giver's mandate")
        if self.currency != "usd":
            raise InvalidInput("only US dollars are supported")


@dataclass(frozen=True, slots=True)
class ChargeResult:
    """The processor's answer to ``charge_saved``.

    ``payment_ref`` is ``None`` only when the processor refused before creating a payment.
    ``failure_code`` is set if and only if ``status`` is ``failed`` (``requires_action``
    carries ``AUTHENTICATION_REQUIRED``). ``processor_code`` is the processor's raw code
    (for example ``"card_declined/insufficient_funds"`` or ``"R01"``), for the record only.

    It carries no time, amount or card details (contract-gaps 26): a caller that moves a gift
    to ``succeeded`` reads the payment with ``fetch_payment`` for ``PaymentFacts`` and checks
    the amount (decision 6). The provider itself checks that a 200 answer is for the amount
    and the attempt asked, and raises ``OutcomeUnknown`` otherwise (review P04-12).
    """

    status: ChargeStatus
    payment_ref: str | None
    failure_code: FailureCode | None = None
    processor_code: str | None = None

    def __post_init__(self) -> None:
        failed = self.status in {ChargeStatus.FAILED, ChargeStatus.REQUIRES_ACTION}
        if failed != (self.failure_code is not None):
            raise InvalidInput("failure_code is set exactly when the charge failed")
        if self.payment_ref is None and not failed:
            raise InvalidInput("a charge that did not fail has a payment")


# --- Reading payments --------------------------------------------------------------------


class PaymentStatus(StrEnum):
    PROCESSING = "processing"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    REQUIRES_ACTION = "requires_action"
    CANCELED = "canceled"


def saved_charge_description(gift_id: object) -> str:
    """The ``description`` of every off-session charge of a gift: fixed, so a replay is
    identical. Carries no name and no amount."""
    return f"Gift {gift_id}"


@dataclass(frozen=True, slots=True)
class PaymentState:
    """A payment as the processor sees it now.

    ``reference`` and ``attempt_reference`` are the gift and attempt ids we gave when
    creating it (``None`` for a payment we did not create). ``returned_after_success``: a
    bank debit that succeeded and later came back; the ledger records an adjustment and
    never changes the gift.

    Fee fields, for the deposit check and the nonprofit rate check (PLAN part 3):
    ``fee_cents`` is ``None`` until the processor has set the fee (it can arrive late);
    ``fee_billed_separately`` means the processor shows zero here and bills fees in a lump
    (never read that zero as "free"). ``card_brand``, ``card_country`` (ISO 3166 two
    letters) and ``funding`` are ``None`` for bank payments. ``created_at`` is when the
    processor created the payment: the "initiated" time ``effective_date_for`` uses.
    ``succeeded_at`` is when the processor took the money (its charge time; for a bank debit
    the time it succeeded), set exactly when ``status`` is ``succeeded`` (decision 1).

    **A bank debit that fails before it ever succeeded is ``failed``** with its failure code
    (from the charge's ``failure_code``, review P04-9), never ``succeeded`` with
    ``returned_after_success`` (review P04-1). ``returned_after_success`` is only for a debit
    the processor reported ``succeeded`` and later took back.
    """

    payment_ref: str
    status: PaymentStatus
    amount_cents: Cents
    reference: str | None
    attempt_reference: str | None
    customer_ref: str | None
    payment_method_ref: str | None
    method_kind: MethodKind | None
    created_at: datetime
    failure_code: FailureCode | None = None
    processor_code: str | None = None
    returned_after_success: bool = False
    succeeded_at: datetime | None = None
    fee_cents: Cents | None = None
    fee_billed_separately: bool = False
    card_brand: CardBrand | None = None
    card_country: str | None = None
    funding: Funding | None = None
    currency: Currency = "usd"
    fingerprint: str | None = field(default=None, repr=False)
    """The processor's fingerprint of the card or bank account used (the same card gives the
    same fingerprint for every payment), or ``None`` when it reports none. Never stored as
    it is: only as a keyed hash (``vault.payer_key_for``; R3 F5)."""

    def __post_init__(self) -> None:
        _require_aware(self.created_at, "created_at")
        if self.currency != "usd":
            raise InvalidInput("only US dollars are supported")


class ProviderObjectKind(StrEnum):
    CHECKOUT = "checkout"
    PAYMENT = "payment"
    PAYMENT_METHOD = "payment_method"
    REFUND = "refund"
    DISPUTE = "dispute"
    PAYOUT = "payout"
    OTHER = "other"  # an event type we do not act on; recorded and ignored


@dataclass(frozen=True, slots=True)
class ProviderEvent:
    """One verified processor event (decision D15: we keep only these fields, never the body).

    ``type`` is the processor's own event type, for example ``"checkout.session.completed"``
    or ``"payment_intent.succeeded"``. ``object_ref`` is the id of the object the event is
    about; its current state is fetched with ``fetch_event_object`` rather than trusted from
    the message. ``account_ref`` is the processor account the event came from, if stated.

    **An event whose object has no id** (Stripe ``balance.available`` and others) or of a type
    we do not act on is ``object_kind = OTHER`` with ``object_ref = event_id``; it is
    verified and returned like any other, never refused, and never makes a page of
    ``list_events_since`` fail (decision 31, review P04-2). Webhooks record it ``skipped``.
    """

    event_id: str
    type: str
    object_kind: ProviderObjectKind
    object_ref: str
    livemode: bool
    created_at: datetime
    account_ref: str | None = None

    def __post_init__(self) -> None:
        _require_text(self.event_id, "event_id")
        _require_text(self.object_ref, "object_ref")
        _require_aware(self.created_at, "created_at")


class RefundStatus(StrEnum):
    PENDING = "pending"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELED = "canceled"


@dataclass(frozen=True, slots=True)
class RefundState:
    """A refund a church officer made in the processor's dashboard (decision D20)."""

    refund_ref: str
    payment_ref: str
    amount_cents: Cents
    status: RefundStatus
    created_at: datetime


class DisputeStatus(StrEnum):
    OPEN = "open"  # a chargeback: needs response, under review
    WON = "won"
    LOST = "lost"
    INQUIRY = "inquiry"  # Stripe warning_*: an inquiry, no money taken (review P04-8)
    PREVENTED = "prevented"  # closed before money moved (Stripe "prevented")


@dataclass(frozen=True, slots=True)
class DisputeState:
    """A dispute (card chargeback, or a bank debit disputed by the giver)."""

    dispute_ref: str
    payment_ref: str
    amount_cents: Cents
    status: DisputeStatus
    created_at: datetime
    funds_withdrawn: bool = True
    """Whether the processor took the money for this dispute. Webhooks record a ``dispute``
    adjustment only when it is true, and a ``dispute_reversal`` only for a won dispute whose
    funds were withdrawn (review P04-8, webhooks F10)."""


@dataclass(frozen=True, slots=True)
class PaymentMethodState:
    """A saved payment method: never the number, only what PLAN 5.2 allows us to keep.

    ``bank_name`` is stored only sealed (``SealPurpose.BANK_NAME``) and is hidden from
    ``repr``. ``verified`` is false for a bank account still awaiting micro-deposits
    (stored as ``pending_verification``)."""

    payment_method_ref: str
    customer_ref: str | None
    kind: MethodKind
    card_brand: CardBrand | None
    bank_name: str | None = field(repr=False)
    last4: str | None
    funding: Funding
    mandate_ref: str | None
    usable: bool  # false once detached, expired or blocked
    verified: bool = True
    """False for a bank account still awaiting micro-deposits. **StripeProvider sets it from
    the account's real state** (never a constant), and FakeProvider can produce it
    (``FakeScenario.BANK_UNVERIFIED``). ``mandate_ref`` is ``None`` from Stripe, whose
    PaymentMethod carries no mandate; the Fake must match (contract-gaps 10)."""


class PayoutStatus(StrEnum):
    PENDING = "pending"
    IN_TRANSIT = "in_transit"
    PAID = "paid"
    FAILED = "failed"
    CANCELED = "canceled"


@dataclass(frozen=True, slots=True)
class PayoutSummary:
    """A payout from the processor to the church's bank. ``amount_cents`` is negative when
    the processor takes money back from the bank."""

    payout_ref: str
    amount_cents: SignedCents
    arrival_date: date
    status: PayoutStatus
    created_at: datetime
    automatic: bool
    currency: Currency = "usd"


class PayoutLineCategory(StrEnum):
    """What a payout line is (decision 8). A line the books cannot explain (``RESERVE``,
    ``ADJUSTMENT``, ``PAYOUT_REVERSAL`` without a recorded failed payout, ``OTHER``) keeps its
    payout ``mismatch`` until an officer acknowledges it (``ReconcileApi.acknowledge_line``)."""

    CHARGE = "charge"  # a gift
    REFUND = "refund"  # a refund made in the processor's dashboard (negative)
    REFUND_FAILURE = "refund_failure"  # a failed refund: the money comes back (positive);
    #                                    source_ref is the refund's id (re_...), matched to the
    #                                    refund_reversal adjustment
    DISPUTE = "dispute"  # money taken for a dispute
    DISPUTE_REVERSAL = "dispute_reversal"  # money returned when a dispute is won
    RETURN = "return"  # a bank debit that came back after it had succeeded
    FEE = "fee"  # a fee charged on its own line (dispute fee, failed-debit fee, billed fees)
    ADJUSTMENT = "adjustment"  # the processor's own adjustment
    RESERVE = "reserve"  # money held back or released by the processor (reserved funds)
    PAYOUT = "payout"  # this payout itself (its own balance line, = -amount)
    PAYOUT_REVERSAL = "payout_reversal"  # an earlier payout that failed, its money re-sent in
    #                                     this one; source_ref is that payout's id
    OTHER = "other"


@dataclass(frozen=True, slots=True)
class PayoutLine:
    """One line of a payout (for Stripe, one balance transaction).

    ``net_cents == gross_cents - fee_cents`` always. ``payment_ref`` is the payment the line
    belongs to, if any (a gift, a refund of it, a dispute on it). ``source_ref`` is the
    processor object behind the line (charge, refund, dispute ...). ``fee_billed_separately``
    marks a line whose fee is zero here because the processor bills fees in a lump.
    """

    line_ref: str
    payout_ref: str
    category: PayoutLineCategory
    gross_cents: SignedCents
    fee_cents: SignedCents
    net_cents: SignedCents
    payment_ref: str | None
    source_ref: str | None
    fee_billed_separately: bool
    created_at: datetime

    def __post_init__(self) -> None:
        if self.net_cents != self.gross_cents - self.fee_cents:
            raise InvalidInput("a payout line's net must equal gross minus fee")


@dataclass(frozen=True, slots=True)
class ProviderObject:
    """The current state of the object an event is about, fetched from the processor.

    Exactly one of the payload fields is set, the one matching ``kind``; for
    ``ProviderObjectKind.OTHER`` none is set.
    """

    kind: ProviderObjectKind
    ref: str
    checkout: CheckoutResult | None = None
    payment: PaymentState | None = None
    payment_method: PaymentMethodState | None = None
    refund: RefundState | None = None
    dispute: DisputeState | None = None
    payout: PayoutSummary | None = None

    def __post_init__(self) -> None:
        payloads = {
            ProviderObjectKind.CHECKOUT: self.checkout,
            ProviderObjectKind.PAYMENT: self.payment,
            ProviderObjectKind.PAYMENT_METHOD: self.payment_method,
            ProviderObjectKind.REFUND: self.refund,
            ProviderObjectKind.DISPUTE: self.dispute,
            ProviderObjectKind.PAYOUT: self.payout,
        }
        present = {kind for kind, value in payloads.items() if value is not None}
        expected = set() if self.kind is ProviderObjectKind.OTHER else {self.kind}
        if present != expected:
            raise InvalidInput("exactly the payload matching kind must be set")


# --- Finding out what happened to an unknown charge (decision D32; review B9) ------------


class LookupResult(StrEnum):
    FOUND = "found"  # the processor has a payment carrying this attempt reference
    NOT_FOUND = "not_found"  # it searched and has none
    CANNOT_TELL = "cannot_tell"  # it could not answer reliably (error, partial results)


@dataclass(frozen=True, slots=True)
class PaymentLookup:
    """The answer of ``find_payment_for_attempt``: ``payment`` is set exactly when
    ``result`` is ``found``."""

    result: LookupResult
    payment: PaymentState | None = None

    def __post_init__(self) -> None:
        if (self.result is LookupResult.FOUND) != (self.payment is not None):
            raise InvalidInput("a payment goes with exactly the found result")


DEFAULT_REPLAY_WINDOW: Final = timedelta(hours=20)
"""How long after an attempt started the resolver may replay it with the same idempotency
key. Stripe keeps idempotency keys for at least 24 hours (documented, **not yet verified**
against Stripe's test mode); 20 hours leaves a safety margin. Configurable per call, never
above ``MAX_REPLAY_WINDOW``."""

MAX_REPLAY_WINDOW: Final = timedelta(hours=23)

LOOKUP_SLACK: Final = timedelta(hours=48)
"""How far either side of our clock a lookup by attempt reference reaches (decision 2; review
scheduler B1): the caller passes ``created_after = started_at - LOOKUP_SLACK`` and the
provider applies no tighter time bound. The match on our attempt id is exact, so a wide
window costs nothing; a narrow one turns clock skew into a second charge."""

NEEDS_PERSON_AFTER: Final = timedelta(days=3)
"""An attempt still unknown this long after it started is flagged ``needs_person`` and the
officers are alerted (ENGINEERING-STANDARDS M5: "if it still cannot tell, a person
decides")."""


class ResolverAction(StrEnum):
    REPLAY = "replay"  # call charge_saved again with the identical request and key
    LOOK_UP = "look_up"  # call find_payment_for_attempt
    WAIT = "wait"  # do nothing yet; ask again later


class Resolution(StrEnum):
    PAYMENT_FOUND = "payment_found"  # apply the payment's state to the attempt and gift
    NEVER_CONFIRMED = "never_confirmed"  # not found after the window: attempt not_sent, gift
    #                                      failed (outcome_never_confirmed), NEVER retried
    #                                      automatically; giver and officers told (decision 2)
    STILL_UNKNOWN = "still_unknown"  # count the check, set next_check_at, try later
    NEEDS_PERSON = "needs_person"  # flag the attempt, alert the officers; never guess


def _check_window(window: timedelta) -> None:
    if not timedelta(0) < window <= MAX_REPLAY_WINDOW:
        raise InvalidInput("the replay window must be above zero and at most 23 hours")


def resolver_action(
    *,
    now: datetime,
    started_at: datetime,
    still_wanted: bool,
    replay_window: timedelta = DEFAULT_REPLAY_WINDOW,
) -> ResolverAction:
    """What the resolver (P06) does next for an ``unknown`` saved-charge attempt.

    **The rule (decision D32).** Within ``replay_window`` of ``started_at`` the resolver
    **replays** the identical request (``SavedChargeRequest`` rebuilt from the rows) with
    the same idempotency key. The processor then either returns the stored result of the
    first request or, if the first never reached it, performs it now, exactly once. The
    replay is made only while the gift is ``still_wanted`` (the M9 re-check at charge
    time); otherwise the resolver waits for the window to pass. After the window, the key
    may have expired, so a replay could charge a second time: the resolver **looks up** the
    payment by its attempt reference instead.

    How each replay answer is used: a ``ChargeResult`` is applied like a first answer;
    ``OutcomeUnknown``, ``ProviderUnavailable`` or ``ProviderError`` leave the attempt
    ``unknown`` (the replay may have been lost too) for the next check.

    **This rests on Stripe's documented behaviour (idempotency keys kept at least 24 hours;
    a replay with the same key and parameters returns the first result, including errors)
    and must be verified against Stripe's real test mode before any real money.**
    """
    _check_window(replay_window)
    _require_aware(now, "now")
    _require_aware(started_at, "started_at")
    if now - started_at < replay_window:
        return ResolverAction.REPLAY if still_wanted else ResolverAction.WAIT
    return ResolverAction.LOOK_UP


def resolve_lookup(
    lookup: PaymentLookup,
    *,
    now: datetime,
    started_at: datetime,
    replay_window: timedelta = DEFAULT_REPLAY_WINDOW,
) -> Resolution:
    """What a lookup by attempt reference proves (decision D32 as revised by decision 2).

    ``found``: the payment exists; apply its state. ``not_found`` **after the replay window**
    (the lookup reached ``LOOKUP_SLACK`` either side of ``started_at``) is
    ``NEVER_CONFIRMED``: the attempt is finished ``not_sent``, the gift moves to ``failed``
    with ``GiftEventReason.OUTCOME_NEVER_CONFIRMED``, **no retry is ever scheduled for it**,
    the giver and the officers are told, and the schedule carries on at its next due date.
    A person may re-run it deliberately. There is no automatic "never sent, charge again"
    path (R3: a double charge is worse than a missed gift). Anything else stays unknown;
    after ``NEEDS_PERSON_AFTER`` a person decides.
    """
    _check_window(replay_window)
    _require_aware(now, "now")
    _require_aware(started_at, "started_at")
    age = now - started_at
    if lookup.result is LookupResult.FOUND:
        return Resolution.PAYMENT_FOUND
    if lookup.result is LookupResult.NOT_FOUND and age >= replay_window:
        return Resolution.NEVER_CONFIRMED
    if age >= NEEDS_PERSON_AFTER:
        return Resolution.NEEDS_PERSON
    return Resolution.STILL_UNKNOWN


# --- The interface -----------------------------------------------------------------------


class PaymentProvider(Protocol):
    """One church's processor account, reached with that church's restricted key.

    An instance is bound to one church and one key; it never sees another church's key.
    Every method may raise ``ProviderUnavailable`` or ``ProviderError`` (nothing happened);
    only ``charge_saved`` raises ``OutcomeUnknown``. Implementations take a ``Clock`` and
    never read the system time.
    """

    def probe_capabilities(self) -> Capabilities:
        """Prove what the key can do (decision D12) by trying each forbidden call in a way
        that cannot succeed harmfully (for example a refund of a payment that does not
        exist: "permission denied" proves the key cannot refund; "no such payment" proves it
        can). Also reports the key kind and mode."""
        ...

    def create_customer(self, *, reference: str, idempotency_key: str) -> str:
        """Make a processor customer carrying only our ``reference`` (the giver's id: no
        name, no email) and return its ``customer_ref``. Decision 5: P05 makes the giver's one
        customer under ``LockName.CUSTOMER`` before any hosted page, with no transaction open
        (R5), keyed by ``customer_idempotency_key_for(giver_id)``, so two pages opened at once
        share one customer. Repeating the identical call within the processor's idempotency
        window returns the same customer."""
        ...

    def create_checkout(self, req: CheckoutRequest, *, idempotency_key: str) -> CheckoutRedirect:
        """Create a hosted checkout page. In payment mode ``idempotency_key`` is the
        attempt's key (``idempotency_key_for(gift, attempt_no)``); in set-up mode it is
        ``setup_idempotency_key_for(schedule_id)``. Repeating the identical call within the
        processor's idempotency window returns the same page. It does **not** stop a giver
        who opens two pages from paying twice: a second payment for one gift is recorded in
        ``unmatched_payments`` (review H8)."""
        ...

    def fetch_checkout(self, ref: str) -> CheckoutResult:
        """The current state of a checkout, by ``checkout_ref``."""
        ...

    def charge_saved(self, req: SavedChargeRequest, *, idempotency_key: str) -> ChargeResult:
        """Charge a saved method off-session, sending ``idempotency_key`` so that asking twice
        charges once (decision D18). Raises ``OutcomeUnknown`` when it cannot tell whether
        the charge happened (decision D19)."""
        ...

    def fetch_payment(self, ref: str) -> PaymentState:
        """The current state of a payment, by ``payment_ref``."""
        ...

    def cancel_payment(self, ref: str) -> PaymentState:
        """Make a payment that has taken no money unable ever to take any, and return its
        state (lead decision after I1-ops; Stripe: ``POST /v1/payment_intents/{id}/cancel``).

        A payment that failed or needed the giver is **not** final at the processor: it can
        still be confirmed and take the money later. Only ``canceled`` (and ``succeeded``) is
        final. So an attempt is never closed as failed, freeing its gift for a retry with a
        new payment, until this returned ``canceled`` (or the processor reported it so).

        Idempotent: a payment already canceled comes back ``canceled``. One that has
        succeeded or is processing cannot be canceled and comes back as it is: the caller
        records that money (R4). Moves no money. Raises ``ProviderError`` when the processor
        did not answer; whether it was canceled is then not known, so the caller treats the
        payment as still able to take money (R3). Called with no transaction open (R5)."""
        ...

    def find_payment_for_attempt(
        self, attempt_reference: str, *, customer_ref: str | None, created_after: datetime
    ) -> PaymentLookup:
        """Look for a payment carrying ``attempt_reference`` in its metadata, created at or
        after ``created_after`` (the attempt's ``started_at`` minus ``LOOKUP_SLACK``; the
        provider applies no tighter bound and may widen it), for ``customer_ref`` when known.
        Any error, including a malformed reference, is ``cannot_tell`` (review P04-14).
        ``not_found`` only when the processor searched
        completely; any doubt is ``cannot_tell``. Read ``resolve_lookup`` for what each
        answer proves. (Stripe: list or search PaymentIntents by metadata; search can lag
        new objects by about a minute; to be verified in test mode.)"""
        ...

    def fetch_payment_method(self, ref: str) -> PaymentMethodState:
        """The current state of a saved payment method (contract-gaps 12): what checkout saves
        and what payment-method events apply. ``ObjectGone`` if the processor has none."""
        ...

    def verify_webhook(self, raw_body: bytes, headers: Mapping[str, str]) -> ProviderEvent:
        """Check the signature on the exact raw body with the church's webhook secret and
        return the event, or raise ``WebhookRejected``. There is no way to skip this
        (ENGINEERING-STANDARDS S19). Header names are matched case-insensitively."""
        ...

    def fetch_event_object(self, event: ProviderEvent) -> ProviderObject:
        """Fetch the current state of ``event.object_ref`` from the processor."""
        ...

    def list_events_since(self, cursor: str | None) -> Iterable[ProviderEvent]:
        """Events after the event id ``cursor`` (all retained events if ``None``), oldest
        first. Used by the catch-up job to fill in missed webhooks; the job keeps its place
        in ``provider_accounts.events_cursor``. Raises ``CursorExpired`` for a cursor the
        processor no longer keeps. One event it cannot read never fails the page: it comes
        back as ``OTHER`` (``ProviderEvent`` docstring)."""
        ...

    def list_payouts(self, since: date) -> Iterable[PayoutSummary]:
        """Payouts arriving on or after ``since``, oldest first. Reads only."""
        ...

    def list_payout_lines(self, payout_ref: str) -> Iterable[PayoutLine]:
        """Every line of one payout. Reads only."""
        ...

    def detach_payment_method(self, ref: str) -> None:
        """Remove a saved payment method from the customer (the giver removed it). Moves no
        money. Repeating it for an already detached method is not an error."""
        ...


class WebhookVerifier(Protocol):
    """Checks one account's webhook signatures and nothing else (decision 32). Opening the
    webhook secret to check a signature is **not** an audit event; only binding the account
    to act (``ProviderFactory.provider_for_account``) is, and webhooks bind only after a
    signature checked."""

    def verify_webhook(self, raw_body: bytes, headers: Mapping[str, str]) -> ProviderEvent: ...


def setup_idempotency_key_for(schedule_id: object) -> str:
    """The idempotency key of a set-up-only checkout for a schedule."""
    return f"schedule-{schedule_id}-setup"


def customer_idempotency_key_for(giver_id: object) -> str:
    """The idempotency key of a giver's processor customer (decision 5): one giver, one key,
    so two pages opened at once get the same customer."""
    return f"giver-{giver_id}-customer"


# --- Getting a church's provider (P04 builds it; P05 to P08 use it) -----------------------


@dataclass(frozen=True, slots=True)
class BoundProvider:
    """A provider bound to one of the church's processor accounts, with that account's id
    (``gifts.provider_account_id``, ``gift_attempts.provider_account_id``,
    ``payouts.provider_account_id``)."""

    account_id: ProviderAccountId
    processor: ProcessorName
    mode: ProviderMode
    provider: PaymentProvider


@dataclass(frozen=True, slots=True)
class ProbedAccount:
    """What ``ProviderAccountsApi.probe`` found, for ``activate_probed`` (R5: the probe runs
    with no transaction open, between the two). ``proof`` is set only by the providers
    package, so a hand-made "safe" result is refused."""

    tenant_id: TenantId
    account_id: ProviderAccountId
    capabilities: Capabilities
    account_ref: str | None
    proof: object = field(default=None, repr=False, compare=False)


class ProviderFactory(Protocol):
    """Builds ``PaymentProvider`` objects for a church. Implemented by P04
    (``providers.factory``), constructed once at start-up with the ``KeyVault``, the
    ``Clock`` and (in tests) a ``FakeProvider`` registry; every other package receives it.

    It is the only code that opens a church's sealed key and webhook secret (S7); each
    ``provider_for``/``provider_for_account`` call writes an audit entry
    ``provider.key_opened`` (data ``processor``, ``mode``, ``provider_account_id``,
    ``key_version``, ``purpose``; ``contracts.audit.AUDIT_ACTIONS``) in the caller's
    transaction. ``verifier_for_account`` writes none.

    **Payout pulls and the self-check visit every non-pending account** of the church with
    ``provider_for_account`` (contract-gaps 37), not only the active one: a replaced account's
    last payouts must still be matched. The Stripe library's logger is set to WARNING or above
    when the factory is built (decision 30).
    """

    def provider_for(self, tenant_id: TenantId, conn: Conn) -> BoundProvider:
        """The church's **active** account (there is at most one). ``conn`` is that church's
        ``tenant_tx``. Raises ``SwitchedOff`` if the church has no active account. Use it to
        start anything new: a checkout, a scheduled charge, a payout pull."""
        ...

    def provider_for_account(
        self, tenant_id: TenantId, conn: Conn, account_id: ProviderAccountId
    ) -> BoundProvider:
        """A named account of the church, whatever its status: for webhooks (which name the
        account in their address), for resolving an attempt made on an account since
        replaced, and for reading an old gift's payment. Raises ``NotFound`` if the church
        has no such account. Never used to start a new charge."""
        ...

    def verifier_for_account(
        self, tenant_id: TenantId, conn: Conn, account_id: ProviderAccountId
    ) -> WebhookVerifier:
        """Open only the named account's webhook secret, to check a signature. No API key is
        opened and no audit entry is written (decision 32). ``NotFound`` if none."""
        ...

    def accounts_to_visit(self, conn: Conn) -> list[ProviderAccountId]:
        """Every account of the church that is not ``pending`` (active and disabled), for
        payout pulls, the self-check and catch-up (contract-gaps 37)."""
        ...


@dataclass(frozen=True, slots=True)
class AccountStatus:
    """A processor account as the set-up checklist shows it (join note item 7): its id,
    processor, mode, status and whether its webhook secret is stored; never the key, the
    secret or anything sealed."""

    id: ProviderAccountId
    processor: str
    mode: str
    status: str
    has_webhook_secret: bool


class ProviderAccountsApi(Protocol):
    """A church's processor accounts (P04, ``providers.accounts``): the only writer of
    ``provider_accounts``, except the catch-up columns ``events_cursor`` and
    ``events_caught_up_at``, which P07 moves. P01's settings screen and I1's command line
    call it after ``decide`` allowed ``MANAGE_PROCESSOR``."""

    def add_account(
        self,
        conn: Conn,
        *,
        processor: ProcessorName,
        mode: ProviderMode,
        api_key: str,
        webhook_secret: str | None = None,
        at: datetime,
    ) -> ProviderAccountId:
        """Seal and store a new ``pending`` account. Refuses (``InvalidInput``) any key that
        ``classify_key`` does not call restricted, and a key whose mode differs from
        ``mode``. The key and secret are never logged or returned. The webhook secret may
        come later (``set_webhook_secret``): Stripe issues it only once the endpoint, whose
        address holds this account's id, is registered (contract-gaps 14)."""
        ...

    def set_webhook_secret(
        self, conn: Conn, account_id: ProviderAccountId, secret: str, *, at: datetime
    ) -> None:
        """Seal and store the webhook secret of a ``pending`` account, once. The database
        refuses an ``active`` account without one (migration 0002)."""
        ...

    def probe(
        self, pool: Pool, tenant_id: TenantId, account_id: ProviderAccountId
    ) -> ProbedAccount:
        """Step one of activating a ``pending`` account (R5, review P04-16): in a short
        ``tenant_tx`` of its own, check the account is ``pending`` with its webhook secret
        (``Conflict`` otherwise, before any key is opened), open its key (the factory's audit
        entry is committed with it), then run ``probe_capabilities`` with **no transaction
        open**. Nothing about the account is stored; ``activate_probed`` does that."""
        ...

    def activate_probed(
        self,
        conn: Conn,
        probed: ProbedAccount,
        *,
        at: datetime,
        by: Principal | None = None,
    ) -> Capabilities:
        """Step two, in the caller's ``tenant_tx`` of the same church: lock the account, check
        it is still ``pending``, store the probe's result (and the probed ``account_ref``).
        If ``Capabilities.is_usable`` and the mode matches, make the account ``active``
        (disabling the previous active one in the same transaction) **only** when that may
        be done at once: the church's first account ever, or a new key for the processor
        account it already uses (hardening fix A item 1; migration 0009 refuses anything
        else). Otherwise the account stays ``pending`` for the change rules
        (``tenancy.changes``). Refuses (``InvalidInput``) a ``ProbedAccount`` that ``probe``
        did not make, or one for another church. ``credential_version`` stays 1: one
        restricted key per account (decision D36). ``by``: the officer who asked."""
        ...

    def reprobe(
        self, pool: Pool, tenant_id: TenantId, account_id: ProviderAccountId, *, at: datetime
    ) -> Capabilities:
        """Probe an ``active`` account again (daily and at start-up; review P04-6), with its
        own transactions and none open during the probe (R5). If it is no longer safe the
        account is set ``pending``, the church ``pending`` too, and the officers alerted
        (``AlertCode.PROVIDER_KEY_UNSAFE``)."""
        ...

    def account_statuses(self, conn: Conn) -> list[AccountStatus]:
        """The church's accounts, oldest first (the settings screen, after ``decide``)."""
        ...

    def disable_account(self, conn: Conn, account_id: ProviderAccountId, *, at: datetime) -> None:
        """An active church must first be set ``pending`` (or have another account made
        active in the same transaction); the database checks at commit."""
        ...
