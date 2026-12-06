# SPDX-License-Identifier: AGPL-3.0-or-later
"""How a test scripts ``FakeProvider`` (BUILD.md 4.4 and P04; review B1).

P04 builds ``giving.providers.fake.FakeProvider``: a complete in-memory processor that
implements ``contracts.provider.PaymentProvider`` **and** ``FakeProviderControl`` below. Tests
in P05 to P08 and I2 script it only with this vocabulary, so they can be written before P04
is merged (against a stub of ``FakeProviderControl``) and run unchanged after.

**Scripting.** Each saved charge consumes the next ``ChargeScript`` queued with
``script_charges`` (an empty queue means ``succeed``). Each hosted checkout is finished by the
test with ``complete_checkout`` or ``expire_checkout``, as a giver would. Nothing happens on
its own: time-based steps (a bank debit settling, a return arriving days later) happen when
the test moves the shared ``FakeClock`` and calls ``advance``. Every change produces events,
signed with the account's webhook secret exactly as the real processor would, which the
test takes with ``take_events`` in the order it chooses.

**Construction.** ``FakeProvider(clock, *, account_ref, webhook_secret, livemode=False,
capabilities=SAFE)``; the factory in tests maps a ``provider_accounts`` row (processor
``fake``) to one ``FakeProvider`` per account, so two churches never share one.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Final, Protocol

from giving.contracts.provider import CardBrand, FailureCode, Funding, MethodKind
from giving.core.errors import InvalidInput

if TYPE_CHECKING:
    from giving.contracts.provider import Capabilities, CheckoutResult, PaymentState
    from giving.core.money import Cents


class Scenario(StrEnum):
    """What happens to one charge (a saved charge, or the payment of a checkout)."""

    SUCCEED = "succeed"  # card: succeeded at once
    DECLINE = "decline"  # failed with ``failure_code``; no money moves
    REQUIRES_ACTION = "requires_action"  # off-session needs the giver (authentication)
    BANK_SETTLES = "bank_settles"  # bank: processing, then succeeded after ``settle_after``
    BANK_FAILS = "bank_fails"  # bank: processing, then failed (``failure_code``, e.g. R01)
    SUCCEEDS_THEN_RETURNED = "succeeds_then_returned"  # bank: succeeded, then a return
    SUCCEEDS_THEN_DISPUTE_WON = "succeeds_then_dispute_won"
    SUCCEEDS_THEN_DISPUTE_LOST = "succeeds_then_dispute_lost"
    SUCCEEDS_THEN_REFUNDED = "succeeds_then_refunded"  # an officer refunds in the dashboard
    SUCCEEDS_THEN_REFUND_FAILS = "succeeds_then_refund_fails"  # refund, then it fails
    UNAVAILABLE = "unavailable"  # ProviderUnavailable: certainly not received
    TIMEOUT_AFTER_CHARGE = "timeout_after_charge"  # OutcomeUnknown; the charge DID happen
    TIMEOUT_NO_CHARGE = "timeout_no_charge"  # OutcomeUnknown; it did NOT happen
    SLOW_ANSWER = "slow_answer"  # OutcomeUnknown now; the payment appears after ``delay``
    # Added after the Phase 1 reviews, so the Fake shows the shapes Stripe really sends.
    BANK_FAILS_BEFORE_SUCCESS = "bank_fails_before_success"  # bank: processing, then failed
    #   with the processor's "failure balance transaction" present (Stripe's shape for an ACH
    #   debit credited to pending then failed, review P04-1): must read FAILED, not returned
    SERVER_ERROR = "server_error"  # 5xx: OutcomeUnknown for a charge; the key stores the 5xx
    #   and a replay within the window gets the same 5xx (Stripe replays stored errors)
    SUCCEEDS_THEN_INQUIRY = "succeeds_then_inquiry"  # an inquiry (no money taken), then closed


NEEDS_FAILURE_CODE: Final = frozenset(
    {Scenario.DECLINE, Scenario.BANK_FAILS, Scenario.BANK_FAILS_BEFORE_SUCCESS}
)


class Fault(StrEnum):
    """Failures of calls other than a charge, queued with ``FakeProviderControl.inject``
    (contract-gaps 71). Each applies to the next ``times`` calls of the named kind."""

    CHECKOUT_CREATE_FAILS = "checkout_create_fails"  # create_checkout: ProviderError
    CHECKOUT_CREATE_UNAVAILABLE = "checkout_create_unavailable"  # ProviderUnavailable
    LOOKUP_CANNOT_TELL = "lookup_cannot_tell"  # find_payment_for_attempt: partial results
    FETCH_FAILS = "fetch_fails"  # fetch_*: ProviderError (transient)
    FETCH_GONE = "fetch_gone"  # fetch_*: ObjectGone (the object does not exist)
    KEY_REVOKED = "key_revoked"  # every call: ProviderError as for Stripe's 401
    LIST_EVENTS_CURSOR_EXPIRED = "list_events_cursor_expired"  # CursorExpired
    BANK_UNVERIFIED = "bank_unverified"  # the next bank method saved awaits micro-deposits:
    #   PaymentMethodState.verified False, CheckoutResult.method_ready False
    CANCEL_FAILS = "cancel_fails"  # cancel_payment: ProviderError, nothing canceled


FAKE_BEHAVES_LIKE_STRIPE: Final = (
    "idempotency keys are kept per account across every endpoint for 24 hours; the same key"
    " with other parameters raises OutcomeUnknown for a charge (the first request did run);"
    " a key reused on another endpoint is refused; a stored 5xx is replayed; detaching an"
    " unknown method raises ProviderError; a bank refund is pending before it succeeds; a"
    " saved bank method's state carries no mandate (the checkout result does)"
)
"""What the FakeProvider must do the way Stripe does (review P04-7, P04-15, contract-gaps 10).
``tests/unit/providers`` checks each clause; a difference found later is a Fake bug."""


@dataclass(frozen=True, slots=True)
class ChargeScript:
    """One scripted charge. ``failure_code`` exactly for ``decline`` and ``bank_fails``.
    ``settle_after``: how long a bank debit stays processing. ``delay``: for ``slow_answer``
    and the ``succeeds_then_*`` scenarios, how long until the later step. ``refund_cents``:
    the amount refunded (``None`` for all of it). ``card_brand``/``funding``/``card_country``
    describe the card used (ignored for bank). ``fee_billed_separately`` and ``fee_late``
    shape the fee the payment reports (PLAN 3.2's traps)."""

    scenario: Scenario = Scenario.SUCCEED
    failure_code: FailureCode | None = None
    settle_after: timedelta = timedelta(days=4)
    delay: timedelta = timedelta(days=1)
    refund_cents: Cents | None = None
    card_brand: CardBrand = CardBrand.VISA
    funding: Funding = Funding.DEBIT
    card_country: str = "US"
    fee_billed_separately: bool = False
    fee_late: bool = False
    fingerprint: str | None = None
    """The fingerprint of the card or bank account used (the same for every payment with it,
    as Stripe's). ``None``: each method the page saves gets one of its own; give the same
    value to pay several gifts with one card (R3 F5)."""

    def __post_init__(self) -> None:
        if (self.scenario in NEEDS_FAILURE_CODE) != (self.failure_code is not None):
            raise InvalidInput("failure_code goes with exactly decline and bank_fails")


class EventOrder(StrEnum):
    """How ``take_events`` hands over the events produced so far."""

    AS_HAPPENED = "as_happened"
    REVERSED = "reversed"
    EACH_TWICE = "each_twice"  # every event delivered twice in a row
    SHUFFLED = "shuffled"  # a fixed shuffle from ``seed``


@dataclass(frozen=True, slots=True)
class SignedEvent:
    """One webhook delivery as the processor would send it: the exact body and headers."""

    event_id: str
    body: bytes
    headers: dict[str, str]


class FakeProviderControl(Protocol):
    """What a test can do to a ``FakeProvider`` beyond the ``PaymentProvider`` interface."""

    def script_charges(self, *steps: ChargeScript) -> None:
        """Queue what the next saved charges (and checkout payments) will do, in order."""
        ...

    def complete_checkout(
        self,
        checkout_ref: str,
        *,
        method_kind: MethodKind,
        script: ChargeScript | None = None,
        pay_twice: bool = False,
    ) -> CheckoutResult:
        """The giver finishes the page. ``pay_twice``: a second payment for the same page's
        reference (two tabs), which the program must record as unmatched."""
        ...

    def expire_checkout(self, checkout_ref: str) -> None: ...

    def advance(self) -> None:
        """Do every scripted step that is due at the clock's current time."""
        ...

    def take_events(
        self, order: EventOrder = EventOrder.AS_HAPPENED, *, seed: int = 0
    ) -> list[SignedEvent]:
        """Remove and return the events produced so far, signed, in ``order``. Events not
        taken stay available to ``list_events_since`` (a missed webhook)."""
        ...

    def add_payout(self, *, fees_billed_separately: bool = False) -> str:
        """Pay out the available balance as one payout with every line it holds (charges,
        refunds, disputes, returns, fees) and return its reference."""
        ...

    def inject(self, fault: Fault, *, times: int = 1) -> None:
        """Make the next ``times`` calls of the kind ``fault`` names fail that way."""
        ...

    def emit_objectless_event(self, event_type: str = "balance.available") -> str:
        """Produce a signed event whose object has no id (decision 31), returned by
        ``take_events`` and ``list_events_since``; returns its event id."""
        ...

    def fail_payout(self, payout_ref: str) -> None:
        """The bank refuses a payout already reported paid: its status becomes ``failed``
        (decision 8: a signed month must reopen). The money is re-sent in the next
        ``add_payout`` as a ``payout_reversal`` line naming it."""
        ...

    def add_reserve(self, amount_cents: int) -> None:
        """The processor holds back (negative) or releases (positive) money: a ``reserve`` line
        in the next payout, which the books cannot explain until an officer acknowledges it."""
        ...

    def set_capabilities(self, capabilities: Capabilities) -> None:
        """What ``probe_capabilities`` reports next (to test refusing an unsafe key)."""
        ...

    def confirm_later(self, payment_ref: str) -> PaymentState:
        """Someone confirms a payment that failed or needed the giver and was never canceled
        (the giver authenticating late, or trying again on the page): it succeeds and takes
        the money, as Stripe allows until a payment is canceled. Refused (``Conflict``) for a
        canceled, succeeded or processing payment."""
        ...

    @property
    def calls(self) -> list[str]:
        """The interface methods called so far, in order, for assertions such as "the
        resolver looked up, it did not replay"."""
        ...
