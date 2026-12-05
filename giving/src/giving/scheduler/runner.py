# SPDX-License-Identifier: AGPL-3.0-or-later
"""One church's daily run (PLAN 4.2; ENGINEERING-STANDARDS M4, M5, M6, M9).

**One worker.** The run holds the church's ``LockName.SCHEDULER`` advisory lock on a
connection it keeps for the whole run, and writes a ``scheduler_runs`` row whose unique
index allows one ``running`` row per church. Either alone stops a second runner.

**Write, then ask.** For each gift the run commits, in one transaction, the M9 re-check, the
gift (one per schedule and date: the database refuses a second), the schedule's next due
date and the attempt row with its derived request label. Only then does it call the
processor, outside any transaction, and record the answer in a second transaction. A run
that stops at any point leaves either nothing (the first transaction rolled back, and the
date is still due) or an attempt row: the next run marks every such ``started`` attempt
``unknown`` and the resolver finds out what happened. Nothing is ever charged with a new
label while an earlier one might have worked.

**Order.** Gifts that wait after a charge that was never sent; then retries that are due;
then schedules that are due. Each in a fixed order, several to a run.

**Stops.** An off switch: due dates are skipped (``CATCH_UP_MISSED_GIFTS``). The daily
ceiling: the gift that would pass it, and every due gift after it, is recorded and
cancelled (``over_daily_ceiling``), the officers are told, and the run stops. The processor
unreachable: the run stops and what is left waits for the next run.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum
from functools import partial
from typing import TYPE_CHECKING, Final

from psycopg import errors as pg_errors

from giving.contracts.email import Recipient, RecipientKind, TemplateKind
from giving.contracts.ledger import (
    AttemptKind,
    AttemptOutcome,
    AttemptStatus,
    GiftStatus,
    NewGift,
    ScheduleStatus,
)
from giving.contracts.provider import OutcomeUnknown, ProviderError, ProviderUnavailable
from giving.contracts.reasons import GiftEventReason
from giving.contracts.scheduler import ADVISORY_TRY_LOCK, LockName, lock_text
from giving.core.clock import local_date
from giving.core.errors import GivingError, InvalidInput, SwitchedOff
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
    cancel_gift,
    charge_request,
    check_wanted,
    email,
    mark_unknown,
    present,
    record_answer,
)

if TYPE_CHECKING:
    from giving.contracts.ledger import AttemptRecord, GiftRecord
    from giving.contracts.provider import BoundProvider
    from giving.contracts.tenancy import TenantSettings
    from giving.core.ids import GiftId, ScheduleId, SchedulerRunId, TenantId
    from giving.db.pool import Conn

MAX_DAYS_LATE: Final = 3
"""A due date is charged on its day, or at most this many days late when no run happened
on the day (the server was down). Older dates are skipped, never caught up."""

STALE_RUN_AFTER: Final = timedelta(hours=1)
"""A ``running`` row older than this, found while holding the lock, belongs to a run that
died; it is closed as ``failed`` (``abandoned``). A younger one means another runner may be
alive: stop quietly."""

ADVISORY_UNLOCK: Final = "select pg_advisory_unlock(hashtextextended(%s, 0))"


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

    # --- the frame ----------------------------------------------------------------------

    def go(self) -> RunReport:
        if not self._open():
            return RunReport(Outcome.BUSY)
        try:
            outcome, error = self._work()
        except Exception as exc:  # recorded on the run row, then re-raised
            self._close(Outcome.FAILED, f"error.{type(exc).__name__.lower()}")
            raise
        self._close(outcome, error)
        return RunReport(outcome, self.run_id, error)

    def _open(self) -> bool:
        now = self.deps.clock.now()
        try:
            with tenant_tx(self.deps.pool, self.tenant_id) as conn:
                self.zone = self.deps.tenancy.get_settings(conn).time_zone
                if self.run_date > local_date(now, self.zone):
                    raise InvalidInput("a day is run on or after the day, never before")
                running = repo.running_run(conn)
                if running is not None:
                    if now - running.started_at < STALE_RUN_AFTER:
                        return False
                    repo.finish_run(
                        conn, running.id, "failed", at=now, error_code=repo.STALE_RUN_ERROR
                    )
                self.run_id = repo.start_run(conn, self.tenant_id, self.run_date, at=now)
        except pg_errors.UniqueViolation:
            # scheduler_runs_one_running: another runner wrote its row first.
            return False
        return True

    def _close(self, outcome: Outcome, error: str | None) -> None:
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

    # --- the work -----------------------------------------------------------------------

    def _work(self) -> tuple[Outcome, str | None]:
        self._recover_orphans()
        try:
            with tenant_tx(self.deps.pool, self.tenant_id) as conn:
                self.deps.tenancy.require_giving_enabled(conn, recurring=True)
                self.provider = self.deps.providers.provider_for(self.tenant_id, conn)
                waiting = repo.waiting_gifts(conn)
                retries = repo.retries_due(conn, self.run_date)
                due = repo.due_schedules(conn, self.run_date)
        except SwitchedOff:
            self._skip_switched_off()
            return Outcome.STOPPED_SWITCH, None
        stop: _Stop | None = None
        for gift_id in waiting:
            stop = stop or self._item(partial(self._existing, gift_id, waiting=True))
        for gift_id in retries:
            stop = stop or self._item(partial(self._existing, gift_id, waiting=False))
        for schedule_id in due:
            if stop in {None, _Stop.CEILING}:
                result = self._item(partial(self._due, schedule_id, over_ceiling=stop))
                stop = stop or result
        if stop is _Stop.SWITCH:
            self._skip_switched_off()
            return Outcome.STOPPED_SWITCH, None
        if stop is _Stop.CEILING:
            return Outcome.STOPPED_CEILING, None
        if stop is _Stop.UNAVAILABLE:
            return Outcome.FAILED, ERROR_PROVIDER_UNAVAILABLE
        if self.item_errors:
            return Outcome.FAILED, ERROR_ITEM_FAILED
        return Outcome.COMPLETED, None

    def _item(self, work: Callable[[], _Stop | None]) -> _Stop | None:
        """One gift or schedule. An error of ours (``Conflict`` after a change that raced
        the run, for example) is counted and the run goes on with the next one; its
        transaction rolled back, or its attempt is left for the next run to resolve."""
        try:
            return work()
        except SwitchedOff:
            return _Stop.SWITCH
        except GivingError:
            self.item_errors += 1
            return None

    def _recover_orphans(self) -> None:
        with tenant_tx(self.deps.pool, self.tenant_id) as conn:
            place = self._place()
            for attempt_id, gift_id in repo.orphaned_attempts(conn):
                mark_unknown(self.deps, conn, gift_id, attempt_id, place)

    def _skip_switched_off(self) -> None:
        """Every due date up to today is skipped while giving or recurring runs are off."""
        with tenant_tx(self.deps.pool, self.tenant_id) as conn:
            now = self.deps.clock.now()
            for schedule_id in repo.due_schedules(conn, self.run_date):
                self._advance(conn, repo.lock_schedule(conn, schedule_id), at=now)

    def _advance(
        self, conn: Conn, s: repo.ScheduleRow, *, at: datetime
    ) -> ChargeContext | NotWanted:
        """Move a due schedule's next date past the run date, after the M9 re-check. A
        schedule whose method or authorization can no longer be used is blocked first (the
        database would refuse to touch it while it claims to be active)."""
        context = check_wanted(self.deps, conn, s, None)
        if context in {NotWanted.METHOD_NOT_USABLE, NotWanted.AUTHORIZATION_REVOKED}:
            repo.set_status(conn, s.id, ScheduleStatus.BLOCKED, at=at)
        repo.set_next_due(conn, s.id, self._after_today(s), at=at)
        return context

    def _after_today(self, s: repo.ScheduleRow) -> date:
        return next_due_date(
            s.cadence,
            start_date=s.start_date,
            anchor_weekday=s.anchor_weekday,
            anchor_day_1=s.anchor_day_1,
            anchor_day_2=s.anchor_day_2,
            after=self.run_date,
        )

    def _latest_due(self, s: repo.ScheduleRow) -> date:
        """The latest due date on or before the run date, from the schedule's next one."""
        next_due = present(s.next_due_date)
        dates = list(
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
        return dates[-1]

    def _over_ceiling(self, conn: Conn, settings: TenantSettings, total: int) -> bool:
        ceiling = settings.limits.daily_run_ceiling_cents
        return repo.day_total(conn, self.run_date) + total > ceiling

    def _alert_ceiling(self, conn: Conn) -> None:
        if self.alerted:
            return
        self.alerted = True
        email(
            self.deps, conn, TemplateKind.OFFICER_ALERT, Recipient(kind=RecipientKind.OFFICERS),
            {"alert": "daily_ceiling_reached", "subject_id": str(self.tenant_id),
             "day": self.run_date.isoformat()},
            at=self.deps.clock.now(),
        )  # fmt: skip

    def _count(self, conn: Conn, *, due: int = 0, charged: int = 0, cents: int = 0) -> None:
        repo.count_into_run(conn, present(self.run_id), due=due, charged=charged, cents=cents)

    # --- a schedule that is due ------------------------------------------------------------

    def _due(self, schedule_id: ScheduleId, *, over_ceiling: _Stop | None) -> _Stop | None:
        deps = self.deps
        with tenant_tx(deps.pool, self.tenant_id) as conn:
            settings = deps.tenancy.require_giving_enabled(conn, recurring=True)
            s = repo.lock_schedule(conn, schedule_id)
            if (
                s.status is not ScheduleStatus.ACTIVE
                or s.next_due_date is None
                or s.next_due_date > self.run_date
            ):
                return None  # changed since the run listed it
            place = self._place()
            self._count(conn, due=1)
            due = self._latest_due(s)
            context = self._advance(conn, s, at=place.at)
            if (
                isinstance(context, NotWanted)
                or (self.run_date - due).days > MAX_DAYS_LATE
                or repo.gift_for_date(conn, schedule_id, due)
            ):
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
                self._alert_ceiling(conn)
                return _Stop.CEILING
            charge = self._start(conn, gift, context, retry=False)
        return self._send(charge)

    # --- a gift that already exists: a retry, or one waiting after "never sent" -----------

    def _existing(self, gift_id: GiftId, *, waiting: bool) -> _Stop | None:
        deps = self.deps
        with tenant_tx(deps.pool, self.tenant_id) as conn:
            settings = deps.tenancy.require_giving_enabled(conn, recurring=True)
            listed = deps.ledger.get_gift(conn, gift_id)
            s = repo.lock_schedule(conn, present(listed.schedule_id))
            gift = deps.ledger.get_gift(conn, gift_id)
            place = self._place()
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
            if (
                isinstance(context, NotWanted)
                or gift.provider_account_id != present(self.provider).account_id
                or (waiting and (self.run_date - due).days > MAX_DAYS_LATE)
                or repo.count_attempts(conn, gift_id, ("not_sent",)) > MAX_NOT_SENT_RETRIES
            ):
                cancel_gift(
                    deps, conn, gift_id, GiftEventReason.NOT_WANTED_AT_CHARGE_TIME,
                    zone=self.zone, at=place.at,
                )  # fmt: skip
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
        deps, gift, attempt = self.deps, charge.gift, charge.attempt
        request = charge_request(gift, attempt, charge.context)
        try:
            result = present(self.provider).provider.charge_saved(
                request, idempotency_key=attempt.idempotency_key
            )
        except OutcomeUnknown:
            with tenant_tx(deps.pool, self.tenant_id) as conn:
                mark_unknown(deps, conn, gift.id, attempt.id, self._place())
            return None
        except ProviderError as exc:
            # Certainly not received: the attempt is never sent; the gift waits.
            with tenant_tx(deps.pool, self.tenant_id) as conn:
                place = self._place()
                deps.ledger.finish_attempt(
                    conn, attempt.id, AttemptOutcome(AttemptStatus.NOT_SENT), at=place.at
                )
                if charge.retry:
                    deps.ledger.set_next_attempt(
                        conn, gift.id, place.today + timedelta(days=1), at=place.at
                    )
            return _Stop.UNAVAILABLE if isinstance(exc, ProviderUnavailable) else None
        with tenant_tx(deps.pool, self.tenant_id) as conn:
            record_answer(
                deps, conn, self._place(), gift, attempt.id, charge.context.method,
                Answer(result), by_resolver=False,
            )  # fmt: skip
        return None
