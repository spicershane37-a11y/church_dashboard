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
from datetime import date, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Final, Protocol

from giving.contracts.ledger import NO_CENTS, Cadence
from giving.contracts.provider import FailureCode, MethodKind
from giving.core.errors import InvalidInput
from giving.core.money import Cents

if TYPE_CHECKING:
    from giving.contracts.settings import FeeRate
    from giving.core.ids import (
        AuthorizationId,
        FundId,
        GiverId,
        PaymentMethodId,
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
daily ceiling is skipped, never charged later."""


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


ADVISORY_TRY_LOCK: Final = "select pg_try_advisory_lock(hashtextextended(%s, 0))"
"""Run with ``lock_text(name, tenant_id)``. Session-level: a job takes it on one connection
it holds for the whole run and releases it with ``pg_advisory_unlock`` (the pool also
releases every advisory lock when a connection is returned). ``false`` means another
worker has it: stop quietly."""


def lock_text(name: LockName, tenant_id: TenantId) -> str:
    """The text whose hash is the advisory lock key of a job for one church."""
    if name in {LockName.AUDIT_LOG, LockName.PAYOUTS}:
        raise InvalidInput("that lock belongs to the database's own triggers")
    return f"{name.value}:{tenant_id}"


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
        when the first gift was taken at checkout, else ``start_date``."""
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
        ``KeyVault`` and the other packages' APIs, not given them per call."""
        ...

    def resolve_unknown(self, tenant_id: TenantId) -> None:
        """Under ``LockName.RESOLVER``: every ``unknown`` attempt whose ``next_check_at`` has
        come, by ``contracts.provider.resolver_action`` and ``resolve_lookup``."""
        ...
