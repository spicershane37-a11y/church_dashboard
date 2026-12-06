# SPDX-License-Identifier: AGPL-3.0-or-later
"""Gift, attempt, schedule, fund, giver, payment method, authorization and adjustment states,
and the gift status machine (decisions D18 to D20, ENGINEERING-STANDARDS M2 to M5).

The values of every enumeration here are exactly the values the database's ``CHECK``
constraints allow (migration 0001); a test compares them. The gift status machine below is
enforced twice: by ``ledger`` code (P03) and by a trigger in the database, whose table of
allowed moves is generated from ``GIFT_TRANSITIONS`` and compared by a test.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Final, Protocol

from giving.contracts.common import Page, PageRequest
from giving.contracts.provider import CardBrand, FailureCode, Funding, MethodKind
from giving.contracts.reasons import (
    GiftEventReason,
    RevocationReason,
    UnmatchedReason,
    UnmatchedResolution,
)
from giving.core.clock import local_date
from giving.core.errors import InvalidInput
from giving.core.ids import (
    AdjustmentId,
    AttemptId,
    AuthorizationId,
    FundId,
    GiftId,
    GiverId,
    PaymentMethodId,
    PayoutId,
    ProviderAccountId,
    ScheduleId,
    UnmatchedPaymentId,
    UserId,
)
from giving.core.money import Cents, SignedCents

if TYPE_CHECKING:
    from giving.contracts.authz import BreakdownCell
    from giving.contracts.settings import FeeRate
    from giving.contracts.vault import KeyVault
    from giving.db.pool import Conn


class GiftStatus(StrEnum):
    """Where one gift (one row per gift; one row per due date of a schedule) stands.

    ``created``     our row exists; nothing has been asked of the processor yet
    ``pending``     the processor has been asked and is waiting on the giver (an open hosted
                    checkout)
    ``processing``  the processor accepted it; the money is not confirmed (bank debits take
                    about four business days)
    ``succeeded``   the processor confirmed it. Final: the gift row never changes again
                    (amount, fee cover, fund and giver are frozen by a trigger); refunds,
                    disputes and returns are ``adjustments``.
    ``failed``      the processor said no. It stays ``failed`` while retries
                    (``contracts.scheduler``) are tried; each retry is a new attempt row, and
                    its result moves the gift on (a retry that fails again leaves it here).
    ``unknown``     a charge was sent and we could not learn the result (decision D19). Only
                    the resolver moves it, after asking the processor; never by retrying.
    ``cancelled``   it will not be charged (schedule stopped, checkout abandoned). Final.
    """

    CREATED = "created"
    PENDING = "pending"
    PROCESSING = "processing"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    UNKNOWN = "unknown"
    CANCELLED = "cancelled"


_G = GiftStatus

GIFT_TRANSITIONS: Final[frozenset[tuple[GiftStatus, GiftStatus]]] = frozenset(
    {
        (_G.CREATED, _G.PENDING),
        (_G.CREATED, _G.PROCESSING),
        (_G.CREATED, _G.SUCCEEDED),
        (_G.CREATED, _G.FAILED),
        (_G.CREATED, _G.UNKNOWN),
        (_G.CREATED, _G.CANCELLED),
        (_G.PENDING, _G.PROCESSING),
        (_G.PENDING, _G.SUCCEEDED),
        (_G.PENDING, _G.FAILED),
        (_G.PENDING, _G.UNKNOWN),
        (_G.PENDING, _G.CANCELLED),
        (_G.PROCESSING, _G.SUCCEEDED),
        (_G.PROCESSING, _G.FAILED),
        (_G.FAILED, _G.PENDING),
        (_G.FAILED, _G.PROCESSING),
        (_G.FAILED, _G.SUCCEEDED),
        (_G.FAILED, _G.UNKNOWN),
        (_G.FAILED, _G.CANCELLED),
        (_G.UNKNOWN, _G.PENDING),
        (_G.UNKNOWN, _G.PROCESSING),
        (_G.UNKNOWN, _G.SUCCEEDED),
        (_G.UNKNOWN, _G.FAILED),
        (_G.UNKNOWN, _G.CANCELLED),
    }
)
"""Every allowed move ``(from, to)``. Anything not listed, including staying put, is refused.

Not listed on purpose: anything out of ``succeeded`` or ``cancelled`` (final);
``processing`` to ``unknown``, ``pending`` or ``cancelled`` (the processor already has it; we
wait for its answer); anything back to ``created``.
"""

GIFT_FINAL: Final[frozenset[GiftStatus]] = frozenset({_G.SUCCEEDED, _G.CANCELLED})


def gift_transition_allowed(current: GiftStatus, new: GiftStatus) -> bool:
    """Whether a gift may move from ``current`` to ``new``."""
    return (current, new) in GIFT_TRANSITIONS


class AttemptKind(StrEnum):
    """How an attempt asks the processor for money (``gift_attempts.kind``)."""

    CHECKOUT = "checkout"  # a hosted checkout page; the giver is present
    SAVED_CHARGE = "saved_charge"  # a saved method charged off-session (recurring)


class AttemptStatus(StrEnum):
    """One try at charging a gift (a ``gift_attempts`` row; one per try).

    The row is written as ``started`` **before** the processor is asked (ENGINEERING-STANDARDS
    M4), with the amount requested (always the gift's total) and the processor account.
    ``not_sent``: proved never received by the processor (see
    ``contracts.provider.resolve_unknown``). ``expired``: a hosted checkout page that closed
    without a payment. At most one attempt per gift is open (``OPEN_ATTEMPT_STATUSES``) at a
    time; the database refuses a second (decision D29).
    """

    STARTED = "started"
    SUCCEEDED = "succeeded"
    PROCESSING = "processing"
    REQUIRES_ACTION = "requires_action"
    FAILED = "failed"
    UNKNOWN = "unknown"
    NOT_SENT = "not_sent"
    EXPIRED = "expired"


_A = AttemptStatus

OPEN_ATTEMPT_STATUSES: Final[frozenset[AttemptStatus]] = frozenset(
    {_A.STARTED, _A.UNKNOWN, _A.PROCESSING}
)
"""An attempt in one of these may still take money; ``finished_at`` is null exactly then."""

ATTEMPT_TRANSITIONS: Final[frozenset[tuple[AttemptStatus, AttemptStatus]]] = frozenset(
    {
        (_A.STARTED, _A.SUCCEEDED),
        (_A.STARTED, _A.PROCESSING),
        (_A.STARTED, _A.REQUIRES_ACTION),
        (_A.STARTED, _A.FAILED),
        (_A.STARTED, _A.UNKNOWN),
        (_A.STARTED, _A.NOT_SENT),
        (_A.STARTED, _A.EXPIRED),
        (_A.UNKNOWN, _A.SUCCEEDED),
        (_A.UNKNOWN, _A.PROCESSING),
        (_A.UNKNOWN, _A.REQUIRES_ACTION),
        (_A.UNKNOWN, _A.FAILED),
        (_A.UNKNOWN, _A.NOT_SENT),
        (_A.PROCESSING, _A.SUCCEEDED),
        (_A.PROCESSING, _A.FAILED),
        # Migration 0004 (integration-seams 6.2): an attempt that ended needing the giver,
        # carrying a payment, follows that payment once more: it took the money after all,
        # or the processor canceled it (only then is it failed).
        (_A.REQUIRES_ACTION, _A.SUCCEEDED),
        (_A.REQUIRES_ACTION, _A.FAILED),
        # Migration 0007 (fix-round-2 C2): a charge closed "outcome never confirmed" whose
        # money the processor later shows taken is recorded through its own attempt (R4),
        # once, while its gift is failed: the ledger's late-success rule, never a new charge.
        (_A.NOT_SENT, _A.SUCCEEDED),
    }
)
"""Every allowed attempt move; the database trigger is generated from it (a test compares).
Every status outside ``OPEN_ATTEMPT_STATUSES`` is final, except ``requires_action`` with a
payment, which may move once more through that payment, and ``not_sent``, whose money may
still turn out taken (the moves above; only the ledger's ``move_gift`` makes them)."""


def idempotency_key_for(gift_id: GiftId, attempt_no: int) -> str:
    """The processor request label for attempt ``attempt_no`` (1, 2, ...) of a gift.

    Derived only from our own rows, so after a crash the same attempt gets the same key and
    the processor answers with the first result instead of charging again (decision D18).
    The database checks ``gift_attempts.idempotency_key`` equals this.
    """
    if isinstance(attempt_no, bool) or not isinstance(attempt_no, int) or attempt_no < 1:
        raise InvalidInput("attempt numbers start at 1")
    return f"gift-{gift_id}-attempt-{attempt_no}"


class Cadence(StrEnum):
    """How often a recurring gift is due (PLAN 4.2)."""

    WEEKLY = "weekly"  # anchor: ISO weekday 1 (Monday) to 7 (Sunday)
    BIWEEKLY = "biweekly"  # every two weeks; anchor: ISO weekday, counted from start_date
    SEMIMONTHLY = "semimonthly"  # twice a month; anchors: two days of the month, first < second
    MONTHLY = "monthly"  # anchor: day of the month 1 to 31; the 29th-31st fall back to the last day


class ScheduleStatus(StrEnum):
    """A recurring gift (decision D28).

    ``pending_setup``: made before the giver is sent to the hosted page; it has no payment
    method or authorization yet, and the scheduler ignores it. If the first gift is taken
    now, that gift is created at the same time, linked to the schedule with
    ``due_date = start_date``, so the scheduler can never charge that date again (the
    database refuses a second gift for the same schedule and date). On completion the
    schedule becomes ``active`` with its method and authorization; if the giver never
    finishes, it becomes ``cancelled``.
    """

    PENDING_SETUP = "pending_setup"
    ACTIVE = "active"
    PAUSED = "paused"  # by the giver
    CANCELLED = "cancelled"  # final
    BLOCKED = "blocked"  # the payment method can no longer be used; the giver must act


_S = ScheduleStatus

SCHEDULE_TRANSITIONS: Final[frozenset[tuple[ScheduleStatus, ScheduleStatus]]] = frozenset(
    {
        (_S.PENDING_SETUP, _S.ACTIVE),
        (_S.PENDING_SETUP, _S.CANCELLED),
        (_S.ACTIVE, _S.PAUSED),
        (_S.ACTIVE, _S.BLOCKED),
        (_S.ACTIVE, _S.CANCELLED),
        (_S.PAUSED, _S.ACTIVE),
        (_S.PAUSED, _S.BLOCKED),
        (_S.PAUSED, _S.CANCELLED),
        (_S.BLOCKED, _S.ACTIVE),
        (_S.BLOCKED, _S.CANCELLED),
    }
)
"""Every allowed schedule move (database trigger generated from it; a test compares).
The church's "pause all recurring" switch is ``tenant_settings.recurring_paused`` and does
not change any schedule's status."""


class FundStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"  # kept for history and statements; offered to nobody


class GiverStatus(StrEnum):
    ACTIVE = "active"
    DISABLED = "disabled"
    ERASED = "erased"  # identity removed on request; gift rows remain for the church's books


class ClaimStatus(StrEnum):
    """Whether the owner of the address a gift was given under confirmed it (R3 F6;
    ``gift_claims``, migration 0011). A gift or repeating gift set up on the give page with
    no signed-in session of that giver starts ``unconfirmed``: charged and receipted, shown
    to the giver only as "Is this yours?", unchangeable from their page and left off their
    year-end statement until confirmed. ``not_mine`` detaches it from that giver for good."""

    UNCONFIRMED = "unconfirmed"
    CONFIRMED = "confirmed"
    NOT_MINE = "not_mine"


class ClaimAnswer(StrEnum):
    """How a claim was answered (``gift_claims.decided_by``)."""

    LINK = "link"  # the link in the receipt, no sign-in
    SESSION = "session"  # signed in (or signed in when the gift was set up)


class PaymentMethodStatus(StrEnum):
    PENDING_VERIFICATION = "pending_verification"  # a bank account awaiting micro-deposits
    ACTIVE = "active"
    BLOCKED = "blocked"  # a failure code in contracts.scheduler.BLOCKS_PAYMENT_METHOD
    REMOVED = "removed"  # the giver removed it; detached at the processor


class AuthorizationKind(StrEnum):
    """What the giver agreed to (the wording drafts are in PLAN 4.4)."""

    RECURRING_BANK = "recurring_bank"
    RECURRING_CARD = "recurring_card"
    ONE_TIME_BANK = "one_time_bank"
    SAVED_BANK = "saved_bank"  # stage 6, not built in this build


class AdjustmentKind(StrEnum):
    """A correction learned from the processor. It never edits the gift (decision D20)."""

    REFUND = "refund"  # processor_ref: the refund id (re_...)
    REFUND_REVERSAL = "refund_reversal"  # a refund that failed or was cancelled; same re_ id
    DISPUTE = "dispute"  # processor_ref: the dispute id (du_...)
    DISPUTE_REVERSAL = "dispute_reversal"  # the dispute was won; the same du_ id
    RETURN = "return"  # a bank debit that came back after success; the payment id (pi_...)


ADJUSTMENT_SIGN: Final[dict[AdjustmentKind, int]] = {
    AdjustmentKind.REFUND: -1,
    AdjustmentKind.REFUND_REVERSAL: 1,
    AdjustmentKind.DISPUTE: -1,
    AdjustmentKind.DISPUTE_REVERSAL: 1,
    AdjustmentKind.RETURN: -1,
}
"""The sign of ``adjustments.amount_cents`` for each kind (the database checks it).

``(tenant_id, kind, processor_ref)`` is unique, so a dispute and its reversal (same dispute
id) are two rows, and the same processor event recorded twice is refused. An adjustment
needs a ``succeeded`` gift and is never larger than the gift's total; the sum over a gift
is checked by the reconcile self-check (P08), not by the database, because the processor
can report overlapping corrections in either order."""


# --- The date a gift counts on (review H6) --------------------------------------------------


def effective_date_for(
    method_kind: MethodKind, initiated_at: datetime, succeeded_at: datetime, zone: str
) -> date:
    """The date a succeeded gift is shown on under (``gifts.effective_date``), in the
    church's time zone ``zone`` (PLAN 4.5). **The only rule**; P03 calls it when a gift
    moves to ``succeeded`` and nobody else decides a gift's date.

    * Card: the date it succeeded (PLAN 4.5 "card gifts by charge date").
    * Bank: the date the debit was **initiated** (``PaymentState.created_at``): the giver
      gave on that day though the money arrives days later. **Placeholder pending the
      church's CPA** (PLAN 4.5 "bank gifts by the rule the CPA sets"); changing it changes
      this one function.
    """
    when = succeeded_at if method_kind is MethodKind.CARD else initiated_at
    return local_date(when, zone)


# --- The ledger's own records ---------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FundRecord:
    id: FundId
    name: str
    description: str | None
    status: FundStatus
    created_at: datetime


NO_CENTS: Final = Cents(0)


@dataclass(frozen=True, slots=True)
class NewGift:
    """What ``create_gift`` needs. ``fee_rate`` and ``method_kind`` are required when
    ``fee_cover_cents`` is above zero (the rate it was worked out with, for the books; one
    method chosen before the hosted page). ``schedule_id`` and ``due_date`` go together; the
    first gift of a schedule being set up has ``due_date == schedule.start_date``."""

    giver_id: GiverId
    fund_id: FundId
    provider_account_id: ProviderAccountId
    amount_cents: Cents
    fee_cover_cents: Cents = NO_CENTS
    fee_rate: FeeRate | None = None
    method_kind: MethodKind | None = None
    payment_method_id: PaymentMethodId | None = None
    schedule_id: ScheduleId | None = None
    due_date: date | None = None

    def __post_init__(self) -> None:
        if self.amount_cents <= 0 or not 0 <= self.fee_cover_cents <= self.amount_cents:
            raise InvalidInput("a gift is above zero and its covered fee is at most the gift")
        if (self.schedule_id is None) != (self.due_date is None):
            raise InvalidInput("schedule_id and due_date go together")
        if self.fee_cover_cents and (self.fee_rate is None or self.method_kind is None):
            raise InvalidInput("a covered fee needs the rate and the one method it was for")


@dataclass(frozen=True, slots=True)
class GiftRecord:
    """A gift row as the ledger returns it."""

    id: GiftId
    giver_id: GiverId
    fund_id: FundId
    schedule_id: ScheduleId | None
    due_date: date | None
    provider_account_id: ProviderAccountId
    amount_cents: Cents
    fee_cover_cents: Cents
    total_cents: Cents
    method_kind: MethodKind | None
    payment_method_id: PaymentMethodId | None
    status: GiftStatus
    checkout_ref: str | None
    payment_ref: str | None
    next_attempt_on: date | None
    effective_date: date | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class AttemptRecord:
    id: AttemptId
    gift_id: GiftId
    attempt_no: int
    kind: AttemptKind
    provider_account_id: ProviderAccountId
    amount_cents: Cents
    idempotency_key: str
    status: AttemptStatus
    checkout_ref: str | None
    payment_ref: str | None
    failure_code: FailureCode | None
    started_at: datetime
    finished_at: datetime | None
    next_check_at: datetime | None
    check_count: int
    needs_person: bool


@dataclass(frozen=True, slots=True)
class AttemptOutcome:
    """What became of an attempt. ``failure_code`` is set exactly for ``failed`` and
    ``requires_action``; ``payment_ref`` once the processor made a payment."""

    status: AttemptStatus
    payment_ref: str | None = None
    failure_code: FailureCode | None = None
    processor_code: str | None = None

    def __post_init__(self) -> None:
        if self.status is AttemptStatus.STARTED:
            raise InvalidInput("an outcome is not 'started'")
        failed = self.status in {AttemptStatus.FAILED, AttemptStatus.REQUIRES_ACTION}
        if failed != (self.failure_code is not None):
            raise InvalidInput("failure_code is set exactly for failed and requires_action")


@dataclass(frozen=True, slots=True)
class PaymentFacts:
    """What the processor reported about the payment that moved a gift (taken from
    ``PaymentState``/``CheckoutResult``).

    * ``payment_created_at``: when the processor created the payment (bank gifts are dated
      by it, ``effective_date_for``).
    * ``succeeded_at``: **when the money was taken, by the processor's clock**
      (``PaymentState.succeeded_at``; decision 1, review ledger H1). Never the time we
      handled the message. ``gifts.succeeded_at`` and a card gift's ``effective_date`` come
      from it. When a caller truly has no processor time (a ``ChargeResult`` answered
      synchronously, which carries none), it passes the payment's ``created_at`` read back
      with ``fetch_payment``; it never passes its own clock.
    * ``amount_cents``: what the processor took. ``move_gift`` to ``succeeded`` refuses
      (``Conflict``) unless it equals the gift's ``total_cents`` (decision 6, review ledger M7);
      the caller then records an unmatched payment (``UnmatchedReason.AMOUNT_DIFFERS``) and
      alerts.
    * ``fingerprint``: the processor's fingerprint of the card or bank account
      (``PaymentState.fingerprint``), or ``None``. The ledger stores only its keyed hash
      (``gifts.payer_key``, ``vault.payer_key_for``; R3 F5), with the move to ``succeeded``,
      never changed; the small-group rule counts people by it (``authz.people``).
    """

    payment_ref: str
    method_kind: MethodKind
    payment_created_at: datetime
    succeeded_at: datetime
    amount_cents: Cents
    payment_method_id: PaymentMethodId | None = None
    funding: Funding | None = None
    card_brand: CardBrand | None = None
    fingerprint: str | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class FundTotal:
    """Money for one fund in a period: gifts that succeeded with an ``effective_date`` in the
    period, and adjustments with an ``effective_date`` in the period. ``giver_count`` is
    the number of distinct givers behind the figures, for small-group hiding (P10 decides
    what is shown; never this function)."""

    fund_id: FundId
    gifts_cents: Cents
    adjustments_cents: SignedCents
    net_cents: SignedCents
    gift_count: int
    giver_count: int


@dataclass(frozen=True, slots=True)
class AdjustmentRecord:
    id: AdjustmentId
    gift_id: GiftId
    kind: AdjustmentKind
    amount_cents: SignedCents
    processor_ref: str
    effective_date: date
    recorded_at: datetime


@dataclass(frozen=True, slots=True)
class StatementLine:
    """One gift on a giver's statement: succeeded, not wholly refunded or returned."""

    gift_id: GiftId
    effective_date: date
    amount_cents: Cents  # the gift itself, after adjustments; the covered fee is included
    fund_id: FundId


class LedgerApi(Protocol):
    """The ledger (P03, ``giving.ledger``): funds, gifts, attempts, events, adjustments,
    authorizations, unmatched payments and totals. Every function takes the caller's
    ``tenant_tx`` connection and writes nothing outside it. Times come from the caller's
    ``Clock`` (``at``). Errors: ``NotFound`` (no such row in this church), ``Conflict``
    (the status machine or a uniqueness rule says no), ``InvalidInput``.

    **The ledger is the only writer of ``gifts``, ``gift_attempts``, ``gift_events``,
    ``adjustments``, ``authorizations``, ``funds`` and ``unmatched_payments``.** Other
    packages call these functions; they never write those tables themselves.
    """

    # Funds (P01's settings screen and I1 call these).
    def create_fund(
        self, conn: Conn, *, name: str, description: str | None, at: datetime
    ) -> FundId: ...
    def archive_fund(self, conn: Conn, fund_id: FundId, *, at: datetime) -> None:
        """Archive an active fund (an archived one is left as it is). ``Conflict`` while it has
        a live repeating gift, ``pending_setup``, ``active`` or ``paused`` (decision 34)."""
        ...

    def fund_has_live_schedules(self, conn: Conn, fund_id: FundId) -> bool:
        """Whether a repeating gift that may still take a gift names the fund (decision 34;
        the fund screen asks before offering to close it)."""
        ...

    def list_funds(self, conn: Conn, *, include_archived: bool = False) -> list[FundRecord]: ...

    # Gifts.
    def create_gift(self, conn: Conn, gift: NewGift, *, at: datetime) -> GiftRecord:
        """Write the gift as ``created`` with its first event (``gift_created``)."""
        ...

    def get_gift(self, conn: Conn, gift_id: GiftId) -> GiftRecord: ...
    def gift_by_payment_ref(self, conn: Conn, payment_ref: str) -> GiftRecord | None: ...
    def gift_by_checkout_ref(self, conn: Conn, checkout_ref: str) -> GiftRecord | None: ...
    def set_checkout_ref(
        self, conn: Conn, gift_id: GiftId, checkout_ref: str, *, at: datetime
    ) -> None:
        """Name the hosted page of a ``created``/``pending`` gift, on the gift **and** on its
        open checkout attempt (the attempt's ``checkout_ref`` setter; contract-gaps 69).
        ``Conflict`` if the gift or its open attempt already names a different page (review
        ledger M4). ``at`` stamps ``updated_at``."""
        ...

    def get_attempt(
        self, conn: Conn, attempt_id: AttemptId, *, for_update: bool = False
    ) -> AttemptRecord:
        """One attempt (``NotFound`` if none in this church). ``for_update`` locks its row
        until the transaction ends (the resolver and webhooks lock before writing). Other
        packages read attempts only through this and ``latest_attempt``, never the table
        (contract-gaps 25)."""
        ...

    def latest_attempt(
        self, conn: Conn, gift_id: GiftId, *, kind: AttemptKind | None = None
    ) -> AttemptRecord | None:
        """The gift's attempt with the highest ``attempt_no`` (of ``kind``, if given)."""
        ...

    def money_held(self, conn: Conn, gift_id: GiftId) -> bool:
        """Whether money naming this gift (or a gift of its schedule and due date) was
        recorded as an unmatched payment. Such a gift is never tried again: ``start_attempt``
        is ``Conflict`` and the database refuses the attempt (fix-round-3 item 1, migration
        0008)."""
        ...

    def gifts_for_giver(
        self, conn: Conn, giver_id: GiverId, page: PageRequest
    ) -> Page[GiftRecord]: ...

    def move_gift(
        self,
        conn: Conn,
        gift_id: GiftId,
        to: GiftStatus,
        *,
        reason: GiftEventReason,
        at: datetime,
        zone: str,
        attempt_id: AttemptId | None = None,
        provider_event_id: str | None = None,
        payment: PaymentFacts | None = None,
    ) -> GiftRecord:
        """**The one function that changes a gift's status** (BUILD P03). In one
        transaction it locks the gift, checks ``GIFT_TRANSITIONS``, writes the
        ``gift_events`` row and updates the gift. Moving to ``succeeded`` needs ``payment``
        and sets ``succeeded_at = payment.succeeded_at`` and ``effective_date =
        effective_date_for(payment.method_kind, payment.payment_created_at,
        payment.succeeded_at, zone)`` (decision 1); ``zone`` is the church's
        ``tenant_settings.time_zone``. ``at`` is when we recorded the move (the event's
        ``occurred_at``; totals count by it, ``TotalsApi``).

        Refusals (``Conflict``) the caller turns into an unmatched payment and an alert:
        ``payment.amount_cents != total_cents`` (decision 6); a payment of another method kind
        than the gift's (decision 5, ``UnmatchedReason.METHOD_KIND_DIFFERS``); a payment while
        the gift already has a different ``payment_ref``, **even when the status would not
        change** (review ledger M1); ``succeeded`` with an ``attempt_id`` whose attempt is not
        ``succeeded``/``processing`` or while another attempt of the gift is open (review M3,
        webhooks F9). A move to the status the gift already has, with the same payment (or
        none), returns the gift unchanged (so a repeated webhook is harmless)."""
        ...

    def set_next_attempt(
        self, conn: Conn, gift_id: GiftId, on: date | None, *, at: datetime
    ) -> None:
        """The date of the next retry of a ``failed`` gift, or ``None`` for no more. Only the
        scheduler's ``record_failure`` and its runner call it (decision 7). A retry date is
        never later than ``due_date + RETRY_EXPIRES_AFTER`` (``contracts.scheduler``;
        decision 4); past that the scheduler expires the gift instead."""
        ...

    def settle_unknown(
        self,
        conn: Conn,
        attempt_id: AttemptId,
        *,
        outcome: AttemptOutcome,
        payment: PaymentFacts | None,
        by: UserId,
        at: datetime,
        zone: str,
    ) -> GiftRecord:
        """A person settles an attempt whose outcome is ``unknown`` (contract-gaps 82; review
        ledger M3): in one call it finishes the attempt with ``outcome`` and moves the gift
        to the matching status with reason ``person_decided`` (``succeeded`` needs
        ``payment``). The caller decided ``SETTLE_UNKNOWN`` (officer, fresh code) and writes
        its audit entry in the same transaction."""
        ...

    # Attempts.
    def start_attempt(
        self, conn: Conn, gift_id: GiftId, *, kind: AttemptKind, at: datetime
    ) -> AttemptRecord:
        """Write the next attempt (number, idempotency key and amount derived from the gift)
        **before** the processor is asked. ``Conflict`` if one is already open, or if any
        attempt of the gift has ``succeeded`` or carries a payment and is not
        ``failed``/``not_sent``/``expired`` (review ledger M2: never a second key after money
        may have moved), or once money naming the gift was recorded as an unmatched payment
        (``money_held``; fix-round-3 item 1). **The caller commits this row before calling
        the processor** (R5)."""
        ...

    def finish_attempt(
        self,
        conn: Conn,
        attempt_id: AttemptId,
        outcome: AttemptOutcome,
        *,
        at: datetime,
        expect: AttemptStatus | None = None,
    ) -> AttemptRecord:
        """Record what became of an attempt. ``started -> unknown`` is allowed; the caller
        then calls ``record_unknown_check(next_check_at=at + 10 minutes)``, which counts as
        the first check (contract-gaps 24). Writes only if the attempt is still in a state the
        outcome may follow; ``Conflict`` otherwise. ``expect``: the status the caller read
        under the attempt's row lock; if the attempt is in another one now, ``Conflict`` and
        nothing is written. An ``unknown`` attempt is set ``not_sent`` (decision 2: never
        confirmed) **only** with ``expect=unknown``: a run that still thinks its attempt
        ``started`` can never overwrite what the resolver marked ``unknown`` (review
        scheduler M2, fix-scheduler shared problem 4)."""
        ...

    def record_unknown_check(
        self,
        conn: Conn,
        attempt_id: AttemptId,
        *,
        next_check_at: datetime | None,
        needs_person: bool,
    ) -> AttemptRecord:
        """The resolver's bookkeeping: count a check of an ``unknown`` attempt."""
        ...

    def unknown_attempts_due(self, conn: Conn, *, now: datetime) -> list[AttemptRecord]: ...

    def all_gifts(self, conn: Conn) -> list[GiftRecord]:
        """Every gift of the church, oldest first (the steward's church export)."""
        ...

    def unknown_attempts(self, conn: Conn, *, limit: int = 100) -> list[AttemptRecord]:
        """Every ``unknown`` attempt, oldest first (the officers' list to settle from)."""
        ...

    def never_confirmed_attempts(
        self, conn: Conn, *, started_after: datetime, limit: int = 100
    ) -> list[AttemptRecord]:
        """Attempts closed "outcome never confirmed" (``not_sent`` by the resolver,
        decision 2) whose gift is still ``failed``, started after ``started_after``, oldest
        first: the officers may ask the processor about them once more (fix-round-2 C2)."""
        ...

    # Corrections learned from the processor (decision D20).
    def record_adjustment(
        self,
        conn: Conn,
        gift_id: GiftId,
        *,
        kind: AdjustmentKind,
        amount_cents: SignedCents,
        processor_ref: str,
        occurred_at: datetime,
        zone: str,
        at: datetime,
    ) -> AdjustmentId | None:
        """Record one correction; ``None`` if this ``(kind, processor_ref)`` is already
        recorded (a repeated event). ``effective_date`` is ``local_date(occurred_at,
        zone)``. Never changes the gift."""
        ...

    def record_unmatched_payment(
        self,
        conn: Conn,
        *,
        provider_account_id: ProviderAccountId,
        payment_ref: str,
        amount_cents: Cents,
        claimed_gift_id: GiftId | None,
        reason: UnmatchedReason,
        at: datetime,
    ) -> UnmatchedPaymentId | None:
        """Record a payment that can be no gift's; returns its id, or ``None`` if this
        ``payment_ref`` is already recorded. The caller then enqueues an ``officer_alert``
        (``AlertCode.UNMATCHED_PAYMENT``) with **this id** as ``subject_id`` (contract-gaps 17:
        the same subject whichever package saw the payment).

        **One rule for every caller (decision 5, contract-gaps 16):** a payment is recorded
        here only once it is ``succeeded`` (a ``processing`` bank debit is not money yet); it
        is a duplicate when the gift already has a different ``payment_ref``, whatever the
        gift's status; it is ``GIFT_CANCELLED`` when the gift it names is cancelled;
        ``METHOD_KIND_DIFFERS`` when its method kind is not the gift's; ``AMOUNT_DIFFERS``
        when the amount is not the gift's total."""
        ...

    def resolve_unmatched_payment(
        self,
        conn: Conn,
        payment_ref: str,
        *,
        resolution: UnmatchedResolution,
        by: UserId,
        at: datetime,
    ) -> None: ...

    # Authorizations: what a giver agreed to (P05 records, P06 revokes, P11 copies).
    def record_authorization(
        self,
        conn: Conn,
        giver_id: GiverId,
        *,
        kind: AuthorizationKind,
        wording_version: str,
        text: str,
        schedule_id: ScheduleId | None,
        payment_method_id: PaymentMethodId | None,
        accepted_at: datetime,
        vault: KeyVault,
    ) -> AuthorizationId:
        """Seal ``text`` (exactly what was rendered and shown, UTF-8) with
        ``SealPurpose.AUTHORIZATION_TEXT`` and store it with its SHA-256 and key version."""
        ...

    def attach_authorization_method(
        self, conn: Conn, authorization_id: AuthorizationId, payment_method_id: PaymentMethodId
    ) -> None:
        """Name the method once, when it became known after the giver accepted."""
        ...

    def revoke_authorization(
        self,
        conn: Conn,
        authorization_id: AuthorizationId,
        *,
        reason: RevocationReason,
        at: datetime,
    ) -> None: ...

    def authorization_text(
        self, conn: Conn, authorization_id: AuthorizationId, *, vault: KeyVault
    ) -> str:
        """The exact wording accepted (for the confirmation email and a printed copy)."""
        ...

    def list_adjustments(
        self, conn: Conn, *, payment_ref: str | None = None, gift_id: GiftId | None = None
    ) -> list[AdjustmentRecord]:
        """Corrections recorded for one payment or one gift (P08 matches deposit lines with
        them instead of reading ``adjustments``; reconcile review section 3)."""
        ...

    # Totals (P10 decides what may be shown; I1 shows it).
    def totals_by_fund(self, conn: Conn, *, start: date, end: date) -> Sequence[FundTotal]:
        """Totals for ``start <= effective_date < end``, one row per fund with money.
        **Not for screens** (decision 12): only ``TotalsApi`` shows totals, from
        ``breakdown``. Kept for the reconcile self-check."""
        ...

    def breakdown(
        self,
        conn: Conn,
        *,
        year: int,
        zone: str,
        recorded_after: datetime | None,
        recorded_until: datetime,
    ) -> Sequence[BreakdownCell]:
        """The standard breakdown's fund-month cells for ``year`` (``TotalsApi``, decision 12),
        counting what was **recorded** in ``(recorded_after, recorded_until]``: each gift moved
        to ``succeeded`` in the window, by the local date (``zone``) of that move's event, and
        each correction recorded in the window, by the local date it was recorded. Each cell
        carries the exact set of givers behind it. ``recorded_after=None`` means from the
        beginning. A cell for **every** fund-month with anything recorded in the window, even
        when it nets to zero (a gift and its full refund in one month), with its givers: P10's
        small-group rule must count that group too (fix-authz-audit section 4)."""
        ...

    def paid_breakdown(
        self, conn: Conn, *, year: int, zone: str, payout_ids: Sequence[PayoutId]
    ) -> Mapping[PayoutId, Sequence[BreakdownCell]]:
        """The standard breakdown's fund-month cells of ``year`` for the money **paid out**
        in each of ``payout_ids`` (fix-round-2 C1: totals count only what a pulled deposit
        holds): each gift whose ``charge`` line is on the payout and each correction whose
        line is on the payout, **all in the month of the payout's arrival date** (fix-round-3
        item 3: a month's total is the money that reached the bank in deposits dated in that
        month; a deposit's money is never split across months or years). Only payouts dated
        in ``year``. As ``breakdown``: exact giver sets, a cell for every fund-month with
        anything in it (even one netting to zero). A payout not dated in ``year`` (or holding
        nothing) maps to no cells (it is left out of the mapping). ``zone`` is kept for the
        callers and not needed (an arrival date is a calendar date)."""
        ...

    def unsettled_gifts_in_year(self, conn: Conn, *, year: int, zone: str) -> int:
        """How many gifts that could be dated in ``year`` are not settled (decision 11: no
        statement for a year while any is): ``pending``, ``processing`` or ``unknown``, and any
        gift with an attempt still open, counted for every year within 3 days
        (``ledger.UNSETTLED_SLACK``) of when its latest attempt (or the gift) started; more
        gifts hold a statement back, never fewer."""
        ...

    def statement_lines(self, conn: Conn, giver_id: GiverId, year: int) -> list[StatementLine]:
        """A giver's gifts for a calendar year (by ``effective_date``) for P11's statement,
        each less **every** refund, return and lost dispute, whatever its date (decision 11).
        A statement and the year's totals therefore differ by corrections recorded in later
        years; that is the rule, not a fault."""
        ...
