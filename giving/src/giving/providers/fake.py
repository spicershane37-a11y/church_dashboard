# SPDX-License-Identifier: AGPL-3.0-or-later
"""``FakeProvider``: a complete in-memory processor for tests (BUILD.md 4.4, D11).

It implements ``contracts.provider.PaymentProvider`` and ``contracts.fake_provider.
FakeProviderControl`` and behaves like Stripe wherever our program could notice the
difference:

* **Idempotency** (``FAKE_BEHAVES_LIKE_STRIPE``). Keys are kept per account, across every
  endpoint, for ``IDEMPOTENCY_KEPT`` (24 hours) after first use. A repeated ``charge_saved``
  or ``create_checkout`` with the same key and the identical request returns the first
  answer and charges nothing. The same key with a different request, or a key first used
  on the other endpoint, is refused by the processor; for a charge that reads as
  ``OutcomeUnknown`` (the first request did run, as ``StripeProvider`` reads Stripe's
  ``idempotency_error``), for a checkout as ``ProviderError``. A ``server_error`` is stored
  under its key and replayed (``OutcomeUnknown`` again) until the key is forgotten. After
  that a replay **charges again**, as Stripe may. A key whose first request is still
  running (``slow_answer``) answers ``OutcomeUnknown``. A request that never arrived
  (``unavailable``, ``timeout_no_charge``) leaves no key behind, so its replay performs it,
  consuming the next queued script.
* **Every payment carries its attempt** (``attempt_reference``) and is found by it with
  ``find_payment_for_attempt``, only if it was created at or after ``created_after``; a
  payment that has not landed yet is not found.
* **Shapes as Stripe sends them.** A saved method's state has no mandate (the checkout
  result has it, contract-gaps 10); an object it does not have is ``ObjectGone``; detaching
  a method it never saw is ``ProviderError`` (Stripe's 404); a bank refund is ``pending``
  before it succeeds; a bank debit that fails before it succeeded
  (``bank_fails_before_success``) is ``failed`` although a credit and its reversal were
  booked; a dispute inquiry takes no money; an event about an object with no id is ``other``
  (``emit_objectless_event``); a catch-up cursor it does not know is ``CursorExpired``.
* **Faults** (``inject``): the next calls of one kind fail the way Stripe's would
  (``contracts.fake_provider.Fault``).
* **Events** are Stripe-shaped bodies, signed with the account's webhook secret in Stripe's
  scheme (``providers.signature``) at the moment they are taken, and verified the same way.
  They carry ids only, so a handler must fetch the object, as with Stripe.
* **Retries on one checkout page reuse its payment**, as a Checkout Session reuses its
  PaymentIntent; a giver who pays in two tabs makes two sessions and two payments
  (``pay_twice``).
* **Money**: card fees at 2.9% + 30 cents, bank debits 0.8% capped at $5.00 (Stripe's
  standard US prices; ``card_rate`` and ``bank_rate`` change them), half a cent rounding up.
  A dispute takes a $15.00 fee. Each money movement becomes a balance line that the next
  ``add_payout`` pays out.

Nothing happens on its own. Time-based steps (a bank debit settling, a return, a dispute, a
late fee, a payout arriving, a page expiring) are done by ``advance()`` once the shared
clock has been moved past them.

**Scripts** (``contracts.fake_provider``). Each saved charge, and each payment made on a
checkout page without its own ``script``, consumes the next queued ``ChargeScript``; an
empty queue means ``succeed``. ``succeed`` with a bank account means "processing, then
succeeded after ``settle_after``" (bank debits never succeed at once).
``requires_action`` and the ``bank_*``/``succeeds_then_returned`` scenarios need a card and
a bank account respectively; ``unavailable``, ``timeout_*`` and ``slow_answer`` are about a
call, so they cannot script a hosted page. A script that cannot happen raises
``InvalidInput``: a test mistake, not a processor answer.

**Adopted payment methods.** A saved charge naming a payment method the fake has never seen
adopts it as the named customer's (so rows built by the test factories work); a known
method must belong to the customer, match the kind and mandate, and not be detached, or the
call is refused like Stripe's ``400``. A detach does not adopt: Stripe answers 404 for a
method it does not have.
"""

from __future__ import annotations

import hashlib
import heapq
import itertools
import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Final

from giving.contracts.fake_provider import ChargeScript, EventOrder, Fault, Scenario, SignedEvent
from giving.contracts.provider import (
    ALL_MONEY_ROUTES,
    Capabilities,
    CardBrand,
    ChargeResult,
    ChargeStatus,
    CheckoutMode,
    CheckoutRedirect,
    CheckoutRequest,
    CheckoutResult,
    CheckoutStatus,
    CursorExpired,
    DisputeState,
    DisputeStatus,
    FailureCode,
    Funding,
    KeyKind,
    LookupResult,
    MethodKind,
    ObjectGone,
    OutcomeUnknown,
    PaymentLookup,
    PaymentMethodState,
    PaymentState,
    PaymentStatus,
    PayoutLine,
    PayoutLineCategory,
    PayoutStatus,
    PayoutSummary,
    ProviderError,
    ProviderEvent,
    ProviderObject,
    ProviderObjectKind,
    ProviderUnavailable,
    RefundState,
    RefundStatus,
    SavedChargeRequest,
)
from giving.core.clock import Clock
from giving.core.errors import Conflict, InvalidInput
from giving.core.money import BasisPoints, Cents, SignedCents, fee_for
from giving.providers import signature
from giving.providers.events import event_from_json, parse_event_body

# VERIFY-WITH-STRIPE: 21 - Stripe keeps a key at least this long, beyond the 20-hour replay
# window the resolver uses.
IDEMPOTENCY_KEPT: Final = timedelta(hours=24)
CHECKOUT_LIFETIME: Final = timedelta(hours=24)
PAYOUT_ARRIVES_AFTER: Final = timedelta(days=2)
DISPUTE_FEE: Final = Cents(1500)

type Rate = tuple[BasisPoints, Cents, Cents | None]
CARD_RATE: Final[Rate] = (BasisPoints(290), Cents(30), None)
BANK_RATE: Final[Rate] = (BasisPoints(80), Cents(0), Cents(500))

_CALL_ONLY: Final = frozenset(
    {
        Scenario.UNAVAILABLE,
        Scenario.TIMEOUT_AFTER_CHARGE,
        Scenario.TIMEOUT_NO_CHARGE,
        Scenario.SLOW_ANSWER,
        Scenario.SERVER_ERROR,
    }
)
_BANK_ONLY: Final = frozenset(
    {
        Scenario.BANK_SETTLES,
        Scenario.BANK_FAILS,
        Scenario.BANK_FAILS_BEFORE_SUCCESS,
        Scenario.SUCCEEDS_THEN_RETURNED,
    }
)
_CARD_ONLY: Final = frozenset({Scenario.REQUIRES_ACTION, Scenario.SUCCEEDS_THEN_INQUIRY})
_NOT_FINAL: Final = frozenset({PaymentStatus.FAILED, PaymentStatus.REQUIRES_ACTION})
"""A payment that failed or needs the giver can still be confirmed and succeed, as at Stripe,
until it is canceled (``cancel_payment``, ``confirm_later``)."""
_BANK_FAILURES: Final = frozenset({Scenario.BANK_FAILS, Scenario.BANK_FAILS_BEFORE_SUCCESS})
_FETCHES: Final = frozenset(
    {"fetch_checkout", "fetch_payment", "fetch_payment_method", "fetch_event_object"}
)
_NACHA: Final = {
    FailureCode.INSUFFICIENT_FUNDS: "R01",
    FailureCode.ACCOUNT_CLOSED: "R02",
    FailureCode.NO_ACCOUNT: "R03",
    FailureCode.INVALID_ACCOUNT: "R04",
    FailureCode.DEBIT_NOT_AUTHORIZED: "R10",
    FailureCode.AUTHORIZATION_REVOKED: "R07",
    FailureCode.PAYMENT_STOPPED: "R08",
    FailureCode.ACCOUNT_FROZEN: "R16",
}

_numbers = itertools.count(1)


def _new_ref(prefix: str) -> str:
    """A fake processor id, unique in the process: ``pi_FAKE00000001``."""
    return f"{prefix}_FAKE{next(_numbers):08d}"


def safe_capabilities(*, livemode: bool = False) -> Capabilities:
    """What a correctly made restricted key proves: no money-moving power, can take gifts."""
    return Capabilities(
        can_refund=False,
        can_payout=False,
        can_transfer=False,
        can_edit_bank=False,
        can_create_payments=True,
        key_kind=KeyKind.RESTRICTED,
        livemode=livemode,
        refused_routes=ALL_MONEY_ROUTES,
    )


# --- The fake processor's own records -------------------------------------------------------


@dataclass(slots=True)
class _Method:
    ref: str
    customer_ref: str | None
    kind: MethodKind
    card_brand: CardBrand | None
    funding: Funding
    mandate_ref: str | None
    attached: bool
    verified: bool = True
    fingerprint: str = ""

    def state(self) -> PaymentMethodState:
        """As Stripe's PaymentMethod: no mandate (it lives on the checkout's payment or
        SetupIntent, contract-gaps 10)."""
        bank = self.kind is MethodKind.BANK
        return PaymentMethodState(
            payment_method_ref=self.ref,
            customer_ref=self.customer_ref,
            kind=self.kind,
            card_brand=None if bank else self.card_brand,
            bank_name="FAKE TEST BANK" if bank else None,
            last4="6789" if bank else "4242",
            funding=Funding.UNKNOWN if bank else self.funding,
            mandate_ref=None,
            usable=self.attached,
            verified=self.verified,
        )


@dataclass(slots=True)
class _Payment:
    ref: str
    amount: Cents
    reference: str | None
    attempt_reference: str | None
    customer_ref: str | None
    method: _Method
    created_at: datetime
    script: ChargeScript
    checkout_ref: str | None = None
    charge_ref: str = ""
    status: PaymentStatus = PaymentStatus.PROCESSING
    failure_code: FailureCode | None = None
    processor_code: str | None = None
    returned: bool = False
    fee: Cents | None = None
    fee_separately: bool = False
    succeeded_at: datetime | None = None

    def state(self) -> PaymentState:
        card = self.method.kind is MethodKind.CARD
        return PaymentState(
            payment_ref=self.ref,
            status=self.status,
            amount_cents=self.amount,
            reference=self.reference,
            attempt_reference=self.attempt_reference,
            customer_ref=self.customer_ref,
            payment_method_ref=self.method.ref,
            method_kind=self.method.kind,
            created_at=self.created_at,
            failure_code=self.failure_code,
            processor_code=self.processor_code,
            returned_after_success=self.returned,
            succeeded_at=self.succeeded_at,
            fee_cents=self.fee,
            fee_billed_separately=self.fee_separately,
            card_brand=self.script.card_brand if card else None,
            card_country=self.script.card_country if card else None,
            funding=self.script.funding if card else None,
            fingerprint=self.method.fingerprint or None,
        )

    def result(self) -> ChargeResult:
        if self.status is PaymentStatus.SUCCEEDED:
            return ChargeResult(ChargeStatus.SUCCEEDED, self.ref)
        if self.status is PaymentStatus.PROCESSING:
            return ChargeResult(ChargeStatus.PROCESSING, self.ref)
        status = (
            ChargeStatus.REQUIRES_ACTION
            if self.status is PaymentStatus.REQUIRES_ACTION
            else ChargeStatus.FAILED
        )
        return ChargeResult(
            status, self.ref, self.failure_code or FailureCode.OTHER, self.processor_code
        )


@dataclass(slots=True)
class _Checkout:
    ref: str
    request: CheckoutRequest
    expires_at: datetime
    customer_ref: str | None
    status: CheckoutStatus = CheckoutStatus.OPEN
    payment: _Payment | None = None
    method: _Method | None = None
    setup_succeeded: bool = False  # set-up mode: the SetupIntent's own status, at completion

    def result(self) -> CheckoutResult:
        """Readiness as ``providers.stripe_shapes.checkout_result`` maps a session (fix-round-2
        C7): a complete payment-mode session whose payment succeeded or is processing, or a
        complete set-up session whose set-up succeeded (a bank account awaiting
        micro-deposits leaves it needing action). Never the method's own flag."""
        complete = self.status is CheckoutStatus.COMPLETE
        method = self.method if complete else None
        payment_mode = self.request.mode is CheckoutMode.PAYMENT
        if payment_mode:
            ready = self.payment is not None and self.payment.status in {
                PaymentStatus.SUCCEEDED,
                PaymentStatus.PROCESSING,
            }
        else:
            ready = self.setup_succeeded
        ready = complete and ready
        return CheckoutResult(
            checkout_ref=self.ref,
            reference=self.request.reference,
            mode=self.request.mode,
            status=self.status,
            amount_cents=self.request.amount_cents,
            payment_ref=self.payment.ref if complete and payment_mode and self.payment else None,
            payment_method_ref=None if method is None else method.ref,
            customer_ref=self.customer_ref,
            method_kind=None if method is None else method.kind,
            mandate_ref=None if method is None else method.mandate_ref,
            method_ready=ready,
        )


@dataclass(slots=True)
class _Line:
    ref: str
    category: PayoutLineCategory
    gross: int
    fee: int
    payment_ref: str | None
    source_ref: str | None
    created_at: datetime
    separately: bool = False
    separate_fee: int = 0

    def line(self, payout_ref: str) -> PayoutLine:
        return PayoutLine(
            line_ref=self.ref,
            payout_ref=payout_ref,
            category=self.category,
            gross_cents=SignedCents(self.gross),
            fee_cents=SignedCents(self.fee),
            net_cents=SignedCents(self.gross - self.fee),
            payment_ref=self.payment_ref,
            source_ref=self.source_ref,
            fee_billed_separately=self.separately,
            created_at=self.created_at,
        )


@dataclass(slots=True)
class _Payout:
    summary: PayoutSummary
    lines: list[_Line]


class _ServerError:
    """The answer a key keeps after a 5xx: Stripe replays it (``Scenario.SERVER_ERROR``)."""


SERVER_ERROR_KEPT: Final = _ServerError()

type _Answer = ChargeResult | CheckoutRedirect | _ServerError | str


@dataclass(frozen=True, slots=True)
class _CustomerRequest:
    """A ``create_customer`` call, as its idempotency key remembers it."""

    reference: str


@dataclass(slots=True)
class _Kept:
    """What an idempotency key remembers: the request, its answer (``None`` while the first
    request is still running), and when it was first used."""

    request: SavedChargeRequest | CheckoutRequest | _CustomerRequest
    answer: _Answer | None
    at: datetime


class _KeyMisused(Exception):  # noqa: N818 - internal, never leaves the fake
    """The key was first used with another request: other parameters, or another endpoint
    (a charge request never equals a checkout request, so one comparison covers both)."""


class _Keys:
    """Idempotency keys as Stripe keeps them: one store per account, across every endpoint,
    for ``IDEMPOTENCY_KEPT`` after first use."""

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._kept: dict[str, _Kept] = {}

    def find(
        self, key: str, request: SavedChargeRequest | CheckoutRequest | _CustomerRequest
    ) -> _Kept | None:
        cutoff = self._clock.now() - IDEMPOTENCY_KEPT
        self._kept = {k: kept for k, kept in self._kept.items() if kept.at > cutoff}
        kept = self._kept.get(key)
        if kept is not None and kept.request != request:
            raise _KeyMisused
        return kept

    def keep(
        self,
        key: str,
        request: SavedChargeRequest | CheckoutRequest | _CustomerRequest,
        answer: _Answer | None,
    ) -> _Kept:
        kept = _Kept(request, answer, self._clock.now())
        self._kept[key] = kept
        return kept


@dataclass(slots=True)
class _Event:
    event: ProviderEvent
    body: bytes


@dataclass(order=True, slots=True)
class _Step:
    due: datetime
    seq: int
    action: Callable[[], None] = field(compare=False)


# --- The provider ---------------------------------------------------------------------------


class FakeProvider:
    """``PaymentProvider`` and ``FakeProviderControl`` in memory (module docstring)."""

    def __init__(
        self,
        clock: Clock,
        *,
        account_ref: str,
        webhook_secret: str | None,
        livemode: bool = False,
        capabilities: Capabilities | None = None,
        card_rate: Rate = CARD_RATE,
        bank_rate: Rate = BANK_RATE,
    ) -> None:
        self._clock = clock
        self.account_ref = account_ref
        self._webhook_secret = webhook_secret
        self.livemode = livemode
        self._capabilities = capabilities or safe_capabilities(livemode=livemode)
        self._rates = {MethodKind.CARD: card_rate, MethodKind.BANK: bank_rate}
        self._calls: list[str] = []
        self._scripts: list[ChargeScript] = []
        self._keys = _Keys(clock)
        self._faults: dict[Fault, int] = {}
        self._steps: list[_Step] = []
        self._step_numbers = itertools.count()
        self._methods: dict[str, _Method] = {}
        self._payments: dict[str, _Payment] = {}
        self._checkouts: dict[str, _Checkout] = {}
        self._refunds: dict[str, RefundState] = {}
        self._disputes: dict[str, DisputeState] = {}
        self._payouts: dict[str, _Payout] = {}
        self._balance: list[_Line] = []
        self._log: list[_Event] = []
        self._undelivered: list[_Event] = []

    def __repr__(self) -> str:
        return f"FakeProvider(account_ref={self.account_ref!r}, webhook_secret=<hidden>)"

    # --- FakeProviderControl ----------------------------------------------------------------

    @property
    def calls(self) -> list[str]:
        return list(self._calls)

    def script_charges(self, *steps: ChargeScript) -> None:
        self._scripts.extend(steps)

    def set_capabilities(self, capabilities: Capabilities) -> None:
        self._capabilities = capabilities

    def inject(self, fault: Fault, *, times: int = 1) -> None:
        """The next ``times`` calls of the kind ``fault`` names fail that way:
        ``checkout_create_*`` the next ``create_checkout``; ``lookup_cannot_tell`` the next
        ``find_payment_for_attempt``; ``fetch_*`` the next ``fetch_checkout``,
        ``fetch_payment``, ``fetch_payment_method`` or ``fetch_event_object``;
        ``key_revoked`` the next call of any kind that uses the key (Stripe's 401; checking
        a webhook signature does not); ``list_events_cursor_expired`` the next
        ``list_events_since`` given a cursor; ``bank_unverified`` the next bank account a
        checkout page saves."""
        if isinstance(times, bool) or not isinstance(times, int) or times < 1:
            raise InvalidInput("a fault applies to at least one call")
        self._faults[fault] = self._faults.get(fault, 0) + times

    def emit_objectless_event(self, event_type: str = "balance.available") -> str:
        """A signed event about an object with no id (Stripe's Balance), decision 31."""
        if not event_type or event_type != event_type.strip():
            raise InvalidInput("an event type is a non-empty word")
        return self._emit_body(event_type, {"object": "balance", "livemode": self.livemode})

    def fail_payout(self, payout_ref: str) -> None:
        """The bank refuses a payout (decision 8): it becomes ``failed`` (``payout.failed``)
        and its money comes back to the balance as a ``payout_reversal`` line naming it,
        paid out again in the next ``add_payout``."""
        payout = self._payouts.get(payout_ref)
        if payout is None:
            raise InvalidInput("no such payout")
        if payout.summary.status in {PayoutStatus.FAILED, PayoutStatus.CANCELED}:
            raise Conflict("the payout has already failed or been cancelled")
        payout.summary = replace(payout.summary, status=PayoutStatus.FAILED)
        self._balance.append(
            _Line(
                _new_ref("txn"),
                PayoutLineCategory.PAYOUT_REVERSAL,
                payout.summary.amount_cents,
                0,
                None,
                payout_ref,
                self._clock.now(),
            )
        )
        self._emit("payout.failed", "payout", payout_ref)

    def add_reserve(self, amount_cents: int) -> None:
        """Money held back (negative) or released (positive): a ``reserve`` line."""
        if isinstance(amount_cents, bool) or not isinstance(amount_cents, int) or not amount_cents:
            raise InvalidInput("a reserve is a whole number of cents, not zero")
        self._balance.append(
            _Line(
                _new_ref("txn"),
                PayoutLineCategory.RESERVE,
                amount_cents,
                0,
                None,
                None,
                self._clock.now(),
            )
        )

    def complete_checkout(
        self,
        checkout_ref: str,
        *,
        method_kind: MethodKind,
        script: ChargeScript | None = None,
        pay_twice: bool = False,
    ) -> CheckoutResult:
        session = self._open_session(checkout_ref)
        if method_kind not in session.request.method_kinds:
            raise InvalidInput("the page did not offer that kind of payment method")
        customer = session.customer_ref or _new_ref("cus")
        session.customer_ref = customer
        amount = session.request.amount_cents
        if amount is None:  # a set-up page: save the method, no money, no script consumed
            if pay_twice:
                raise InvalidInput("a set-up page takes no payment")
            self._complete(
                session, self._new_method(customer, method_kind, script or ChargeScript())
            )
            return session.result()
        chosen = script or self._next_script()
        self._check_script(chosen, method_kind, on_page=True)
        method = self._new_method(customer, method_kind, chosen)
        payment = self._start_payment(
            amount, session.request, method, chosen, checkout=session, existing=session.payment
        )
        session.payment = payment
        if method.verified and payment.status in {
            PaymentStatus.FAILED,
            PaymentStatus.REQUIRES_ACTION,
        }:
            return session.result()  # the giver is still on the page
        self._complete(session, method)
        if pay_twice:
            self._pay_in_second_tab(session, amount, customer, method_kind, chosen)
        return session.result()

    def expire_checkout(self, checkout_ref: str) -> None:
        session = self._checkouts.get(checkout_ref)
        if session is None:
            raise InvalidInput("no such checkout page")
        if session.status is CheckoutStatus.COMPLETE:
            raise Conflict("a completed checkout page cannot expire")
        if session.status is CheckoutStatus.OPEN:
            self._expire(session)

    def advance(self) -> None:
        now = self._clock.now()
        for session in list(self._checkouts.values()):
            if session.status is CheckoutStatus.OPEN and session.expires_at <= now:
                self._expire(session)
        while self._steps and self._steps[0].due <= now:
            heapq.heappop(self._steps).action()

    def take_events(
        self, order: EventOrder = EventOrder.AS_HAPPENED, *, seed: int = 0
    ) -> list[SignedEvent]:
        events, self._undelivered = self._undelivered, []
        if order is EventOrder.REVERSED:
            events.reverse()
        elif order is EventOrder.EACH_TWICE:
            events = [e for e in events for _ in range(2)]
        elif order is EventOrder.SHUFFLED:
            # By position, not by id: the same seed gives the same order in every run.
            ranks = [hashlib.sha256(f"{seed}|{n}".encode()).digest() for n in range(len(events))]
            events = [e for _, e in sorted(zip(ranks, events, strict=True), key=lambda p: p[0])]
        now = self._clock.now()
        return [
            SignedEvent(
                event_id=e.event.event_id,
                body=e.body,
                headers=signature.sign(e.body, self._webhook_secret or "", at=now),
            )
            for e in events
        ]

    def add_payout(self, *, fees_billed_separately: bool = False) -> str:
        lines, self._balance = self._balance, []
        now = self._clock.now()
        if fees_billed_separately:
            lump = sum(line.separate_fee for line in lines)
            if lump:
                lines.append(
                    _Line(_new_ref("txn"), PayoutLineCategory.FEE, -lump, 0, None, None, now, True)
                )
        if not lines:
            raise Conflict("there is no balance to pay out")
        amount = sum(line.gross - line.fee for line in lines)
        ref = _new_ref("po")
        lines.append(_Line(_new_ref("txn"), PayoutLineCategory.PAYOUT, -amount, 0, None, ref, now))
        arrival = (now + PAYOUT_ARRIVES_AFTER).date()
        summary = PayoutSummary(
            payout_ref=ref,
            amount_cents=SignedCents(amount),
            arrival_date=arrival,
            status=PayoutStatus.PENDING,
            created_at=now,
            automatic=True,
        )
        self._payouts[ref] = _Payout(summary, lines)
        self._emit("payout.created", "payout", ref)
        self._at(datetime.combine(arrival, time(0), UTC), lambda: self._pay_out(ref))
        return ref

    # --- PaymentProvider ----------------------------------------------------------------------

    def probe_capabilities(self) -> Capabilities:
        self._enter("probe_capabilities")
        return self._capabilities

    def create_customer(self, *, reference: str, idempotency_key: str) -> str:
        """A new customer, or the same one for the same key and reference (as Stripe keeps
        keys); the same key for another reference is refused as Stripe's 400 is."""
        self._enter("create_customer")
        request = _CustomerRequest(reference)
        try:
            kept = self._keys.find(idempotency_key, request)
        except _KeyMisused:
            raise ProviderError("the idempotency key was used for another request") from None
        if kept is not None and isinstance(kept.answer, str):
            return kept.answer
        customer = _new_ref("cus")
        self._keys.keep(idempotency_key, request, customer)
        return customer

    def create_checkout(self, req: CheckoutRequest, *, idempotency_key: str) -> CheckoutRedirect:
        self._enter("create_checkout")
        if self._take(Fault.CHECKOUT_CREATE_UNAVAILABLE):
            raise ProviderUnavailable("the fake processor is unavailable")
        if self._take(Fault.CHECKOUT_CREATE_FAILS):
            raise ProviderError("the fake processor refused the checkout page")
        try:
            kept = self._keys.find(idempotency_key, req)
        except _KeyMisused:
            # Stripe's 400 idempotency_error, which StripeProvider reads as ProviderError.
            raise ProviderError("the idempotency key was used for another request") from None
        if kept is not None and isinstance(kept.answer, CheckoutRedirect):
            return kept.answer
        now = self._clock.now()
        expires_at = req.expires_at or now + CHECKOUT_LIFETIME
        if not now + timedelta(minutes=30) <= expires_at <= now + CHECKOUT_LIFETIME:
            raise ProviderError("a checkout page lasts from 30 minutes to 24 hours")
        customer = req.customer_ref
        if customer is None and req.mode is CheckoutMode.SETUP:
            customer = _new_ref("cus")  # set-up mode makes the customer first
        session = _Checkout(_new_ref("cs"), req, expires_at, customer)
        self._checkouts[session.ref] = session
        redirect = CheckoutRedirect(
            checkout_ref=session.ref,
            url=f"https://checkout.fake.test/pay/{session.ref}",
            expires_at=expires_at,
        )
        self._keys.keep(idempotency_key, req, redirect)
        return redirect

    def fetch_checkout(self, ref: str) -> CheckoutResult:
        self._enter_fetch("fetch_checkout")
        return self._session(ref).result()

    def charge_saved(self, req: SavedChargeRequest, *, idempotency_key: str) -> ChargeResult:
        self._enter("charge_saved")
        try:
            kept = self._keys.find(idempotency_key, req)
        except _KeyMisused:
            # The first request under this key did run: Stripe refuses this one with
            # idempotency_error, which StripeProvider reads as OutcomeUnknown (review P04-7).
            raise OutcomeUnknown(idempotency_key, "the key was used for another request") from None
        if kept is not None:
            if kept.answer is None:
                raise OutcomeUnknown(idempotency_key, "the first request is still running")
            if not isinstance(kept.answer, ChargeResult):
                raise OutcomeUnknown(idempotency_key, "the stored answer is a server error")
            return kept.answer
        script = self._next_script()
        if script.scenario is Scenario.UNAVAILABLE:
            raise ProviderUnavailable("the fake processor is unavailable")
        if script.scenario is Scenario.TIMEOUT_NO_CHARGE:
            raise OutcomeUnknown(idempotency_key, "timed out before the request arrived")
        self._check_script(script, req.method_kind, on_page=False)
        if script.scenario is Scenario.SERVER_ERROR:
            self._keys.keep(idempotency_key, req, SERVER_ERROR_KEPT)
            raise OutcomeUnknown(idempotency_key, "the processor answered with a server error")
        method = self._method_for(req, script)
        if script.scenario is Scenario.SLOW_ANSWER:
            slow = self._keys.keep(idempotency_key, req, None)
            landing = replace(script, scenario=Scenario.SUCCEED)

            def land() -> None:
                slow.answer = self._start_payment(req.amount_cents, req, method, landing).result()

            self._later(script.delay, land)
            raise OutcomeUnknown(idempotency_key, "no answer yet")
        payment = self._start_payment(req.amount_cents, req, method, script)
        self._keys.keep(idempotency_key, req, payment.result())
        if script.scenario is Scenario.TIMEOUT_AFTER_CHARGE:
            raise OutcomeUnknown(idempotency_key, "timed out after the charge was made")
        return payment.result()

    def fetch_payment(self, ref: str) -> PaymentState:
        self._enter_fetch("fetch_payment")
        return self._payment(ref).state()

    def cancel_payment(self, ref: str) -> PaymentState:
        """A failed or waiting payment becomes ``canceled`` (and says so in an event); a
        canceled one stays so; a succeeded or processing one is returned as it is."""
        self._enter("cancel_payment")
        if self._take(Fault.CANCEL_FAILS):
            raise ProviderError("the processor could not cancel the payment")
        payment = self._payment(ref)
        if payment.status in _NOT_FINAL:
            payment.status = PaymentStatus.CANCELED
            self._emit("payment_intent.canceled", "payment_intent", payment.ref)
        return payment.state()

    def confirm_later(self, payment_ref: str) -> PaymentState:
        payment = self._payment(payment_ref)
        if payment.status not in _NOT_FINAL:
            raise Conflict(f"a {payment.status.value} payment cannot be confirmed again")
        payment.failure_code = payment.processor_code = None
        self._succeed(payment)
        return payment.state()

    def find_payment_for_attempt(
        self, attempt_reference: str, *, customer_ref: str | None, created_after: datetime
    ) -> PaymentLookup:
        """Only payments created at or after ``created_after`` are found, as Stripe's
        ``created[gte]`` filter does."""
        self._enter("find_payment_for_attempt")
        if self._take(Fault.LOOKUP_CANNOT_TELL):
            return PaymentLookup(LookupResult.CANNOT_TELL)
        found = [
            p
            for p in self._payments.values()
            if p.attempt_reference == attempt_reference
            and p.created_at >= created_after
            and (customer_ref is None or p.customer_ref == customer_ref)
        ]
        if len(found) > 1:
            return PaymentLookup(LookupResult.CANNOT_TELL)
        if not found:
            return PaymentLookup(LookupResult.NOT_FOUND)
        return PaymentLookup(LookupResult.FOUND, found[0].state())

    def verify_webhook(self, raw_body: bytes, headers: Mapping[str, str]) -> ProviderEvent:
        self._calls.append("verify_webhook")  # a signature check does not use the key
        signature.verify(raw_body, headers, self._webhook_secret, now=self._clock.now())
        return parse_event_body(raw_body, livemode=self.livemode)

    def fetch_payment_method(self, ref: str) -> PaymentMethodState:
        """``ObjectGone`` for a method it does not have; no mandate (module docstring)."""
        self._enter_fetch("fetch_payment_method")
        return self._lookup(self._methods, ref).state()

    def fetch_event_object(self, event: ProviderEvent) -> ProviderObject:
        self._enter_fetch("fetch_event_object")
        kind, ref = event.object_kind, event.object_ref
        if kind is ProviderObjectKind.CHECKOUT:
            return ProviderObject(kind, ref, checkout=self._session(ref).result())
        if kind is ProviderObjectKind.PAYMENT:
            return ProviderObject(kind, ref, payment=self._payment(ref).state())
        if kind is ProviderObjectKind.PAYMENT_METHOD:
            return ProviderObject(
                kind, ref, payment_method=self._lookup(self._methods, ref).state()
            )
        if kind is ProviderObjectKind.REFUND:
            return ProviderObject(kind, ref, refund=self._lookup(self._refunds, ref))
        if kind is ProviderObjectKind.DISPUTE:
            return ProviderObject(kind, ref, dispute=self._lookup(self._disputes, ref))
        if kind is ProviderObjectKind.PAYOUT:
            return ProviderObject(kind, ref, payout=self._lookup(self._payouts, ref).summary)
        return ProviderObject(kind, ref)

    def list_events_since(self, cursor: str | None) -> Iterable[ProviderEvent]:
        self._enter("list_events_since")
        events = [e.event for e in self._log]
        if cursor is None:
            return events
        ids = [e.event_id for e in events]
        if self._take(Fault.LIST_EVENTS_CURSOR_EXPIRED) or cursor not in ids:
            raise CursorExpired("the processor no longer keeps the catch-up cursor")
        return events[ids.index(cursor) + 1 :]

    def list_payouts(self, since: date) -> Iterable[PayoutSummary]:
        self._enter("list_payouts")
        return [p.summary for p in self._payouts.values() if p.summary.arrival_date >= since]

    def list_payout_lines(self, payout_ref: str) -> Iterable[PayoutLine]:
        self._enter("list_payout_lines")
        return [line.line(payout_ref) for line in self._lookup(self._payouts, payout_ref).lines]

    def detach_payment_method(self, ref: str) -> None:
        """Repeating it is not an error; a method it never had is (Stripe's 404)."""
        self._enter("detach_payment_method")
        method = self._methods.get(ref)
        if method is None:
            raise ProviderError("the processor has no such payment method")
        if method.attached:
            method.attached = False
            method.customer_ref = None
            self._emit("payment_method.detached", "payment_method", ref)

    # --- internals: calls and faults ----------------------------------------------------------

    def _take(self, fault: Fault) -> bool:
        """Use up one of the calls ``fault`` was injected for, if any are left."""
        left = self._faults.get(fault, 0)
        if left:
            self._faults[fault] = left - 1
        return bool(left)

    def _enter(self, name: str) -> None:
        """Record a call that uses the key; a revoked key refuses it (Stripe's 401)."""
        self._calls.append(name)
        if self._take(Fault.KEY_REVOKED):
            raise ProviderError("the processor refused the key (revoked)")

    def _enter_fetch(self, name: str) -> None:
        self._enter(name)
        if self._take(Fault.FETCH_FAILS):
            raise ProviderError("the processor could not answer the read")
        if self._take(Fault.FETCH_GONE):
            raise ObjectGone("the processor has no such object")

    # --- internals: scripts, keys, records ------------------------------------------------

    def _next_script(self) -> ChargeScript:
        return self._scripts.pop(0) if self._scripts else ChargeScript()

    @staticmethod
    def _check_script(script: ChargeScript, kind: MethodKind, *, on_page: bool) -> None:
        if on_page and script.scenario in _CALL_ONLY:
            raise InvalidInput(f"{script.scenario.value} is about a call, not a checkout page")
        if script.scenario in _BANK_ONLY and kind is not MethodKind.BANK:
            raise InvalidInput(f"{script.scenario.value} needs a bank account")
        if script.scenario in _CARD_ONLY and kind is not MethodKind.CARD:
            raise InvalidInput(f"{script.scenario.value} needs a card")

    def _at(self, due: datetime, action: Callable[[], None]) -> None:
        heapq.heappush(self._steps, _Step(due, next(self._step_numbers), action))

    def _later(self, delay: timedelta, action: Callable[[], None]) -> None:
        self._at(self._clock.now() + delay, action)

    @staticmethod
    def _lookup[T](table: Mapping[str, T], ref: str) -> T:
        found = table.get(ref)
        if found is None:
            raise ObjectGone("no such object at the processor")
        return found

    def _session(self, ref: str) -> _Checkout:
        return self._lookup(self._checkouts, ref)

    def _payment(self, ref: str) -> _Payment:
        return self._lookup(self._payments, ref)

    def _open_session(self, ref: str) -> _Checkout:
        session = self._checkouts.get(ref)
        if session is None:
            raise InvalidInput("no such checkout page")
        if session.status is CheckoutStatus.OPEN and session.expires_at <= self._clock.now():
            self._expire(session)
        if session.status is not CheckoutStatus.OPEN:
            raise Conflict("the checkout page is no longer open")
        return session

    def _new_method(self, customer_ref: str, kind: MethodKind, script: ChargeScript) -> _Method:
        """A method saved on a checkout page; a bank account awaits micro-deposits when
        ``Fault.BANK_UNVERIFIED`` was injected."""
        bank = kind is MethodKind.BANK
        method = _Method(
            ref=_new_ref("pm"),
            customer_ref=customer_ref,
            kind=kind,
            card_brand=None if bank else script.card_brand,
            funding=Funding.UNKNOWN if bank else script.funding,
            mandate_ref=_new_ref("mandate") if bank else None,
            attached=True,
            verified=not (bank and self._take(Fault.BANK_UNVERIFIED)),
            fingerprint=script.fingerprint or _new_ref("fp"),
        )
        self._methods[method.ref] = method
        return method

    def _method_for(self, req: SavedChargeRequest, script: ChargeScript) -> _Method:
        method = self._methods.get(req.payment_method_ref)
        if method is None:  # adopted (module docstring)
            method = _Method(
                ref=req.payment_method_ref,
                customer_ref=req.customer_ref,
                kind=req.method_kind,
                card_brand=script.card_brand,
                funding=script.funding,
                mandate_ref=req.mandate_ref,
                attached=True,
                fingerprint=script.fingerprint or _new_ref("fp"),
            )
            self._methods[method.ref] = method
        if not method.attached or method.customer_ref != req.customer_ref:
            raise ProviderError("the payment method is not attached to this customer")
        if method.kind is not req.method_kind:
            raise ProviderError("the payment method is not of the kind asked for")
        if method.kind is MethodKind.BANK and method.mandate_ref != req.mandate_ref:
            raise ProviderError("the mandate does not belong to this payment method")
        return method

    # --- internals: what happens to money -----------------------------------------------------

    def _start_payment(
        self,
        amount: Cents,
        req: SavedChargeRequest | CheckoutRequest,
        method: _Method,
        script: ChargeScript,
        *,
        checkout: _Checkout | None = None,
        existing: _Payment | None = None,
    ) -> _Payment:
        if script.refund_cents is not None and not 0 < script.refund_cents <= amount:
            raise InvalidInput("refund_cents must be above zero and at most the payment")
        if existing is not None:  # another try on the same page: same payment, new charge
            payment = existing
            payment.method, payment.script = method, script
            payment.failure_code = payment.processor_code = None
            payment.succeeded_at = None
        else:
            payment = _Payment(
                ref=_new_ref("pi"),
                amount=amount,
                reference=req.reference,
                attempt_reference=req.attempt_reference,
                customer_ref=method.customer_ref,
                method=method,
                created_at=self._clock.now(),
                script=script,
                checkout_ref=None if checkout is None else checkout.ref,
            )
            self._payments[payment.ref] = payment
        payment.charge_ref = _new_ref("ch")
        scenario = script.scenario
        if not method.verified:  # micro-deposits first: no money moves until then
            payment.status = PaymentStatus.REQUIRES_ACTION
            self._emit("payment_intent.requires_action", "payment_intent", payment.ref)
        elif scenario is Scenario.DECLINE:
            code = script.failure_code or FailureCode.OTHER
            self._fail(payment, code, f"card_declined/{code.value}")
        elif scenario is Scenario.REQUIRES_ACTION:
            payment.status = PaymentStatus.REQUIRES_ACTION
            payment.failure_code = FailureCode.AUTHENTICATION_REQUIRED
            payment.processor_code = "authentication_required"
            self._emit("payment_intent.requires_action", "payment_intent", payment.ref)
        elif method.kind is MethodKind.BANK:
            payment.status = PaymentStatus.PROCESSING
            self._emit("payment_intent.processing", "payment_intent", payment.ref)
            self._later(script.settle_after, lambda: self._settle(payment))
        else:
            self._succeed(payment)
        return payment

    def _settle(self, payment: _Payment) -> None:
        if payment.script.scenario in _BANK_FAILURES:
            code = payment.script.failure_code or FailureCode.OTHER
            self._fail(payment, code, _NACHA.get(code, code.value))
            if payment.script.scenario is Scenario.BANK_FAILS_BEFORE_SUCCESS:
                self._failed_before_success(payment)
            self._checkout_event(payment, "checkout.session.async_payment_failed")
        else:
            self._succeed(payment)
            self._checkout_event(payment, "checkout.session.async_payment_succeeded")

    def _checkout_event(self, payment: _Payment, event_type: str) -> None:
        if payment.checkout_ref is not None:
            self._emit(event_type, "checkout.session", payment.checkout_ref)

    def _failed_before_success(self, payment: _Payment) -> None:
        """Stripe's shape for a debit credited to the pending balance and then failed
        (review P04-1): a credit and its reversal (``failure_balance_transaction``) in the
        balance, netting to nothing, and ``charge.failed``. The payment stays ``failed``."""
        # VERIFY-WITH-STRIPE: 1 - a debit failing before success books a credit and its
        # reversal, and sends charge.failed.
        self._line(PayoutLineCategory.CHARGE, payment.amount, 0, payment, payment.charge_ref)
        self._line(PayoutLineCategory.RETURN, -payment.amount, 0, payment, payment.charge_ref)
        self._charge_event("charge.failed", payment)

    def _fail(self, payment: _Payment, code: FailureCode, raw: str) -> None:
        payment.status = PaymentStatus.FAILED
        payment.failure_code, payment.processor_code = code, raw
        self._emit("payment_intent.payment_failed", "payment_intent", payment.ref)

    def _succeed(self, payment: _Payment) -> None:
        script = payment.script
        payment.status = PaymentStatus.SUCCEEDED
        payment.succeeded_at = self._clock.now()
        pct, fixed, cap = self._rates[payment.method.kind]
        fee = fee_for(payment.amount, pct, fixed, cap)
        self._emit("payment_intent.succeeded", "payment_intent", payment.ref)
        if script.fee_late:
            self._later(script.delay, lambda: self._set_fee(payment, fee))
        else:
            self._set_fee(payment, fee, quietly=True)
        follow_up = {
            Scenario.SUCCEEDS_THEN_RETURNED: self._return,
            Scenario.SUCCEEDS_THEN_DISPUTE_WON: self._dispute,
            Scenario.SUCCEEDS_THEN_DISPUTE_LOST: self._dispute,
            Scenario.SUCCEEDS_THEN_REFUNDED: self._refund,
            Scenario.SUCCEEDS_THEN_REFUND_FAILS: self._refund,
            Scenario.SUCCEEDS_THEN_INQUIRY: self._inquiry,
        }.get(script.scenario)
        if follow_up is not None:
            self._later(script.delay, lambda: follow_up(payment))

    def _set_fee(self, payment: _Payment, fee: Cents, *, quietly: bool = False) -> None:
        separately = payment.script.fee_billed_separately
        payment.fee = Cents(0) if separately else fee
        payment.fee_separately = separately
        self._balance.append(
            _Line(
                _new_ref("txn"),
                PayoutLineCategory.CHARGE,
                payment.amount,
                payment.fee,
                payment.ref,
                payment.charge_ref,
                self._clock.now(),
                separately,
                fee if separately else 0,
            )
        )
        if not quietly:
            self._charge_event("charge.updated", payment)

    def _charge_event(self, event_type: str, payment: _Payment) -> None:
        self._emit(event_type, "charge", payment.charge_ref, payment_intent=payment.ref)

    def _return(self, payment: _Payment) -> None:
        payment.returned = True
        payment.failure_code, payment.processor_code = FailureCode.INSUFFICIENT_FUNDS, "R01"
        self._line(PayoutLineCategory.RETURN, -payment.amount, 0, payment, payment.charge_ref)
        self._charge_event("charge.failed", payment)

    def _refund(self, payment: _Payment) -> None:
        """A card refund succeeds at once; a bank refund is ``pending`` and succeeds (or, for
        ``succeeds_then_refund_fails``, fails) ``delay`` later, as Stripe's do."""
        amount = payment.script.refund_cents or payment.amount
        bank = payment.method.kind is MethodKind.BANK
        refund = RefundState(
            refund_ref=_new_ref("re"),
            payment_ref=payment.ref,
            amount_cents=amount,
            status=RefundStatus.PENDING if bank else RefundStatus.SUCCEEDED,
            created_at=self._clock.now(),
        )
        self._refunds[refund.refund_ref] = refund
        self._line(PayoutLineCategory.REFUND, -amount, 0, payment, refund.refund_ref)
        self._charge_event("charge.refunded", payment)
        self._emit("refund.created", "refund", refund.refund_ref, payment_intent=payment.ref)
        if payment.script.scenario is Scenario.SUCCEEDS_THEN_REFUND_FAILS:
            self._later(payment.script.delay, lambda: self._refund_fails(payment, refund))
        elif bank:
            self._later(payment.script.delay, lambda: self._refund_settles(payment, refund))

    def _refund_settles(self, payment: _Payment, refund: RefundState) -> None:
        self._refunds[refund.refund_ref] = replace(refund, status=RefundStatus.SUCCEEDED)
        self._emit("refund.updated", "refund", refund.refund_ref, payment_intent=payment.ref)

    def _refund_fails(self, payment: _Payment, refund: RefundState) -> None:
        self._refunds[refund.refund_ref] = replace(refund, status=RefundStatus.FAILED)
        self._line(
            PayoutLineCategory.REFUND_FAILURE, refund.amount_cents, 0, payment, refund.refund_ref
        )
        self._emit("refund.failed", "refund", refund.refund_ref, payment_intent=payment.ref)

    def _dispute(self, payment: _Payment) -> None:
        dispute = DisputeState(
            dispute_ref=_new_ref("du"),
            payment_ref=payment.ref,
            amount_cents=payment.amount,
            status=DisputeStatus.OPEN,
            created_at=self._clock.now(),
        )
        self._disputes[dispute.dispute_ref] = dispute
        self._line(
            PayoutLineCategory.DISPUTE, -payment.amount, DISPUTE_FEE, payment, dispute.dispute_ref
        )
        self._dispute_event("charge.dispute.created", dispute)
        self._dispute_event("charge.dispute.funds_withdrawn", dispute)
        self._later(payment.script.delay, lambda: self._close_dispute(payment, dispute))

    def _close_dispute(self, payment: _Payment, dispute: DisputeState) -> None:
        won = payment.script.scenario is Scenario.SUCCEEDS_THEN_DISPUTE_WON
        closed = replace(dispute, status=DisputeStatus.WON if won else DisputeStatus.LOST)
        self._disputes[dispute.dispute_ref] = closed
        if won:
            self._line(
                PayoutLineCategory.DISPUTE_REVERSAL, payment.amount, 0, payment, dispute.dispute_ref
            )
            self._dispute_event("charge.dispute.funds_reinstated", closed)
        self._dispute_event("charge.dispute.closed", closed)

    def _inquiry(self, payment: _Payment) -> None:
        """An inquiry (Stripe ``warning_needs_response``): no money is taken, then it closes
        without a chargeback (``warning_closed``, read as won with no funds moved)."""
        dispute = DisputeState(
            dispute_ref=_new_ref("du"),
            payment_ref=payment.ref,
            amount_cents=payment.amount,
            status=DisputeStatus.INQUIRY,
            created_at=self._clock.now(),
            funds_withdrawn=False,
        )
        self._disputes[dispute.dispute_ref] = dispute
        self._dispute_event("charge.dispute.created", dispute)

        def close() -> None:
            closed = replace(dispute, status=DisputeStatus.WON)
            self._disputes[dispute.dispute_ref] = closed
            self._dispute_event("charge.dispute.closed", closed)

        self._later(payment.script.delay, close)

    def _dispute_event(self, event_type: str, dispute: DisputeState) -> None:
        self._emit(event_type, "dispute", dispute.dispute_ref, payment_intent=dispute.payment_ref)

    def _line(
        self,
        category: PayoutLineCategory,
        gross: int,
        fee: int,
        payment: _Payment,
        source_ref: str,
    ) -> None:
        self._balance.append(
            _Line(_new_ref("txn"), category, gross, fee, payment.ref, source_ref, self._clock.now())
        )

    def _pay_out(self, ref: str) -> None:
        payout = self._payouts[ref]
        payout.summary = replace(payout.summary, status=PayoutStatus.PAID)
        self._emit("payout.paid", "payout", ref)

    # --- internals: pages ---------------------------------------------------------------------

    def _complete(self, session: _Checkout, method: _Method) -> None:
        session.status = CheckoutStatus.COMPLETE
        session.method = method
        session.setup_succeeded = method.verified  # micro-deposits leave it requires_action
        self._emit("checkout.session.completed", "checkout.session", session.ref)
        self._emit("payment_method.attached", "payment_method", method.ref)

    def _expire(self, session: _Checkout) -> None:
        session.status = CheckoutStatus.EXPIRED
        self._emit("checkout.session.expired", "checkout.session", session.ref)

    def _pay_in_second_tab(
        self,
        first: _Checkout,
        amount: Cents,
        customer: str,
        kind: MethodKind,
        script: ChargeScript,
    ) -> None:
        """The giver opened the page twice and paid in both: a second session for the same
        reference, with its own payment carrying the same gift and attempt."""
        second = _Checkout(_new_ref("cs"), first.request, first.expires_at, customer)
        self._checkouts[second.ref] = second
        method = self._new_method(customer, kind, script)
        second.payment = self._start_payment(amount, first.request, method, script, checkout=second)
        self._complete(second, method)

    # --- internals: events --------------------------------------------------------------------

    def _emit(self, event_type: str, object_name: str, object_ref: str, **links: str) -> None:
        self._emit_body(event_type, {"id": object_ref, "object": object_name, **links})

    def _emit_body(self, event_type: str, data_object: dict[str, object]) -> str:
        now = self._clock.now()
        body = json.dumps(
            {
                "id": _new_ref("evt"),
                "object": "event",
                "type": event_type,
                "created": int(now.timestamp()),
                "livemode": self.livemode,
                "account": self.account_ref,
                "data": {"object": data_object},
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        event = event_from_json(json.loads(body))
        record = _Event(event, body)
        self._log.append(record)
        self._undelivered.append(record)
        return event.event_id
