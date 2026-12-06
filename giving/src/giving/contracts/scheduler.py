# SPDX-License-Identifier: AGPL-3.0-or-later
"""The retry rules for recurring gifts, as data (PLAN 4.2, ENGINEERING-STANDARDS M5, M9).

PLAN 4.2: "Bank: only for 'not enough money', at most twice. Card: a few spaced tries on soft
declines only. Never after 'stop', 'revoked', 'closed' or 'unauthorized'. An email to the
giver after every failure, with a link to fix it. No silent catching up of missed gifts."

The day counts below are Phase 0's choice; PLAN does not fix them. They are an open
question for the church (``docs/build-notes/phase0.md``).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Final, Protocol

from giving.contracts.ledger import NO_CENTS, Cadence
from giving.contracts.provider import FailureCode, MethodKind
from giving.core.errors import InvalidInput
from giving.core.money import Cents

if TYPE_CHECKING:
    from giving.contracts.settings import FeeRate
    from giving.core.ids import (
        AttemptId,
        AuthorizationId,
        FundId,
        GiftId,
        GiverId,
        PaymentMethodId,
        ProviderAccountId,
        ScheduleId,
        TenantId,
    )
    from giving.db.pool import Conn


@dataclass(frozen=True, slots=True)
class RetryRule:
    """When a failed recurring charge of one method kind is tried again.

    ``retry_on``: the failure codes that allow a retry; every other code ends the gift as
    ``failed``. ``days_after_failure[n]`` is how many days after failure number ``n + 1``
    the next try is made, in the church's time zone; its length is the most retries allowed.
    """

    method_kind: MethodKind
    retry_on: frozenset[FailureCode]
    days_after_failure: tuple[int, ...]

    @property
    def max_retries(self) -> int:
        return len(self.days_after_failure)


_F = FailureCode

RETRY_RULES: Final[dict[MethodKind, RetryRule]] = {
    MethodKind.BANK: RetryRule(
        method_kind=MethodKind.BANK,
        retry_on=frozenset({_F.INSUFFICIENT_FUNDS}),
        days_after_failure=(3, 5),
    ),
    MethodKind.CARD: RetryRule(
        method_kind=MethodKind.CARD,
        retry_on=frozenset(
            {
                _F.INSUFFICIENT_FUNDS,
                _F.GENERIC_DECLINE,
                _F.DO_NOT_HONOR,
                _F.TRY_AGAIN_LATER,
                _F.PROCESSING_ERROR,
            }
        ),
        days_after_failure=(1, 3, 5),
    ),
}

BLOCKS_PAYMENT_METHOD: Final[frozenset[FailureCode]] = frozenset(
    {
        _F.EXPIRED_CARD,
        _F.LOST_OR_STOLEN,
        _F.FRAUD_SUSPECTED,
        _F.CARD_NOT_SUPPORTED,
        _F.ACCOUNT_CLOSED,
        _F.NO_ACCOUNT,
        _F.INVALID_ACCOUNT,
        _F.DEBIT_NOT_AUTHORIZED,
        _F.AUTHORIZATION_REVOKED,
        _F.PAYMENT_STOPPED,
        _F.ACCOUNT_FROZEN,
    }
)
"""Failures after which the payment method is marked ``blocked`` and every schedule using it
becomes ``blocked``; the giver is emailed to choose another way to give. Never retried."""

EMAIL_GIVER_AFTER_EVERY_FAILURE: Final = True
CATCH_UP_MISSED_GIFTS: Final = False
"""A due date that passed while a schedule was paused, blocked, switched off or over the
daily ceiling is skipped, never charged later. Switching giving off skips that day's
recurring gifts for good (decision 35)."""

MAX_DAYS_LATE: Final = 3
"""A due gift the daily run missed may be charged at most this many days after its due date,
**measured from the church's real today** (``local_date(clock.now(), zone)``), never from a
run date passed in (decision 3, review scheduler H1). Beyond it the gift is skipped and the
giver (``TemplateKind.GIFT_SKIPPED``) and officers (``AlertCode.GIFT_SKIPPED``) told."""

RETRY_EXPIRES_AFTER: Final = timedelta(days=10)
"""A ``failed`` gift waiting for a retry is cancelled (``GiftEventReason.RETRY_EXPIRED``) once
its ``due_date`` (or, for a one-time gift, its creation date) is this far behind the church's
today; no retry date is ever set beyond it (decision 4, review scheduler M1). The giver and
officers are told (``AlertCode.GIFT_FAILED_FINAL``)."""


def next_retry_in_days(method_kind: MethodKind, failure: FailureCode, failures: int) -> int | None:
    """Days until the next try after the ``failures``-th failure (1 for the first) of a gift,
    or ``None`` if it must not be tried again."""
    rule = RETRY_RULES[method_kind]
    if failure in BLOCKS_PAYMENT_METHOD or failure not in rule.retry_on:
        return None
    if not 1 <= failures <= rule.max_retries:
        return None
    return rule.days_after_failure[failures - 1]


# --- One worker at a time (ENGINEERING-STANDARDS M6; review M6) ---------------------------


class LockName(StrEnum):
    """PostgreSQL advisory locks, one per (job, church). The key is
    ``hashtextextended('<name>:<tenant uuid>', 0)``, computed by the database
    (``ADVISORY_TRY_LOCK``), so every process agrees on it. ``AUDIT_LOG`` and ``PAYOUTS`` are
    taken by database triggers and listed only so no job reuses them."""

    SCHEDULER = "giving.scheduler"
    RESOLVER = "giving.resolver"
    EVENTS_CATCH_UP = "giving.events_catch_up"
    OUTBOX = "giving.outbox"
    PAYOUT_PULL = "giving.payout_pull"
    AUDIT_LOG = "giving.audit_log"  # taken by audit_log_chain()
    PAYOUTS = "giving.payouts"  # taken by the payout and sign-off triggers
    # Locks the packages took under names of their own in Phase 1 (contract-gaps 30), and the
    # ones the fix phase needs. Transaction-level (``pg_advisory_xact_lock``) unless noted.
    TENANT_STATUS = "giving.tenant_status"  # P01: a church's status change (xact)
    VAULT_KEYS = "giving.vault.keys"  # P02: exclusive to change keys, shared to use them
    USER_ROLES = "giving.user_roles"  # P10: one role change per church at a time (xact)
    CHECKOUT = "giving.checkout"  # P05: one completion per checkout page (xact; the key is
    #                               ``lock_text_for_ref``, the page's reference, per church)
    RATE_CHECK = "giving.rate_check"  # P08: one rate-check update at a time (xact)
    STATEMENT = "giving.statement"  # P11: one (giver, year) statement at a time (xact; key
    #                                 ``lock_text_for_ref`` with ``<giver id>:<year>``)
    TOTALS_SNAPSHOT = "giving.totals_snapshot"  # P10: one snapshot publisher (xact)
    SIGN_IN_QUEUE = "giving.sign_in_queue"  # P09: one sign-in queue worker (session)
    TOTP_CHECK = "giving.totp_check"  # P09: one code check per user at a time (xact; key
    #                                   ``lock_text_for_ref`` with the user id; fix A item 9)
    CUSTOMER = "giving.customer"  # P05: one processor customer per giver (xact; key
    #                               ``lock_text_for_ref`` with the giver id; decision 5)
    OPS_JOB = "giving.ops.job"  # I1: one runner of each operations job across all churches
    #                             (session; key ``lock_text_for_job``)


ADVISORY_TRY_LOCK: Final = "select pg_try_advisory_lock(hashtextextended(%s, 0))"
"""Run with ``lock_text(name, tenant_id)``. Session-level: a job takes it on one connection
it holds for the whole run and **releases it itself** with ``ADVISORY_UNLOCK`` in a
``finally``. Do not rely on the pool's reset to release it (review scheduler section 8:
a lock was seen still held), and never run behind a transaction-mode pooler. ``false``
means another worker has it: stop quietly."""

ADVISORY_UNLOCK: Final = "select pg_advisory_unlock(hashtextextended(%s, 0))"

ADVISORY_XACT_LOCK: Final = "select pg_advisory_xact_lock(hashtextextended(%s, 0))"
"""A transaction-level lock, released when the transaction ends. Every package takes its
locks with this text or ``ADVISORY_TRY_LOCK`` and a ``lock_text``/``lock_text_for_ref``
key, never with a name of its own."""


def lock_text(name: LockName, tenant_id: TenantId) -> str:
    """The text whose hash is the advisory lock key of a job for one church."""
    if name in {LockName.AUDIT_LOG, LockName.PAYOUTS}:
        raise InvalidInput("that lock belongs to the database's own triggers")
    return f"{name.value}:{tenant_id}"


def lock_text_for_job(job: str) -> str:
    """The key of the lock one operations job holds while it runs (``LockName.OPS_JOB``),
    across every church: ``giving.ops.job:<job>``."""
    if not job or not job.replace("_", "").isalnum() or not job.islower():
        raise InvalidInput("a job's name is lower-case words joined by _")
    return f"{LockName.OPS_JOB.value}:{job}"


def lock_text_for_ref(name: LockName, tenant_id: TenantId, ref: str) -> str:
    """The key of a lock on one thing of one church (a checkout page, a giver's customer, a
    giver's statement year): ``<name>:<tenant>:<ref>``."""
    if not ref or any(c.isspace() for c in ref):
        raise InvalidInput("a lock reference is an id without spaces")
    return f"{lock_text(name, tenant_id)}:{ref}"


# --- Schedules and the daily run (P06) --------------------------------------------------------


@dataclass(frozen=True, slots=True)
class NewSchedule:
    """What ``create_pending_schedule`` needs. Anchors as ``schedules`` stores them: weekly
    and biweekly use ``anchor_weekday`` (ISO 1-7, equal to ``start_date``'s weekday); monthly
    ``anchor_day_1``; semimonthly ``anchor_day_1 < anchor_day_2``. ``start_date`` is a date
    in the church's time zone and is the first due date. A covered fee is fixed here, with
    the rate and the one method it was worked out for (review M11), and shown in the
    authorization; it changes only when the giver changes the schedule."""

    giver_id: GiverId
    fund_id: FundId
    amount_cents: Cents
    cadence: Cadence
    start_date: date
    anchor_weekday: int | None = None
    anchor_day_1: int | None = None
    anchor_day_2: int | None = None
    fee_cover_cents: Cents = NO_CENTS
    fee_rate: FeeRate | None = None
    method_kind: MethodKind | None = None


class DueDates(Protocol):
    """The calendar rule, pure (P06 implements ``scheduler.calendar.next_due_date``)."""

    def __call__(
        self,
        cadence: Cadence,
        *,
        start_date: date,
        anchor_weekday: int | None,
        anchor_day_1: int | None,
        anchor_day_2: int | None,
        after: date,
    ) -> date:
        """The first due date strictly after ``after`` (or ``start_date`` if that is later).
        Monthly and semimonthly days past a month's end fall on its last day (PLAN 4.2);
        biweekly counts in 14-day steps from ``start_date``. Dates only: the church's time
        zone was applied when "today" was worked out (``local_date(clock.now(), zone)``),
        so clock changes cannot move a due date."""
        ...


@dataclass(frozen=True, slots=True)
class GiverSchedule:
    """One of a giver's repeating gifts as Manage My Giving lists it (join note item 7): ids,
    cents, codes and dates only, nothing sealed."""

    id: ScheduleId
    fund_id: FundId
    amount_cents: Cents
    fee_cover_cents: Cents
    cadence: str
    next_due_date: date | None
    status: str
    payment_method_id: PaymentMethodId | None
    method_kind: str | None


class SchedulerApi(Protocol):
    """P06 (``giving.scheduler``). The only writer of ``schedules`` and ``scheduler_runs``.

    **The recurring set-up order (decision D28), shared with P05:**

    1. P05 calls ``create_pending_schedule`` (status ``pending_setup``).
    2. If the first gift is taken now, P05 creates it with the ledger, linked to the
       schedule with ``due_date = start_date``, and sends the giver to a payment-mode
       checkout that saves the method; otherwise a set-up-mode checkout.
    3. On completion (return or webhook, whichever is first; idempotent) P05 saves the
       method (P02), records the authorization (P03) for this schedule and method, and
       calls ``activate_schedule``.
    4. If the checkout expires, P05 calls ``cancel_schedule``; the first gift, if any, is
       cancelled with ``checkout_expired``.

    The scheduler never charges a ``pending_setup`` schedule, and the database refuses a
    second gift for any (schedule, date).
    """

    def create_pending_schedule(
        self, conn: Conn, schedule: NewSchedule, *, at: datetime
    ) -> ScheduleId: ...

    def activate_schedule(
        self,
        conn: Conn,
        schedule_id: ScheduleId,
        *,
        payment_method_id: PaymentMethodId,
        authorization_id: AuthorizationId,
        first_gift_taken: bool,
        at: datetime,
    ) -> None:
        """Make it ``active``. ``next_due_date`` becomes the due date after ``start_date``
        when the first gift was taken at checkout, else ``start_date``. Only for a method that
        is ``active`` (a bank awaiting micro-deposits never activates a schedule)."""
        ...

    def set_setup_checkout(
        self,
        conn: Conn,
        schedule_id: ScheduleId,
        *,
        checkout_ref: str,
        account_id: ProviderAccountId,
        at: datetime,
    ) -> None:
        """Record the set-up page of a ``pending_setup`` schedule and the processor account it
        was made on, once (contract-gaps 15). P05 completes and expires set-ups with that
        account (``provider_for_account``) and asks the processor before cancelling one."""
        ...

    def change_schedule(
        self, conn: Conn, schedule_id: ScheduleId, change: ScheduleChange, *, at: datetime
    ) -> None:
        """A giver's (or, audited by I1, a staff member's) change of amount, method or dates
        (contract-gaps 23). The new authorization was recorded first, for this schedule and
        the change's method (``CheckoutApi.record_change_authorization``); the old one is
        revoked here. Refuses (``Conflict``, never a raw database error) a blocked or removed
        method (review L5), and a start date that is not a due date of the rule (review L3).
        Queues ``schedule_changed``."""
        ...

    def next_date_for_change(
        self,
        conn: Conn,
        schedule_id: ScheduleId,
        *,
        cadence: Cadence,
        anchor_weekday: int | None = None,
        anchor_day_1: int | None = None,
        anchor_day_2: int | None = None,
    ) -> date:
        """The first due date the schedule would have with these days (fix-round-3 item 2):
        shown to the giver before they confirm, and the only ``start_date`` a
        ``ScheduleChange`` with new days may carry (``change_schedule`` refuses any other with
        ``Conflict``). Never two charges in one giving period: after the last gift that took,
        may take or may have taken money, the first day of the next period (monthly and twice
        a month, the next calendar month; weekly and every two weeks, one full period after
        that due date), never before today, never on a date that already has a gift."""
        ...

    def record_failure(
        self,
        conn: Conn,
        gift_id: GiftId,
        attempt_id: AttemptId,
        failure_code: FailureCode,
        *,
        at: datetime,
    ) -> None:
        """**The single owner of the rules for a failure learned later** (decision 7): a
        saved charge (or a checkout's first gift) that the processor reported failed after
        we had moved on, typically a bank debit days later. P07 has finished the attempt and
        moved the gift to ``failed`` in the same transaction; this emails the giver, then sets
        the next retry (``next_retry_in_days`` counting this gift's ``failed`` and
        ``requires_action`` attempts, capped by ``RETRY_EXPIRES_AFTER``) or, for a
        ``BLOCKS_PAYMENT_METHOD`` code, blocks the method (unless already ``removed``),
        blocks every schedule using it, revokes their authorizations and queues
        ``payment_method_blocked``. Its own side effects run in a savepoint: a refusal there
        never undoes the gift's move (R4, review webhooks F1)."""
        ...

    def schedules_for_giver(self, conn: Conn, giver_id: GiverId) -> list[GiverSchedule]:
        """The giver's repeating gifts that were set up (not ``pending_setup``), newest first.
        The caller has had ``decide`` allow ``VIEW_OWN_GIVING`` for this giver."""
        ...

    def all_schedules(self, conn: Conn) -> list[tuple[GiverId, GiverSchedule]]:
        """Every schedule of the church set up (not ``pending_setup``), with its giver's
        random id, oldest first: the steward's church export (fix-round-2 C5)."""
        ...

    def pause_schedule(self, conn: Conn, schedule_id: ScheduleId, *, at: datetime) -> None: ...
    def resume_schedule(self, conn: Conn, schedule_id: ScheduleId, *, at: datetime) -> None:
        """Due dates that passed while paused are skipped (``CATCH_UP_MISSED_GIFTS``)."""
        ...

    def cancel_schedule(self, conn: Conn, schedule_id: ScheduleId, *, at: datetime) -> None:
        """Final. Revokes its authorization (``schedule_cancelled``) and queues
        ``schedule_cancelled``."""
        ...

    def block_schedules_using(
        self, conn: Conn, payment_method_id: PaymentMethodId, *, at: datetime
    ) -> list[ScheduleId]: ...

    def run_day(self, tenant_id: TenantId, *, run_date: date) -> None:
        """One church's daily run: under ``LockName.SCHEDULER`` and a ``scheduler_runs``
        row; ``require_giving_enabled(recurring=True)``; for each due schedule, the M9
        re-check, the gift (ledger), the attempt row, then ``charge_saved`` with the
        attempt's key; stops before passing the daily ceiling (``officer_alert``). The
        implementation is built with the pool, the ``ProviderFactory``, the ``Clock``, the
        ``KeyVault`` and the other packages' APIs, not given them per call.

        **Runs only for today** (decision 3): ``run_date`` must equal
        ``local_date(clock.now(), zone)``; any other date raises ``InvalidInput``. Lateness
        (``MAX_DAYS_LATE``) and the daily ceiling (``Limits.daily_run_ceiling_cents``, per
        real day) are measured from that date. Each item's failure is isolated, recorded and
        alerted (R1, R2); one stuck gift never stops the ones behind it. Expired retries
        (``RETRY_EXPIRES_AFTER``) are cancelled here. Before each item the run checks its own
        ``scheduler_runs`` row is still ``running`` and stops if it was closed (review M2)."""
        ...

    def resolve_unknown(self, tenant_id: TenantId) -> None:
        """Under ``LockName.RESOLVER``: every ``unknown`` attempt whose ``next_check_at`` has
        come, by ``contracts.provider.resolver_action`` and ``resolve_lookup`` with
        ``created_after = started_at - LOOKUP_SLACK``; and every ``started`` saved-charge
        attempt older than an hour, marked ``unknown`` (review L2). Visits suspended and
        closed churches too (decision 28) but never replays a charge for them. An item that
        errors is rescheduled (``record_unknown_check``) and set aside after its tries
        (review L1, R2)."""
        ...


@dataclass(frozen=True, slots=True)
class ScheduleChange:
    """A giver's change to a schedule: new amount, new method, new dates, or several. Every
    change is a new authorization (``RevocationReason.GIVER_CHANGED_GIFT`` or
    ``GIVER_CHANGED_METHOD`` for the old one), which P05 or I1 records first, for this
    schedule and ``payment_method_id``. ``cadence`` with ``start_date`` and the anchors
    changes the dates; leave ``cadence`` ``None`` to keep them. A covered fee is the one
    worked out for ``method_kind``, which must be the new method's kind."""

    payment_method_id: PaymentMethodId
    authorization_id: AuthorizationId
    amount_cents: Cents
    fee_cover_cents: Cents = NO_CENTS
    fee_rate: FeeRate | None = None
    method_kind: MethodKind | None = None
    cadence: Cadence | None = None
    start_date: date | None = None
    anchor_weekday: int | None = None
    anchor_day_1: int | None = None
    anchor_day_2: int | None = None
