# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the daily run and the resolver share: the M9 re-check, the saved-charge request, and
how a processor's answer is written down (ENGINEERING-STANDARDS M4, M5, M9; PLAN 4.2).

Every function here runs inside the caller's ``tenant_tx`` and changes gifts and attempts
only through ``LedgerApi`` and payment methods only through ``GiversApi``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Final

from giving.contracts.email import Recipient, RecipientKind, TemplateKind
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
    CardBrand,
    ChargeResult,
    ChargeStatus,
    FailureCode,
    Funding,
    MethodKind,
    SavedChargeRequest,
    saved_charge_description,
)
from giving.contracts.reasons import GiftEventReason, RevocationReason
from giving.contracts.scheduler import BLOCKS_PAYMENT_METHOD, next_retry_in_days
from giving.core.clock import local_date
from giving.core.errors import InvalidInput
from giving.scheduler import repository as repo

if TYPE_CHECKING:
    from giving.contracts.audit import JsonValue
    from giving.contracts.email import EnqueueEmail
    from giving.contracts.givers import GiversApi, PaymentMethodRecord
    from giving.contracts.ledger import AttemptRecord, GiftRecord, LedgerApi
    from giving.contracts.provider import ProviderFactory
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
"""How many times a gift is tried again after a charge was proved never sent."""


@dataclass(frozen=True, slots=True)
class SchedulerDeps:
    """Everything the scheduler is built with (``SchedulerApi.run_day``: "built with the
    pool, the ``ProviderFactory``, the ``Clock``, the ``KeyVault`` and the other packages'
    APIs, not given them per call")."""

    pool: Pool
    clock: Clock
    vault: KeyVault
    tenancy: TenancyApi
    ledger: LedgerApi
    givers: GiversApi
    providers: ProviderFactory
    enqueue_email: EnqueueEmail
    replay_window: timedelta = field(default=timedelta(hours=20))


def present[T](value: T | None) -> T:
    """A value the surrounding rows or contract types guarantee. ``InvalidInput`` if it is
    missing all the same (so a broken guarantee stops the work instead of guessing)."""
    if value is None:
        raise InvalidInput("a value this step relies on is missing")
    return value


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


# --- Writing down an answer --------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Answer:
    """A processor's answer about one attempt, from ``charge_saved`` or from a lookup."""

    result: ChargeResult
    created_at: datetime | None = None
    funding: Funding | None = None
    card_brand: CardBrand | None = None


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
        card = method.kind is MethodKind.CARD
        ledger.move_gift(
            conn,
            gift.id,
            GiftStatus.SUCCEEDED,
            reason=_reason(GiftEventReason.PAYMENT_SUCCEEDED, by_resolver),
            at=at,
            zone=place.zone,
            attempt_id=attempt_id,
            payment=PaymentFacts(
                payment_ref=present(result.payment_ref),
                method_kind=method.kind,
                payment_created_at=answer.created_at or at,
                # FIX-PHASE(scheduler): the processor's time and amount (PaymentState after
                # fetch_payment), never our clock (decision 1, 6).
                succeeded_at=answer.created_at or at,
                amount_cents=gift.total_cents,
                payment_method_id=method.id,
                funding=(answer.funding or method.funding) if card else None,
                card_brand=(answer.card_brand or method.card_brand) if card else None,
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
    after_failure(deps, conn, place, gift, attempt_id, method, code)


def _reason(reason: GiftEventReason, by_resolver: bool) -> GiftEventReason:
    return GiftEventReason.RESOLVER_FOUND_PAYMENT if by_resolver else reason


def after_failure(
    deps: SchedulerDeps,
    conn: Conn,
    place: Place,
    gift: GiftRecord,
    attempt_id: AttemptId,
    method: PaymentMethodRecord,
    code: FailureCode,
) -> None:
    """The retry rules (PLAN 4.2): email the giver after every failure; block the method
    after a failure that means it can never be used again; otherwise retry only for the
    allowed reasons, only the allowed number of times."""
    email(
        deps, conn, TemplateKind.GIFT_FAILED, giver(gift.giver_id),
        {"gift_id": str(gift.id), "attempt_id": str(attempt_id), "failure_code": code.value},
        at=place.at,
    )  # fmt: skip
    if code in BLOCKS_PAYMENT_METHOD:
        deps.ledger.set_next_attempt(conn, gift.id, None, at=place.at)
        block_method(deps, conn, method, code, at=place.at)
        return
    failures = repo.count_attempts(conn, gift.id, ("failed", "requires_action"))
    days = next_retry_in_days(method.kind, code, failures)
    # FIX-PHASE(scheduler): cap the retry date at due_date + RETRY_EXPIRES_AFTER (decision 4).
    deps.ledger.set_next_attempt(
        conn, gift.id, None if days is None else place.today + timedelta(days=days), at=place.at
    )


def failure_learned_later(
    deps: SchedulerDeps,
    conn: Conn,
    gift_id: GiftId,
    attempt_id: AttemptId,
    code: FailureCode,
    *,
    at: datetime,
) -> None:
    """The retry rules for a failure learned after the run (a bank debit that came back
    days later), once the caller has finished the attempt and moved the gift to
    ``failed``. A gift that is not a schedule's is not the scheduler's to retry."""
    gift = deps.ledger.get_gift(conn, gift_id)
    if gift.schedule_id is None or gift.payment_method_id is None:
        return
    method = deps.givers.get_payment_method(conn, gift.payment_method_id)
    zone = deps.tenancy.get_settings(conn).time_zone
    after_failure(deps, conn, Place(zone, local_date(at, zone), at), gift, attempt_id, method, code)


def block_method(
    deps: SchedulerDeps,
    conn: Conn,
    method: PaymentMethodRecord,
    code: FailureCode,
    *,
    at: datetime,
) -> None:
    """Mark the method blocked, block every schedule using it, and tell the giver."""
    if method.status in {PaymentMethodStatus.ACTIVE, PaymentMethodStatus.PENDING_VERIFICATION}:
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
        repo.set_status(conn, schedule_id, ScheduleStatus.BLOCKED, at=at)
        revoke(deps, conn, schedule, RevocationReason.PAYMENT_METHOD_BLOCKED, at=at)
        cancel_waiting(
            deps, conn, schedule_id, GiftEventReason.PAYMENT_METHOD_BLOCKED, zone=zone, at=at
        )
    return blocked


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
    waiting after a charge that was never sent)."""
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


# --- Unknown and never sent --------------------------------------------------------------------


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
