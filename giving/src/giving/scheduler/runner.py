# SPDX-License-Identifier: AGPL-3.0-or-later
"""One church's daily run (PLAN 4.2; ENGINEERING-STANDARDS M4, M5, M6, M9;
DECISIONS-AFTER-REVIEW 2, 3, 4, 35, R1-R3).

**Only today.** A run is for the church's real today (``local_date(clock.now(), zone)``) and
refuses any other date (decision 3, review H1): a missed day is never run later, lateness is
measured from today, and the daily ceiling is per real day.

**One worker.** The run holds the church's ``LockName.SCHEDULER`` advisory lock on a
connection it keeps for the whole run, and writes a ``scheduler_runs`` row whose unique
index allows one ``running`` row per church. Either alone stops a second runner. Every item
starts by locking that row and stops the run if it is no longer ``running`` (a later run
closed it as abandoned after this one lost its lock; review M2).

**Write, then ask.** For each gift the run commits, in one transaction, the M9 re-check, the
gift (one per schedule and date: the database refuses a second), the schedule's next due
date and the attempt row with its derived request label. Only then does it call the
processor, outside any transaction, and record the answer in a second transaction, and only
while the attempt is still ``started`` (otherwise the resolver owns it). A run that stops at
any point leaves either nothing (the first transaction rolled back, and the date is still
due) or an attempt row: the next run (or the resolver, after an hour) marks every such
``started`` attempt ``unknown`` and the resolver finds out what happened. Nothing is ever
charged with a new label while an earlier one might have worked.

**Order.** Abandoned attempts; retries that expired (cancelled); gifts that wait after a
charge refused unsent; retries that are due; then schedules that are due. Each item in its
own transaction; one that fails is counted in ``stuck_items``, set aside after its tries and
alerted, and the run goes on (R2).

**Stops.** An off switch: due dates are skipped for good and the givers and officers told
(``CATCH_UP_MISSED_GIFTS``, decision 35). The daily ceiling: the gift that would pass it, and
every due gift after it, is recorded and cancelled (``over_daily_ceiling``), the officers are
told, and the run stops. The processor unreachable: the run stops and what is left waits.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from enum import StrEnum
from functools import partial
from typing import TYPE_CHECKING, Final

from psycopg import errors as pg_errors

from giving.contracts.email import AlertCode, TemplateKind
from giving.contracts.ledger import (
    AttemptKind,
    AttemptOutcome,
    AttemptStatus,
    GiftStatus,
    NewGift,
    ScheduleStatus,
)
from giving.contracts.provider import (
    FailureCode,
    OutcomeUnknown,
    ProviderError,
    ProviderUnavailable,
)
from giving.contracts.reasons import GiftEventReason
from giving.contracts.scheduler import (
    ADVISORY_TRY_LOCK,
    ADVISORY_UNLOCK,
    MAX_DAYS_LATE,
    RETRY_EXPIRES_AFTER,
    LockName,
    lock_text,
)
from giving.contracts.stuck import StuckKind
from giving.core.clock import local_date
from giving.core.errors import InvalidInput, SwitchedOff
from giving.db.tx import tenant_tx
from giving.scheduler import repository as repo
from giving.scheduler.calendar import due_dates, next_due_date
from giving.scheduler.charging import (
    MAX_NOT_SENT_RETRIES,
    Answer,
    ChargeContext,
    NotWanted,
    Place,
    SchedulerDeps,
    alert,
    ask_a_person,
    block_method,
    block_schedule,
    cancel_gift,
    charge_request,
    check_wanted,
    email,
    error_code,
    final_failure,
    giver,
    mark_unknown,
    present,
    read_answer,
    record_answer,
    retry_on,
    skipped,
)

if TYPE_CHECKING:
    from giving.contracts.ledger import AttemptRecord, GiftRecord
    from giving.contracts.provider import BoundProvider
    from giving.contracts.tenancy import TenantSettings
    from giving.core.ids import AttemptId, GiftId, ScheduleId, SchedulerRunId, TenantId
    from giving.db.pool import Conn

STALE_RUN_AFTER: Final = timedelta(hours=1)
"""A ``running`` row older than this, found while holding the lock, belongs to a run that
died; it is closed as ``failed`` (``abandoned``). A younger one means another runner may be
alive: stop quietly."""


class Outcome(StrEnum):
    """How a run ended (``scheduler_runs.outcome``), plus ``busy``: nothing was done
    because another run holds the church."""

    BUSY = "busy"
    COMPLETED = "completed"
    STOPPED_CEILING = "stopped_ceiling"
    STOPPED_SWITCH = "stopped_switch"
    FAILED = "failed"


class _Stop(StrEnum):
    CEILING = "ceiling"
    SWITCH = "switch"
    UNAVAILABLE = "unavailable"
    CLOSED = "closed"


class _RunClosedError(Exception):
    """This run's row was closed under it (review M2): stop at once, write nothing more."""


ERROR_PROVIDER_UNAVAILABLE: Final = "provider_unavailable"
ERROR_ITEM_FAILED: Final = "item_failed"


@dataclass(frozen=True, slots=True)
class RunReport:
    outcome: Outcome
    run_id: SchedulerRunId | None = None
    error_code: str | None = None


@dataclass(frozen=True, slots=True)
class _Charge:
    """A charge whose attempt row is committed and which may now be sent."""

    gift: GiftRecord
    attempt: AttemptRecord
    context: ChargeContext
    retry: bool


def run_day(deps: SchedulerDeps, tenant_id: TenantId, run_date: date) -> RunReport:
    """Run one church's day under its scheduler lock. ``busy`` if another run holds it."""
    key = lock_text(LockName.SCHEDULER, tenant_id)
    with deps.pool.connection() as lock_conn:
        locked = lock_conn.execute(ADVISORY_TRY_LOCK, (key,)).fetchone()
        if not (locked and locked[0]):
            return RunReport(Outcome.BUSY)
        try:
            return _Run(deps, tenant_id, run_date).go()
        finally:
            lock_conn.execute(ADVISORY_UNLOCK, (key,))


class _Run:
    def __init__(self, deps: SchedulerDeps, tenant_id: TenantId, run_date: date) -> None:
        self.deps = deps
        self.tenant_id = tenant_id
        self.run_date = run_date
        self.run_id: SchedulerRunId | None = None
        self.zone = ""
        self.provider: BoundProvider | None = None
        self.item_errors = 0
        self.alerted = False
        self.set_aside: set[str] = set()

    # --- the frame ----------------------------------------------------------------------

    def go(self) -> RunReport:
        if not self._open():
            return RunReport(Outcome.BUSY)
        try:
            outcome, error = self._work()
        except Exception as exc:  # recorded on the run row, then re-raised
            self._close(Outcome.FAILED, error_code(exc))
            raise
        self._close(outcome, error)
        return RunReport(outcome, self.run_id, error)

    def _open(self) -> bool:
        now = self.deps.clock.now()
        try:
            with tenant_tx(self.deps.pool, self.tenant_id) as conn:
                self.zone = self.deps.tenancy.get_settings(conn).time_zone
                if self.run_date != local_date(now, self.zone):
                    raise InvalidInput("a run is for the church's today only (decision 3)")
                running = repo.running_run(conn)
                if running is not None:
                    if now - running.started_at < STALE_RUN_AFTER:
                        return False
                    repo.finish_run(
                        conn, running.id, "failed", at=now, error_code=repo.STALE_RUN_ERROR
                    )
                self.run_id = repo.start_run(conn, self.tenant_id, self.run_date, at=now)
                self.set_aside = {
                    item.subject_id
                    for item in self.deps.stuck.set_aside_items(conn)
                    if item.kind is StuckKind.SCHEDULED_GIFT
                }
        except pg_errors.UniqueViolation:
            # scheduler_runs_one_running: another runner wrote its row first.
            return False
        return True

    def _close(self, outcome: Outcome, error: str | None) -> None:
        """Close the run's row, unless a later run already closed it (review M2)."""
        with tenant_tx(self.deps.pool, self.tenant_id) as conn:
            repo.finish_run(
                conn,
                present(self.run_id),
                outcome.value,
                at=self.deps.clock.now(),
                error_code=error,
            )

    def _place(self) -> Place:
        now = self.deps.clock.now()
        return Place(zone=self.zone, today=local_date(now, self.zone), at=now)

    def _mine(self, conn: Conn) -> None:
        """Lock the run's row; stop if the run was closed under it (review M2)."""
        if not repo.lock_run_if_running(conn, present(self.run_id)):
            raise _RunClosedError

    # --- the work -----------------------------------------------------------------------

    def _work(self) -> tuple[Outcome, str | None]:
        with tenant_tx(self.deps.pool, self.tenant_id) as conn:
            orphans = repo.orphaned_attempts(conn)
            expired = repo.expired_retries(conn, self.run_date - RETRY_EXPIRES_AFTER)
        stop: _Stop | None = None
        for attempt_id, gift_id in orphans:
            stop = stop or self._item(gift_id, partial(self._orphan, attempt_id, gift_id))
        for gift_id in expired:
            stop = stop or self._item(gift_id, partial(self._expire, gift_id))
        if stop is _Stop.CLOSED:
            return Outcome.FAILED, repo.STALE_RUN_ERROR
        try:
            with tenant_tx(self.deps.pool, self.tenant_id) as conn:
                self.deps.tenancy.require_giving_enabled(conn, recurring=True)
                self.provider = self.deps.providers.provider_for(self.tenant_id, conn)
                waiting = repo.waiting_gifts(conn)
                retries = repo.retries_due(conn, self.run_date)
                due = repo.due_schedules(conn, self.run_date)
        except SwitchedOff:
            return self._switched_off()
        for gift_id in waiting:
            stop = stop or self._item(gift_id, partial(self._existing, gift_id, waiting=True))
        for gift_id in retries:
            stop = stop or self._item(gift_id, partial(self._existing, gift_id, waiting=False))
        for schedule_id in due:
            if stop in {None, _Stop.CEILING}:
                result = self._item(schedule_id, partial(self._due, schedule_id, over_ceiling=stop))
                stop = stop or result
        if stop is _Stop.CLOSED:
            return Outcome.FAILED, repo.STALE_RUN_ERROR
        if stop is _Stop.SWITCH:
            return self._switched_off()
        if stop is _Stop.CEILING:
            return Outcome.STOPPED_CEILING, None
        if stop is _Stop.UNAVAILABLE:
            return Outcome.FAILED, ERROR_PROVIDER_UNAVAILABLE
        if self.item_errors:
            return Outcome.FAILED, ERROR_ITEM_FAILED
        return Outcome.COMPLETED, None

    def _item(self, subject: object, work: Callable[[], _Stop | None]) -> _Stop | None:
        """One gift or schedule, isolated (R2): any error of its own is counted in
        ``stuck_items`` (set aside, and alerted once, after its tries) and the run goes on
        with the next one. Its transaction rolled back, or its attempt is left ``started``
        for the next run or the resolver to settle; nothing is charged twice either way."""
        key = str(subject)
        if key in self.set_aside:
            return None
        try:
            stop = work()
        except SwitchedOff:
            return _Stop.SWITCH
        except _RunClosedError:
            return _Stop.CLOSED
        except Exception as exc:  # noqa: BLE001 - R2: any error of one item, never the rest
            # Hardening fix A item 8 (R2 F5): not only GivingError and database errors. No
            # double charge can come of it: the item's attempt row was committed before the
            # processor was asked (R5) and is settled by the resolver with the same key; the
            # run never retries an item it set down, and a later run finds the gift's open
            # attempt and starts no other.
            self.item_errors += 1
            self._stuck(key, exc)
            return None
        with tenant_tx(self.deps.pool, self.tenant_id) as conn:
            self.deps.stuck.resolve(
                conn, kind=StuckKind.SCHEDULED_GIFT, subject_id=key, at=self.deps.clock.now()
            )
        return stop

    def _stuck(self, subject: str, exc: Exception) -> None:
        with tenant_tx(self.deps.pool, self.tenant_id) as conn:
            place = self._place()
            state = self.deps.stuck.record_failure(
                conn,
                kind=StuckKind.SCHEDULED_GIFT,
                subject_id=subject,
                error_code=error_code(exc),
                at=place.at,
            )
            if state.newly_set_aside:
                alert(self.deps, conn, AlertCode.ITEM_SET_ASIDE, subject, place.today, at=place.at)

    def _orphan(self, attempt_id: AttemptId, gift_id: GiftId) -> None:
        """A ``started`` attempt left by a run that died: ``unknown``, for the resolver."""
        with tenant_tx(self.deps.pool, self.tenant_id) as conn:
            self._mine(conn)
            if (
                self.deps.ledger.get_attempt(conn, attempt_id, for_update=True).status
                is AttemptStatus.STARTED
            ):
                mark_unknown(self.deps, conn, gift_id, attempt_id, self._place())

    def _expire(self, gift_id: GiftId) -> None:
        """A failed gift whose retry is now too late (decision 4): cancelled, the giver and
        the officers told."""
        deps = self.deps
        with tenant_tx(deps.pool, self.tenant_id) as conn:
            self._mine(conn)
            gift = deps.ledger.get_gift(conn, gift_id)
            if gift.status is not GiftStatus.FAILED or gift.next_attempt_on is None:
                return
            if deps.ledger.money_held(conn, gift_id):
                return  # money for it arrived: a person decides, the giver is not told "skipped"
            place = self._place()
            cancel_gift(
                deps, conn, gift_id, GiftEventReason.RETRY_EXPIRED, zone=self.zone, at=place.at
            )
            email(
                deps, conn, TemplateKind.GIFT_SKIPPED, giver(gift.giver_id),
                {"schedule_id": str(gift.schedule_id), "day": present(gift.due_date).isoformat()},
                at=place.at,
            )  # fmt: skip
            final_failure(deps, conn, gift, place)

    def _switched_off(self) -> tuple[Outcome, str | None]:
        """Every due date up to today is skipped for good while giving or recurring runs are
        off, and the givers and officers told (decision 35)."""
        with tenant_tx(self.deps.pool, self.tenant_id) as conn:
            due = repo.due_schedules(conn, self.run_date)
        stop = None
        for schedule_id in due:
            stop = stop or self._item(schedule_id, partial(self._skip, schedule_id))
        if stop is _Stop.CLOSED:
            return Outcome.FAILED, repo.STALE_RUN_ERROR
        return Outcome.STOPPED_SWITCH, None

    def _skip(self, schedule_id: ScheduleId) -> None:
        with tenant_tx(self.deps.pool, self.tenant_id) as conn:
            self._mine(conn)
            s = repo.lock_schedule(conn, schedule_id)
            if not self._is_due(s):
                return
            dates = self._dates(s)
            context = self._advance(conn, s, self._place())
            self._tell_skipped(conn, s, dates, context, charged=None)

    def _is_due(self, s: repo.ScheduleRow) -> bool:
        return (
            s.status is ScheduleStatus.ACTIVE
            and s.next_due_date is not None
            and s.next_due_date <= self.run_date
        )

    def _advance(self, conn: Conn, s: repo.ScheduleRow, place: Place) -> ChargeContext | NotWanted:
        """Move a due schedule's next date past the run date, after the M9 re-check. A
        schedule whose method can no longer be used is blocked with every schedule on that
        method, and the giver told (``payment_method_blocked``; review M3); one whose
        authorization was revoked is blocked alone (the database would refuse to touch
        either while it claims to be active)."""
        context = check_wanted(self.deps, conn, s, None)
        if context is NotWanted.METHOD_NOT_USABLE:
            method = self.deps.givers.get_payment_method(conn, present(s.payment_method_id))
            block_method(self.deps, conn, method, FailureCode.OTHER, at=place.at, mark_method=False)
        elif context is NotWanted.AUTHORIZATION_REVOKED:
            block_schedule(self.deps, conn, s, zone=self.zone, at=place.at)
        repo.set_next_due(conn, s.id, self._after_today(s), at=place.at)
        return context

    def _tell_skipped(
        self,
        conn: Conn,
        s: repo.ScheduleRow,
        dates: list[date],
        context: ChargeContext | NotWanted,
        *,
        charged: date | None,
    ) -> None:
        """Every due date passed over without a gift is skipped for good: the officers are
        told, and the giver too unless they were emailed about the blocked method or are no
        longer an active giver (decisions 3, 35; R1)."""
        tell_giver = context not in {NotWanted.METHOD_NOT_USABLE, NotWanted.GIVER_NOT_ACTIVE}
        at = self.deps.clock.now()
        for day in dates:
            if day != charged and not repo.gift_for_date(conn, s.id, day):
                skipped(self.deps, conn, s.id, s.giver_id, day, tell_giver=tell_giver, at=at)

    def _after_today(self, s: repo.ScheduleRow) -> date:
        return next_due_date(
            s.cadence,
            start_date=s.start_date,
            anchor_weekday=s.anchor_weekday,
            anchor_day_1=s.anchor_day_1,
            anchor_day_2=s.anchor_day_2,
            after=self.run_date,
        )

    def _dates(self, s: repo.ScheduleRow) -> list[date]:
        """Every due date from the schedule's next one through the run date, in order."""
        next_due = present(s.next_due_date)
        return list(
            due_dates(
                s.cadence,
                start_date=s.start_date,
                anchor_weekday=s.anchor_weekday,
                anchor_day_1=s.anchor_day_1,
                anchor_day_2=s.anchor_day_2,
                first_after=next_due - timedelta(days=1),
                through=self.run_date,
            )
        )

    def _over_ceiling(self, conn: Conn, settings: TenantSettings, total: int) -> bool:
        ceiling = settings.limits.daily_run_ceiling_cents
        return repo.day_total(conn, self.run_date) + total > ceiling

    def _alert_ceiling(self, conn: Conn) -> None:
        if self.alerted:
            return
        self.alerted = True
        alert(
            self.deps, conn, AlertCode.DAILY_CEILING_REACHED, self.tenant_id, self.run_date,
            at=self.deps.clock.now(),
        )  # fmt: skip

    def _count(self, conn: Conn, *, due: int = 0, charged: int = 0, cents: int = 0) -> None:
        repo.count_into_run(conn, present(self.run_id), due=due, charged=charged, cents=cents)

    # --- a schedule that is due ------------------------------------------------------------

    def _due(self, schedule_id: ScheduleId, *, over_ceiling: _Stop | None) -> _Stop | None:
        deps = self.deps
        with tenant_tx(deps.pool, self.tenant_id) as conn:
            self._mine(conn)
            settings = deps.tenancy.require_giving_enabled(conn, recurring=True)
            s = repo.lock_schedule(conn, schedule_id)
            if not self._is_due(s):
                return None  # changed since the run listed it
            place = self._place()
            self._count(conn, due=1)
            dates = self._dates(s)
            due = dates[-1]
            context = self._advance(conn, s, place)
            wanted = (
                isinstance(context, ChargeContext)
                and (self.run_date - due).days <= MAX_DAYS_LATE
                and not repo.gift_for_date(conn, schedule_id, due)
            )
            self._tell_skipped(conn, s, dates, context, charged=due if wanted else None)
            if not isinstance(context, ChargeContext) or not wanted:
                return None
            gift = deps.ledger.create_gift(
                conn,
                NewGift(
                    giver_id=s.giver_id,
                    fund_id=s.fund_id,
                    provider_account_id=present(self.provider).account_id,
                    amount_cents=s.amount_cents,
                    fee_cover_cents=s.fee_cover_cents,
                    fee_rate=s.fee_rate,
                    method_kind=context.method.kind,
                    payment_method_id=context.method.id,
                    schedule_id=schedule_id,
                    due_date=due,
                ),
                at=place.at,
            )
            if over_ceiling or self._over_ceiling(conn, settings, gift.total_cents):
                cancel_gift(
                    deps, conn, gift.id, GiftEventReason.OVER_DAILY_CEILING,
                    zone=self.zone, at=place.at,
                )  # fmt: skip
                skipped(deps, conn, s.id, s.giver_id, due, tell_giver=True, at=place.at)
                self._alert_ceiling(conn)
                return _Stop.CEILING
            charge = self._start(conn, gift, context, retry=False)
        return self._send(charge)

    # --- a gift that already exists: a retry, or one waiting after "never sent" -----------

    def _existing(self, gift_id: GiftId, *, waiting: bool) -> _Stop | None:
        deps = self.deps
        with tenant_tx(deps.pool, self.tenant_id) as conn:
            self._mine(conn)
            settings = deps.tenancy.require_giving_enabled(conn, recurring=True)
            listed = deps.ledger.get_gift(conn, gift_id)
            s = repo.lock_schedule(conn, present(listed.schedule_id))
            gift = deps.ledger.get_gift(conn, gift_id)
            place = self._place()
            if deps.ledger.money_held(conn, gift_id):
                return None  # money for it arrived: set aside for a person (fix-round-3)
            if waiting:
                if gift.status is not GiftStatus.CREATED:
                    return None
            elif gift.status is not GiftStatus.FAILED or not (
                gift.next_attempt_on and gift.next_attempt_on <= self.run_date
            ):
                return None
            self._count(conn, due=1)
            context = check_wanted(deps, conn, s, gift)
            due = present(gift.due_date)
            late = waiting and (self.run_date - due).days > MAX_DAYS_LATE
            if (
                isinstance(context, NotWanted)
                or gift.provider_account_id != present(self.provider).account_id
                or late
                or repo.count_attempts(conn, gift_id, ("not_sent",)) > MAX_NOT_SENT_RETRIES
            ):
                cancel_gift(
                    deps, conn, gift_id, GiftEventReason.NOT_WANTED_AT_CHARGE_TIME,
                    zone=self.zone, at=place.at,
                )  # fmt: skip
                if waiting:
                    skipped(deps, conn, s.id, gift.giver_id, due, tell_giver=True, at=place.at)
                else:
                    final_failure(deps, conn, gift, place)
                return None
            if self._over_ceiling(conn, settings, gift.total_cents):
                self._alert_ceiling(conn)
                return _Stop.CEILING
            if not waiting:
                deps.ledger.set_next_attempt(conn, gift_id, None, at=place.at)
            charge = self._start(conn, gift, context, retry=not waiting)
        return self._send(charge)

    # --- write, then ask --------------------------------------------------------------------

    def _start(
        self, conn: Conn, gift: GiftRecord, context: ChargeContext, *, retry: bool
    ) -> _Charge:
        attempt = self.deps.ledger.start_attempt(
            conn, gift.id, kind=AttemptKind.SAVED_CHARGE, at=self.deps.clock.now()
        )
        self._count(conn, charged=1, cents=attempt.amount_cents)
        return _Charge(gift=gift, attempt=attempt, context=context, retry=retry)

    def _send(self, charge: _Charge) -> _Stop | None:
        gift, attempt = charge.gift, charge.attempt
        provider = present(self.provider).provider
        request = charge_request(gift, attempt, charge.context)
        try:
            result = provider.charge_saved(request, idempotency_key=attempt.idempotency_key)
        except OutcomeUnknown:
            self._unknown(charge)
            return None
        except ProviderError as exc:
            self._not_sent(charge)
            return _Stop.UNAVAILABLE if isinstance(exc, ProviderUnavailable) else None
        try:
            answer = read_answer(provider, gift, attempt, result)
        except ProviderError:
            self._unknown(charge)  # it was answered, but the payment cannot be read back
            return None
        self._answered(charge, answer)
        return None

    def _still_started(self, conn: Conn, attempt: AttemptRecord) -> bool:
        """Write an answer only while the attempt is still ``started``: if a later run
        marked it ``unknown`` meanwhile, the resolver owns it (review M2)."""
        return (
            self.deps.ledger.get_attempt(conn, attempt.id, for_update=True).status
            is AttemptStatus.STARTED
        )

    def _unknown(self, charge: _Charge) -> None:
        with tenant_tx(self.deps.pool, self.tenant_id) as conn:
            if self._still_started(conn, charge.attempt):
                mark_unknown(self.deps, conn, charge.gift.id, charge.attempt.id, self._place())

    def _not_sent(self, charge: _Charge) -> None:
        """Certainly not received: the attempt is never sent; a new gift waits for the next
        run, a retry for tomorrow (within its retry limit, or it is final)."""
        deps, gift = self.deps, charge.gift
        with tenant_tx(deps.pool, self.tenant_id) as conn:
            if not self._still_started(conn, charge.attempt):
                return
            place = self._place()
            deps.ledger.finish_attempt(
                conn,
                charge.attempt.id,
                AttemptOutcome(AttemptStatus.NOT_SENT),
                at=place.at,
                expect=AttemptStatus.STARTED,
            )
            if charge.retry:
                on = retry_on(gift, place.today + timedelta(days=1), self.zone)
                deps.ledger.set_next_attempt(conn, gift.id, on, at=place.at)
                if on is None:
                    final_failure(deps, conn, gift, place)

    def _answered(self, charge: _Charge, answer: Answer | None) -> None:
        with tenant_tx(self.deps.pool, self.tenant_id) as conn:
            if not self._still_started(conn, charge.attempt):
                return
            place = self._place()
            if answer is None:
                # The processor's payment is not the one asked for: never guessed (decision 6).
                mark_unknown(self.deps, conn, charge.gift.id, charge.attempt.id, place)
                ask_a_person(self.deps, conn, charge.attempt.id, already=False, place=place)
                return
            record_answer(
                self.deps, conn, place, charge.gift, charge.attempt.id, charge.context.method,
                answer, by_resolver=False,
            )  # fmt: skip
