# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the daily run and the resolver share: the M9 re-check, the saved-charge request, how
a processor's answer is written down, and the rules after a failure (ENGINEERING-STANDARDS
M4, M5, M9; PLAN 4.2; DECISIONS-AFTER-REVIEW 1, 2, 4, 6, 7, R1, R3, R4).

Every function here runs inside the caller's ``tenant_tx`` and changes gifts and attempts
only through ``LedgerApi`` and payment methods only through ``GiversApi``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Final

from psycopg import Error as DatabaseError

from giving.contracts.email import AlertCode, Recipient, RecipientKind, TemplateKind
from giving.contracts.ledger import (
    AttemptOutcome,
    AttemptStatus,
    GiftStatus,
    GiverStatus,
    PaymentFacts,
    PaymentMethodStatus,
    ScheduleStatus,
)
from giving.contracts.provider import (
    ChargeResult,
    ChargeStatus,
    FailureCode,
    MethodKind,
    PaymentStatus,
    ProviderError,
    SavedChargeRequest,
    saved_charge_description,
)
from giving.contracts.reasons import GiftEventReason, RevocationReason
from giving.contracts.scheduler import (
    BLOCKS_PAYMENT_METHOD,
    RETRY_EXPIRES_AFTER,
    next_retry_in_days,
)
from giving.contracts.stuck import HELD_ATTEMPT_CODE, StuckKind
from giving.core.clock import local_date
from giving.core.errors import GivingError, InvalidInput
from giving.db.stuck import stuck_items
from giving.scheduler import repository as repo

if TYPE_CHECKING:
    from giving.contracts.audit import JsonValue
    from giving.contracts.email import EnqueueEmail
    from giving.contracts.givers import GiversApi, PaymentMethodRecord
    from giving.contracts.ledger import AttemptRecord, GiftRecord, LedgerApi
    from giving.contracts.provider import PaymentProvider, PaymentState, ProviderFactory
    from giving.contracts.stuck import StuckItemsApi
    from giving.contracts.tenancy import TenancyApi
    from giving.contracts.vault import KeyVault
    from giving.core.clock import Clock
    from giving.core.ids import AttemptId, GiftId, GiverId, PaymentMethodId, ScheduleId
    from giving.db.pool import Conn, Pool

FIRST_UNKNOWN_CHECK: Final = timedelta(minutes=10)
"""How soon the resolver first looks at a charge whose answer was lost."""

UNKNOWN_RECHECK: Final = timedelta(minutes=30)
"""How often the resolver looks again while it still cannot tell."""

NEEDS_PERSON_RECHECK: Final = timedelta(days=1)
"""How often it keeps looking once a person has been asked to decide."""

MAX_NOT_SENT_RETRIES: Final = 2
"""How many times the daily run tries a gift again after its charge was refused unsent
(``ProviderError``: the processor certainly did nothing). A charge whose answer was lost is
never tried again with a new key (decision 2)."""


@dataclass(frozen=True, slots=True)
class SchedulerDeps:
    """Everything the scheduler is built with (``SchedulerApi.run_day``: "built with the
    pool, the ``ProviderFactory``, the ``Clock``, the ``KeyVault`` and the other packages'
    APIs, not given them per call"). ``stuck`` is the shared ``giving.db.stuck`` writer."""

    pool: Pool
    clock: Clock
    vault: KeyVault
    tenancy: TenancyApi
    ledger: LedgerApi
    givers: GiversApi
    providers: ProviderFactory
    enqueue_email: EnqueueEmail
    replay_window: timedelta = field(default=timedelta(hours=20))
    stuck: StuckItemsApi = field(default=stuck_items)


def present[T](value: T | None) -> T:
    """A value the surrounding rows or contract types guarantee. ``InvalidInput`` if it is
    missing all the same (so a broken guarantee stops the work instead of guessing)."""
    if value is None:
        raise InvalidInput("a value this step relies on is missing")
    return value


def error_code(exc: BaseException) -> str:
    """A ``stuck_items`` error code for an exception: its class name, never its message."""
    return f"error.{type(exc).__name__.lower()}"


def email(
    deps: SchedulerDeps,
    conn: Conn,
    kind: TemplateKind,
    recipient: Recipient,
    params: Mapping[str, JsonValue],
    *,
    at: datetime,
) -> None:
    """Queue one email in this transaction (P11 de-duplicates repeats)."""
    deps.enqueue_email(conn, kind=kind, recipient=recipient, params=params, vault=deps.vault, at=at)


def giver(giver_id: GiverId) -> Recipient:
    return Recipient(kind=RecipientKind.GIVER, giver_id=giver_id)


def alert(
    deps: SchedulerDeps, conn: Conn, code: AlertCode, subject: object, day: date, *, at: datetime
) -> None:
    """One officers' alert (R1), at most one per (code, subject, day)."""
    email(
        deps, conn, TemplateKind.OFFICER_ALERT, Recipient(kind=RecipientKind.OFFICERS),
        {"alert": code.value, "subject_id": str(subject), "day": day.isoformat()}, at=at,
    )  # fmt: skip


def skipped(
    deps: SchedulerDeps,
    conn: Conn,
    schedule_id: ScheduleId,
    giver_id: GiverId,
    day: date,
    *,
    tell_giver: bool,
    at: datetime,
) -> None:
    """A schedule's due date that will never be charged (missed by more than
    ``MAX_DAYS_LATE``, switched off, over the ceiling): the giver (``GIFT_SKIPPED``) and the
    officers are told (decisions 3, 35)."""
    if tell_giver:
        email(
            deps, conn, TemplateKind.GIFT_SKIPPED, giver(giver_id),
            {"schedule_id": str(schedule_id), "day": day.isoformat()}, at=at,
        )  # fmt: skip
    alert(deps, conn, AlertCode.GIFT_SKIPPED, schedule_id, day, at=at)


# --- The M9 re-check ---------------------------------------------------------------------------


class NotWanted(StrEnum):
    """Why a charge must not be made now (ENGINEERING-STANDARDS M9)."""

    SCHEDULE_NOT_ACTIVE = "schedule_not_active"
    METHOD_NOT_USABLE = "method_not_usable"
    AUTHORIZATION_REVOKED = "authorization_revoked"
    GIVER_NOT_ACTIVE = "giver_not_active"
    NO_CUSTOMER = "no_customer"
    TERMS_CHANGED = "terms_changed"  # the gift no longer matches what the giver agreed to


@dataclass(frozen=True, slots=True)
class ChargeContext:
    """What a charge needs besides the gift and attempt rows."""

    method: PaymentMethodRecord
    customer_ref: str


def check_wanted(
    deps: SchedulerDeps, conn: Conn, schedule: repo.ScheduleRow, gift: GiftRecord | None
) -> ChargeContext | NotWanted:
    """Is this schedule (and, for a retry or replay, this gift) still to be charged? Run in
    the same transaction that then writes the attempt, after locking the schedule row."""
    if (
        schedule.status is not ScheduleStatus.ACTIVE
        or schedule.payment_method_id is None
        or schedule.authorization_id is None
    ):
        return NotWanted.SCHEDULE_NOT_ACTIVE
    method = deps.givers.get_payment_method(conn, schedule.payment_method_id)
    if method.status is not PaymentMethodStatus.ACTIVE:
        return NotWanted.METHOD_NOT_USABLE
    if repo.authorization_revoked(conn, schedule.authorization_id):
        return NotWanted.AUTHORIZATION_REVOKED
    record = deps.givers.get_giver(conn, schedule.giver_id)
    if record.status is not GiverStatus.ACTIVE:
        return NotWanted.GIVER_NOT_ACTIVE
    if not record.processor_customer_ref:
        return NotWanted.NO_CUSTOMER
    if gift is not None and (
        gift.payment_method_id != schedule.payment_method_id
        or gift.amount_cents != schedule.amount_cents
        or gift.fee_cover_cents != schedule.fee_cover_cents
        # The giver moved the gift's days after this gift: its first new date is the start
        # date, which they were shown; nothing is charged before it (fix-round-3 item 2).
        or (gift.due_date is not None and gift.due_date < schedule.start_date)
    ):
        return NotWanted.TERMS_CHANGED
    return ChargeContext(method=method, customer_ref=record.processor_customer_ref)


def charge_request(
    gift: GiftRecord, attempt: AttemptRecord, context: ChargeContext
) -> SavedChargeRequest:
    """The request for an attempt, built only from rows that cannot change while the attempt
    is open, so a replay is identical to the first request (decision D32)."""
    method = context.method
    return SavedChargeRequest(
        customer_ref=context.customer_ref,
        payment_method_ref=method.processor_ref,
        method_kind=method.kind,
        amount_cents=attempt.amount_cents,
        reference=str(gift.id),
        attempt_reference=str(attempt.id),
        description=saved_charge_description(gift.id),
        mandate_ref=method.mandate_ref,
    )


# --- Reading an answer -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Answer:
    """A processor's answer about one attempt. ``payment`` is the payment as the processor
    reports it, required for a success: the gift's date and amount come from it, never from
    our clock (decisions 1, 6)."""

    result: ChargeResult
    payment: PaymentState | None = None
    held: bool = False
    """The charge failed, but its payment could not be shown canceled at the processor, so it
    may still take the money: recorded as ``requires_action`` (it blocks a new attempt, ledger
    M2) and alerted, never freed for a retry (lead decision after I1-ops; R3)."""


def close_failed(
    provider: PaymentProvider, gift: GiftRecord, attempt: AttemptRecord, result: ChargeResult
) -> Answer | None:
    """The answer for a charge that failed. A failed payment is not final at the processor
    (it can still be confirmed and take the money), so before the attempt is closed as
    failed, which frees its gift for a retry with a new payment, the payment is canceled at
    the processor, with no transaction open (R5). Canceled: the failure stands. It took the
    money after all: that success is the answer (R4; ``None`` if it is not exactly the
    payment asked for, so a person decides). It cannot be shown canceled: ``held``."""
    ref = result.payment_ref
    if ref is None:
        return Answer(result)  # no payment was made: nothing can take money
    try:
        state = provider.cancel_payment(ref)
    except ProviderError:
        return _held(result)
    if state.status is PaymentStatus.CANCELED:
        return Answer(result)
    if state.status is PaymentStatus.SUCCEEDED:
        if not payment_matches(state, gift, attempt):
            return None
        return Answer(ChargeResult(ChargeStatus.SUCCEEDED, ref), state)
    if state.status is PaymentStatus.PROCESSING:
        return Answer(ChargeResult(ChargeStatus.PROCESSING, ref), state)
    return _held(result)


def _held(result: ChargeResult) -> Answer:
    return Answer(
        ChargeResult(
            ChargeStatus.REQUIRES_ACTION,
            result.payment_ref,
            result.failure_code or FailureCode.OTHER,
            result.processor_code,
        ),
        held=True,
    )


def payment_matches(payment: PaymentState, gift: GiftRecord, attempt: AttemptRecord) -> bool:
    """The payment is the one this attempt asked for: our gift, our attempt, the amount."""
    return (
        payment.amount_cents == attempt.amount_cents
        and payment.reference == str(gift.id)
        and payment.attempt_reference == str(attempt.id)
    )


def read_answer(
    provider: PaymentProvider, gift: GiftRecord, attempt: AttemptRecord, result: ChargeResult
) -> Answer | None:
    """The answer to record for ``charge_saved``'s ``result``. A success is read back with
    ``fetch_payment`` (a ``ChargeResult`` carries no time or amount; review L6) and is
    ``None`` unless that payment is exactly the one asked for: a person decides. Raises
    ``ProviderError`` when the payment cannot be read: the caller leaves the attempt
    ``unknown`` for the resolver, which never charges with a new key. A failure is closed
    at the processor first (``close_failed``)."""
    if result.status is ChargeStatus.FAILED:
        return close_failed(provider, gift, attempt, result)
    if result.status is not ChargeStatus.SUCCEEDED:
        return Answer(result)
    payment = provider.fetch_payment(present(result.payment_ref))
    if payment.status is not PaymentStatus.SUCCEEDED or not payment_matches(payment, gift, attempt):
        return None
    return Answer(result, payment)


@dataclass(frozen=True, slots=True)
class Place:
    """Where an answer is written: the church, its zone and today's date there."""

    zone: str
    today: date
    at: datetime


def record_answer(
    deps: SchedulerDeps,
    conn: Conn,
    place: Place,
    gift: GiftRecord,
    attempt_id: AttemptId,
    method: PaymentMethodRecord,
    answer: Answer,
    *,
    by_resolver: bool,
) -> None:
    """Finish the attempt and move the gift by the processor's answer, in one transaction."""
    ledger, result, at = deps.ledger, answer.result, place.at
    if result.status is ChargeStatus.SUCCEEDED:
        payment = present(answer.payment)
        card = method.kind is MethodKind.CARD
        ledger.finish_attempt(
            conn,
            attempt_id,
            AttemptOutcome(
                AttemptStatus.SUCCEEDED,
                payment_ref=result.payment_ref,
                processor_code=result.processor_code,
            ),
            at=at,
        )
        ledger.move_gift(
            conn,
            gift.id,
            GiftStatus.SUCCEEDED,
            reason=_reason(GiftEventReason.PAYMENT_SUCCEEDED, by_resolver),
            at=at,
            zone=place.zone,
            attempt_id=attempt_id,
            payment=PaymentFacts(
                payment_ref=payment.payment_ref,
                method_kind=method.kind,
                payment_created_at=payment.created_at,
                # The processor's time of success; its creation time when it reports none
                # (the contract's rule for a synchronous answer). Never our clock.
                succeeded_at=payment.succeeded_at or payment.created_at,
                amount_cents=payment.amount_cents,
                payment_method_id=method.id,
                funding=(payment.funding or method.funding) if card else None,
                card_brand=(payment.card_brand or method.card_brand) if card else None,
                fingerprint=payment.fingerprint,
            ),
        )
        email(
            deps, conn, TemplateKind.GIFT_RECEIPT, giver(gift.giver_id),
            {"gift_id": str(gift.id)}, at=at,
        )  # fmt: skip
        return
    if result.status is ChargeStatus.PROCESSING:
        ledger.finish_attempt(
            conn,
            attempt_id,
            AttemptOutcome(
                AttemptStatus.PROCESSING,
                payment_ref=result.payment_ref,
                processor_code=result.processor_code,
            ),
            at=at,
        )
        ledger.move_gift(
            conn,
            gift.id,
            GiftStatus.PROCESSING,
            reason=_reason(GiftEventReason.PROCESSOR_ACCEPTED, by_resolver),
            at=at,
            zone=place.zone,
            attempt_id=attempt_id,
        )
        return
    code = present(result.failure_code)
    ledger.finish_attempt(
        conn,
        attempt_id,
        AttemptOutcome(
            AttemptStatus.FAILED
            if result.status is ChargeStatus.FAILED
            else AttemptStatus.REQUIRES_ACTION,
            payment_ref=result.payment_ref,
            failure_code=code,
            processor_code=result.processor_code,
        ),
        at=at,
    )
    ledger.move_gift(
        conn,
        gift.id,
        GiftStatus.FAILED,
        reason=_reason(GiftEventReason.PAYMENT_FAILED, by_resolver),
        at=at,
        zone=place.zone,
        attempt_id=attempt_id,
    )
    if answer.held:
        # R1: the officers learn that this gift waits on a payment that may still be taken,
        # and it stays on their list of items set aside (counted by the daily self-check)
        # until the payment is final (migration 0005).
        deps.stuck.set_aside_now(
            conn,
            kind=StuckKind.HELD_ATTEMPT,
            subject_id=str(attempt_id),
            error_code=HELD_ATTEMPT_CODE,
            at=at,
        )
        alert(deps, conn, AlertCode.ITEM_SET_ASIDE, attempt_id, place.today, at=at)
    after_failure(deps, conn, place, gift, attempt_id, method, code)


def _reason(reason: GiftEventReason, by_resolver: bool) -> GiftEventReason:
    return GiftEventReason.RESOLVER_FOUND_PAYMENT if by_resolver else reason


# --- After a failure ---------------------------------------------------------------------------


def retry_limit(gift: GiftRecord, zone: str) -> date:
    """The last day a failed gift may still be tried: ``RETRY_EXPIRES_AFTER`` after its due
    date, or after the day it was made for a gift that has none (decision 4)."""
    start = gift.due_date or local_date(gift.created_at, zone)
    return start + RETRY_EXPIRES_AFTER


def retry_on(gift: GiftRecord, on: date, zone: str) -> date | None:
    """``on``, unless it is past the gift's retry limit: then no retry at all."""
    return on if on <= retry_limit(gift, zone) else None


def final_failure(deps: SchedulerDeps, conn: Conn, gift: GiftRecord, place: Place) -> None:
    """A gift that will not be tried again: the officers are told (R1)."""
    alert(deps, conn, AlertCode.GIFT_FAILED_FINAL, gift.id, place.today, at=place.at)


def after_failure(
    deps: SchedulerDeps,
    conn: Conn,
    place: Place,
    gift: GiftRecord,
    attempt_id: AttemptId,
    method: PaymentMethodRecord | None,
    code: FailureCode,
) -> None:
    """The retry rules (PLAN 4.2): email the giver after every failure; block the method
    after a failure that means it can never be used again; otherwise retry a schedule's gift
    only for the allowed reasons, the allowed number of times, and never past its retry
    limit. Every failure that will not be retried is alerted (R1)."""
    email(
        deps, conn, TemplateKind.GIFT_FAILED, giver(gift.giver_id),
        {"gift_id": str(gift.id), "attempt_id": str(attempt_id), "failure_code": code.value},
        at=place.at,
    )  # fmt: skip
    if code in BLOCKS_PAYMENT_METHOD:
        if method is not None:
            block_method(deps, conn, method, code, at=place.at)
        final_failure(deps, conn, gift, place)
        return
    on = None
    kind = gift.method_kind
    if gift.schedule_id is not None and kind is not None:
        failures = repo.count_attempts(conn, gift.id, ("failed", "requires_action"))
        days = next_retry_in_days(kind, code, failures)
        if days is not None:
            on = retry_on(gift, place.today + timedelta(days=days), place.zone)
    deps.ledger.set_next_attempt(conn, gift.id, on, at=place.at)
    if on is None:
        final_failure(deps, conn, gift, place)


def record_failure(
    deps: SchedulerDeps,
    conn: Conn,
    gift_id: GiftId,
    attempt_id: AttemptId,
    code: FailureCode,
    *,
    at: datetime,
) -> None:
    """``SchedulerApi.record_failure``: the one owner of the rules for a failure learned
    later (decision 7; contract-gaps 22), after the caller finished the attempt and moved the
    gift to ``failed``. Its own work runs in a savepoint, so a refusal there never undoes the
    caller's move (R4): it is alerted instead (R1)."""
    zone = deps.tenancy.get_settings(conn).time_zone
    place = Place(zone, local_date(at, zone), at)
    gift = deps.ledger.get_gift(conn, gift_id)
    try:
        with conn.transaction():
            method = None
            if gift.payment_method_id is not None:
                method = deps.givers.get_payment_method(conn, gift.payment_method_id)
            after_failure(deps, conn, place, gift, attempt_id, method, code)
    except (GivingError, DatabaseError):
        final_failure(deps, conn, gift, place)


def block_method(
    deps: SchedulerDeps,
    conn: Conn,
    method: PaymentMethodRecord,
    code: FailureCode,
    *,
    at: datetime,
    mark_method: bool = True,
) -> None:
    """Mark the method blocked (unless the giver already removed it, or ``mark_method`` is
    false), block every schedule using it, and tell the giver."""
    if mark_method and method.status in {
        PaymentMethodStatus.ACTIVE,
        PaymentMethodStatus.PENDING_VERIFICATION,
    }:
        deps.givers.set_payment_method_status(conn, method.id, PaymentMethodStatus.BLOCKED, at=at)
    block_schedules(deps, conn, method.id, at=at)
    email(
        deps, conn, TemplateKind.PAYMENT_METHOD_BLOCKED, giver(method.giver_id),
        {"payment_method_id": str(method.id), "failure_code": code.value}, at=at,
    )  # fmt: skip


def block_schedules(
    deps: SchedulerDeps, conn: Conn, payment_method_id: PaymentMethodId, *, at: datetime
) -> list[ScheduleId]:
    """Every active or paused schedule on this method becomes ``blocked``: its authorization
    (for this method) is revoked and the gifts still waiting to be charged on it are
    cancelled. A charge already in flight is left to finish."""
    blocked = repo.schedules_using_method(conn, payment_method_id)
    zone = deps.tenancy.get_settings(conn).time_zone if blocked else ""
    for schedule_id in blocked:
        schedule = repo.lock_schedule(conn, schedule_id)
        block_schedule(deps, conn, schedule, zone=zone, at=at)
    return blocked


def block_schedule(
    deps: SchedulerDeps, conn: Conn, schedule: repo.ScheduleRow, *, zone: str, at: datetime
) -> None:
    """One schedule that can no longer be charged becomes ``blocked``: its authorization is
    revoked and its gifts still waiting to be charged are cancelled."""
    repo.set_status(conn, schedule.id, ScheduleStatus.BLOCKED, at=at)
    revoke(deps, conn, schedule, RevocationReason.PAYMENT_METHOD_BLOCKED, at=at)
    cancel_waiting(
        deps, conn, schedule.id, GiftEventReason.PAYMENT_METHOD_BLOCKED, zone=zone, at=at
    )


def revoke(
    deps: SchedulerDeps,
    conn: Conn,
    schedule: repo.ScheduleRow,
    reason: RevocationReason,
    *,
    at: datetime,
) -> None:
    """Revoke the schedule's authorization, unless it has none or it is already revoked."""
    auth = schedule.authorization_id
    if auth is not None and not repo.authorization_revoked(conn, auth):
        deps.ledger.revoke_authorization(conn, auth, reason=reason, at=at)


def cancel_waiting(
    deps: SchedulerDeps,
    conn: Conn,
    schedule_id: ScheduleId,
    reason: GiftEventReason,
    *,
    zone: str,
    at: datetime,
) -> None:
    """Cancel the schedule's gifts that would otherwise still be charged (a retry, or one
    waiting after a charge that was refused unsent)."""
    for gift_id in repo.gifts_waiting_on_schedule(conn, schedule_id):
        cancel_gift(deps, conn, gift_id, reason, zone=zone, at=at)


def cancel_gift(
    deps: SchedulerDeps,
    conn: Conn,
    gift_id: GiftId,
    reason: GiftEventReason,
    *,
    zone: str,
    at: datetime,
) -> None:
    deps.ledger.set_next_attempt(conn, gift_id, None, at=at)
    deps.ledger.move_gift(conn, gift_id, GiftStatus.CANCELLED, reason=reason, at=at, zone=zone)


# --- Unknown ----------------------------------------------------------------------------------


def mark_unknown(
    deps: SchedulerDeps, conn: Conn, gift_id: GiftId, attempt_id: AttemptId, place: Place
) -> None:
    """The charge may or may not have happened (decision D19): never retried blindly; the
    resolver asks the processor."""
    deps.ledger.finish_attempt(conn, attempt_id, AttemptOutcome(AttemptStatus.UNKNOWN), at=place.at)
    deps.ledger.record_unknown_check(
        conn, attempt_id, next_check_at=place.at + FIRST_UNKNOWN_CHECK, needs_person=False
    )
    deps.ledger.move_gift(
        conn,
        gift_id,
        GiftStatus.UNKNOWN,
        reason=GiftEventReason.OUTCOME_UNKNOWN,
        at=place.at,
        zone=place.zone,
        attempt_id=attempt_id,
    )


def ask_a_person(
    deps: SchedulerDeps, conn: Conn, attempt_id: AttemptId, *, already: bool, place: Place
) -> None:
    """An ``unknown`` attempt no machine can settle (the processor cannot tell, or reports a
    payment that is not the one asked for): flagged, looked at again daily, and the officers
    alerted once (ENGINEERING-STANDARDS M5: "a person decides")."""
    deps.ledger.record_unknown_check(
        conn, attempt_id, next_check_at=place.at + NEEDS_PERSON_RECHECK, needs_person=True
    )
    if not already:
        alert(deps, conn, AlertCode.UNKNOWN_NEEDS_PERSON, attempt_id, place.today, at=place.at)
