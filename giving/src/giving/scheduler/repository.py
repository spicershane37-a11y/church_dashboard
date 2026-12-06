# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every SQL statement of the scheduler (decision D4: one repository module per package).

The scheduler is the only writer of ``schedules`` and ``scheduler_runs``. It **reads**
``gifts``, ``gift_attempts`` and ``authorizations`` (the ledger's tables) to find work and to
make the M9 re-check, and changes them only through ``LedgerApi``. Every function takes the
caller's ``tenant_tx`` connection: row-level security limits it to that church. No query reads
the database clock; every time is passed in from the ``Clock``.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from typing import TYPE_CHECKING, Any, Final

from psycopg import errors as pg_errors

from giving.contracts.ledger import Cadence, ScheduleStatus
from giving.contracts.provider import MethodKind
from giving.contracts.settings import FeeRate
from giving.core.errors import Conflict, NotFound
from giving.core.ids import (
    AttemptId,
    AuthorizationId,
    FundId,
    GiftId,
    GiverId,
    PaymentMethodId,
    ScheduleId,
    SchedulerRunId,
    TenantId,
)
from giving.core.money import Cents

if TYPE_CHECKING:
    from psycopg import Cursor

    from giving.contracts.scheduler import NewSchedule
    from giving.db.pool import Conn

STALE_RUN_ERROR: Final = "abandoned"


@dataclass(frozen=True, slots=True)
class ScheduleRow:
    """One ``schedules`` row."""

    id: ScheduleId
    giver_id: GiverId
    fund_id: FundId
    payment_method_id: PaymentMethodId | None
    authorization_id: AuthorizationId | None
    amount_cents: Cents
    fee_cover_cents: Cents
    fee_rate: FeeRate | None
    method_kind: MethodKind | None
    cadence: Cadence
    anchor_weekday: int | None
    anchor_day_1: int | None
    anchor_day_2: int | None
    start_date: date
    next_due_date: date | None
    status: ScheduleStatus


def _schedule(row: tuple[Any, ...]) -> ScheduleRow:
    (sid, giver, fund, method, auth, amount, fee, pct, fixed, cap, kind, cadence, weekday,
     day_1, day_2, start, next_due, status) = row  # fmt: skip
    return ScheduleRow(
        id=sid,
        giver_id=giver,
        fund_id=fund,
        payment_method_id=method,
        authorization_id=auth,
        amount_cents=amount,
        fee_cover_cents=fee,
        fee_rate=None if pct is None else FeeRate(pct=pct, fixed=fixed, cap=cap),
        method_kind=None if kind is None else MethodKind(kind),
        cadence=Cadence(cadence),
        anchor_weekday=weekday,
        anchor_day_1=day_1,
        anchor_day_2=day_2,
        start_date=start,
        next_due_date=next_due,
        status=ScheduleStatus(status),
    )


def _only_row(cursor: Cursor[tuple[Any, ...]]) -> tuple[Any, ...]:
    """The one row a statement always returns (an aggregate, or ``returning``)."""
    (row,) = cursor.fetchall()
    return row


def _rate(rate: FeeRate | None) -> tuple[int | None, int | None, int | None]:
    return (None, None, None) if rate is None else (rate.pct, rate.fixed, rate.cap)


# --- schedules -----------------------------------------------------------------------------


ARCHIVED_FUND_REFUSAL: Final = "a repeating gift cannot be live on an archived fund"
"""The words of migration 0006's ``schedules_fund_guard``."""


@contextmanager
def fund_still_open(conn: Conn) -> Iterator[None]:
    """A write that may make a schedule live, in its own savepoint: if the database refuses
    it because its fund was archived meanwhile (the losing side of the race, migration
    0006), the caller gets ``Conflict`` with plain words, never the database's error
    (fix-round-2 C7; follow-ups item 5)."""
    try:
        with conn.transaction():
            yield
    except pg_errors.RaiseException as exc:
        if ARCHIVED_FUND_REFUSAL not in (exc.diag.message_primary or ""):
            raise
        raise Conflict("that fund was closed, so it takes no repeating gift") from None


def insert_schedule(
    conn: Conn, tenant_id: TenantId, new: NewSchedule, *, at: datetime
) -> ScheduleId:
    with fund_still_open(conn):
        cursor = conn.execute(
            "insert into schedules (tenant_id, giver_id, fund_id, amount_cents, cover_fee,"
            " fee_cover_cents, fee_rate_pct_bp, fee_rate_fixed_cents, fee_rate_cap_cents,"
            " method_kind, cadence, anchor_weekday, anchor_day_1, anchor_day_2, start_date,"
            " status, created_at, updated_at)"
            " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
            " 'pending_setup', %s, %s) returning id",
            (
                tenant_id,
                new.giver_id,
                new.fund_id,
                new.amount_cents,
                new.fee_cover_cents > 0,
                new.fee_cover_cents,
                *_rate(new.fee_rate),
                None if new.method_kind is None else new.method_kind.value,
                new.cadence.value,
                new.anchor_weekday,
                new.anchor_day_1,
                new.anchor_day_2,
                new.start_date,
                at,
                at,
            ),
        )
        row = _only_row(cursor)
    return ScheduleId(row[0])


def lock_schedule(conn: Conn, schedule_id: ScheduleId) -> ScheduleRow:
    """Read a schedule and lock its row until the transaction ends. ``NotFound`` if this
    church has no such schedule (another church's id looks the same as a missing one)."""
    row = conn.execute(
        "select id, giver_id, fund_id, payment_method_id, authorization_id, amount_cents,"
        " fee_cover_cents, fee_rate_pct_bp, fee_rate_fixed_cents, fee_rate_cap_cents,"
        " method_kind, cadence, anchor_weekday, anchor_day_1, anchor_day_2, start_date,"
        " next_due_date, status from schedules where id = %s for update",
        (schedule_id,),
    ).fetchone()
    if row is None:
        raise NotFound("no such schedule")
    return _schedule(row)


def set_status(
    conn: Conn, schedule_id: ScheduleId, status: ScheduleStatus, *, at: datetime
) -> None:
    """Move a schedule's status (the database checks ``SCHEDULE_TRANSITIONS``)."""
    with fund_still_open(conn):
        conn.execute(
            "update schedules set status = %s, updated_at = %s,"
            " cancelled_at = case when %s then %s::timestamptz else cancelled_at end"
            " where id = %s",
            (status.value, at, status is ScheduleStatus.CANCELLED, at, schedule_id),
        )


def activate(
    conn: Conn,
    schedule_id: ScheduleId,
    *,
    payment_method_id: PaymentMethodId,
    authorization_id: AuthorizationId,
    next_due_date: date,
    at: datetime,
) -> None:
    with fund_still_open(conn):
        conn.execute(
            "update schedules set status = 'active', payment_method_id = %s,"
            " authorization_id = %s, next_due_date = %s, updated_at = %s where id = %s",
            (payment_method_id, authorization_id, next_due_date, at, schedule_id),
        )


def set_next_due(conn: Conn, schedule_id: ScheduleId, next_due: date, *, at: datetime) -> None:
    conn.execute(
        "update schedules set next_due_date = %s, updated_at = %s where id = %s",
        (next_due, at, schedule_id),
    )


@dataclass(frozen=True, slots=True)
class ScheduleTerms:
    """Everything a change of a schedule writes, at once, so nothing is half changed."""

    payment_method_id: PaymentMethodId
    authorization_id: AuthorizationId
    amount_cents: Cents
    fee_cover_cents: Cents
    fee_rate: FeeRate | None
    method_kind: MethodKind | None
    cadence: Cadence
    anchor_weekday: int | None
    anchor_day_1: int | None
    anchor_day_2: int | None
    start_date: date
    next_due_date: date
    status: ScheduleStatus


def write_terms(conn: Conn, schedule_id: ScheduleId, terms: ScheduleTerms, *, at: datetime) -> None:
    with fund_still_open(conn):
        conn.execute(
            "update schedules set payment_method_id = %s, authorization_id = %s,"
            " amount_cents = %s, cover_fee = %s, fee_cover_cents = %s, fee_rate_pct_bp = %s,"
            " fee_rate_fixed_cents = %s, fee_rate_cap_cents = %s, method_kind = %s, cadence = %s,"
            " anchor_weekday = %s,"
            " anchor_day_1 = %s, anchor_day_2 = %s, start_date = %s, next_due_date = %s,"
            " status = %s, updated_at = %s where id = %s",
            (
                terms.payment_method_id,
                terms.authorization_id,
                terms.amount_cents,
                terms.fee_cover_cents > 0,
                terms.fee_cover_cents,
                *_rate(terms.fee_rate),
                None if terms.method_kind is None else terms.method_kind.value,
                terms.cadence.value,
                terms.anchor_weekday,
                terms.anchor_day_1,
                terms.anchor_day_2,
                terms.start_date,
                terms.next_due_date,
                terms.status.value,
                at,
                schedule_id,
            ),
        )


def due_schedules(conn: Conn, run_date: date) -> list[ScheduleId]:
    rows = conn.execute(
        "select id from schedules where status = 'active' and next_due_date <= %s"
        " order by next_due_date, id",
        (run_date,),
    ).fetchall()
    return [r[0] for r in rows]


def schedules_using_method(conn: Conn, payment_method_id: PaymentMethodId) -> list[ScheduleId]:
    """Active and paused schedules charging this method, locked, in a fixed order."""
    rows = conn.execute(
        "select id from schedules where payment_method_id = %s"
        " and status in ('active', 'paused') order by id for update",
        (payment_method_id,),
    ).fetchall()
    return [r[0] for r in rows]


# --- the ledger's rows, read only -------------------------------------------------------------


def authorization_revoked(conn: Conn, authorization_id: AuthorizationId) -> bool:
    row = _only_row(
        conn.execute(
            "select revoked_at is not null from authorizations where id = %s",
            (authorization_id,),
        )
    )
    return bool(row[0])


def gift_for_date(conn: Conn, schedule_id: ScheduleId, due: date) -> GiftId | None:
    row = conn.execute(
        "select id from gifts where schedule_id = %s and due_date = %s", (schedule_id, due)
    ).fetchone()
    return None if row is None else row[0]


def last_gift_date(conn: Conn, schedule_id: ScheduleId) -> date | None:
    row = _only_row(
        conn.execute("select max(due_date) from gifts where schedule_id = %s", (schedule_id,))
    )
    found: date | None = row[0]
    return found


def last_charged_date(conn: Conn, schedule_id: ScheduleId) -> date | None:
    """The latest due date of this schedule's gifts that took, may take or may have taken
    money: succeeded, processing, waiting on the processor (pending) or unknown, any gift with
    an attempt still open or held (``requires_action``) or that succeeded, and any gift money
    arrived for as an unmatched payment (fix-round-3 items 1 and 2). A gift that failed or was
    cancelled with nothing in flight is not a charge."""
    row = _only_row(
        conn.execute(
            "select max(g.due_date) from gifts g where g.schedule_id = %s"
            " and (g.status in ('succeeded', 'processing', 'pending', 'unknown')"
            "      or exists (select 1 from gift_attempts a where a.gift_id = g.id"
            "                 and a.status in ('started', 'unknown', 'processing',"
            "                                  'requires_action', 'succeeded'))"
            "      or exists (select 1 from unmatched_payments u"
            "                 where u.claimed_gift_id = g.id))",
            (schedule_id,),
        )
    )
    found: date | None = row[0]
    return found


def retries_due(conn: Conn, run_date: date) -> list[GiftId]:
    """Scheduled gifts that failed and are due to be tried again."""
    rows = conn.execute(
        "select id from gifts where schedule_id is not null and status = 'failed'"
        " and next_attempt_on <= %s order by next_attempt_on, id",
        (run_date,),
    ).fetchall()
    return [r[0] for r in rows]


def waiting_gifts(conn: Conn) -> list[GiftId]:
    """Scheduled gifts still ``created`` whose saved charge was proved never sent (the
    processor could not be reached): they wait for the next run. A first gift being set up
    by checkout has no saved-charge attempt, so it is never picked up here."""
    rows = conn.execute(
        "select g.id from gifts g where g.schedule_id is not null and g.status = 'created'"
        " and exists (select 1 from gift_attempts a where a.gift_id = g.id"
        "             and a.kind = 'saved_charge')"
        " and not exists (select 1 from gift_attempts a where a.gift_id = g.id"
        "                 and a.status in ('started', 'unknown', 'processing'))"
        " order by g.due_date, g.id"
    ).fetchall()
    return [r[0] for r in rows]


def gifts_waiting_on_schedule(conn: Conn, schedule_id: ScheduleId) -> list[GiftId]:
    """This schedule's gifts with nothing in flight that would still be charged: failed with
    a retry date, or created after a saved charge that was never sent. Locked."""
    rows = conn.execute(
        "select g.id from gifts g where g.schedule_id = %s"
        " and ((g.status = 'failed' and g.next_attempt_on is not null)"
        "      or (g.status = 'created' and exists (select 1 from gift_attempts a"
        "          where a.gift_id = g.id and a.kind = 'saved_charge')))"
        " and not exists (select 1 from gift_attempts a where a.gift_id = g.id"
        "                 and a.status in ('started', 'unknown', 'processing'))"
        " order by g.id for update of g",
        (schedule_id,),
    ).fetchall()
    return [r[0] for r in rows]


def orphaned_attempts(
    conn: Conn, *, started_before: datetime | None = None
) -> list[tuple[AttemptId, GiftId]]:
    """Saved-charge attempts still ``started`` (and started before ``started_before``, when
    given). Only the scheduler makes them and only while it holds the church's scheduler
    lock, so when a new run holds the lock, each of these belongs to a run that stopped
    between writing it and recording the answer. Never a checkout's attempt: checkout and
    webhooks settle those (contract-gaps 31)."""
    rows = conn.execute(
        "select id, gift_id from gift_attempts where kind = 'saved_charge'"
        " and status = 'started' and (%s::timestamptz is null or started_at < %s)"
        " order by started_at, id",
        (started_before, started_before),
    ).fetchall()
    return [(r[0], r[1]) for r in rows]


def expired_retries(conn: Conn, due_before: date) -> list[GiftId]:
    """Scheduled gifts still waiting for a retry whose due date is before the given day
    (``RETRY_EXPIRES_AFTER`` before today, the last day a retry may be made): they expire
    (decision 4)."""
    rows = conn.execute(
        "select id from gifts where schedule_id is not null and status = 'failed'"
        " and next_attempt_on is not null and due_date < %s order by due_date, id",
        (due_before,),
    ).fetchall()
    return [r[0] for r in rows]


def stranded_unknown_gifts(conn: Conn) -> list[GiftId]:
    """Scheduled gifts ``unknown`` with no attempt still open: nothing will ever look at them
    again unless a person does (review M2)."""
    rows = conn.execute(
        "select g.id from gifts g where g.schedule_id is not null and g.status = 'unknown'"
        " and not exists (select 1 from gift_attempts a where a.gift_id = g.id"
        "                 and a.status in ('started', 'unknown', 'processing'))"
        " order by g.id"
    ).fetchall()
    return [r[0] for r in rows]


def count_attempts(conn: Conn, gift_id: GiftId, statuses: tuple[str, ...]) -> int:
    row = _only_row(
        conn.execute(
            "select count(*) from gift_attempts where gift_id = %s and status = any(%s)",
            (gift_id, list(statuses)),
        )
    )
    return int(row[0])


# --- scheduler_runs ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RunningRow:
    id: SchedulerRunId
    started_at: datetime


def running_run(conn: Conn) -> RunningRow | None:
    row = conn.execute(
        "select id, started_at from scheduler_runs where outcome = 'running' for update"
    ).fetchone()
    return None if row is None else RunningRow(row[0], row[1])


def finish_run(
    conn: Conn, run_id: SchedulerRunId, outcome: str, *, at: datetime, error_code: str | None
) -> bool:
    """Close a run that is still ``running``; ``False`` (and nothing written) if it was
    closed already, for example as abandoned by a later run (review M2)."""
    done = conn.execute(
        "update scheduler_runs set outcome = %s, finished_at = greatest(%s, started_at),"
        " error_code = %s where id = %s and outcome = 'running'",
        (outcome, at, error_code, run_id),
    )
    return done.rowcount == 1


def start_run(conn: Conn, tenant_id: TenantId, run_date: date, *, at: datetime) -> SchedulerRunId:
    row = _only_row(
        conn.execute(
            "insert into scheduler_runs (tenant_id, run_date, started_at) values (%s, %s, %s)"
            " returning id",
            (tenant_id, run_date, at),
        )
    )
    return SchedulerRunId(row[0])


def count_into_run(
    conn: Conn, run_id: SchedulerRunId, *, due: int, charged: int, cents: int
) -> None:
    conn.execute(
        "update scheduler_runs set gifts_due = gifts_due + %s,"
        " gifts_charged = gifts_charged + %s, total_cents = total_cents + %s where id = %s",
        (due, charged, cents, run_id),
    )


def lock_run_if_running(conn: Conn, run_id: SchedulerRunId) -> bool:
    """Lock the run's row until the transaction ends, if it is still ``running``. A later
    run closing it as abandoned waits for this transaction (``running_run`` locks it too),
    so an item either finishes under a live run or does not start (review M2)."""
    row = conn.execute(
        "select 1 from scheduler_runs where id = %s and outcome = 'running' for update",
        (run_id,),
    ).fetchone()
    return row is not None


def day_total(conn: Conn, run_date: date) -> Cents:
    """What every run of this day has already asked the processor for."""
    row = _only_row(
        conn.execute(
            "select coalesce(sum(total_cents), 0) from scheduler_runs where run_date = %s",
            (run_date,),
        )
    )
    return Cents(int(row[0]))


def authorization_fits(
    conn: Conn,
    authorization_id: AuthorizationId,
    schedule_id: ScheduleId,
    payment_method_id: PaymentMethodId,
) -> bool:
    """The authorization is this schedule's, for this method, recurring, and not revoked."""
    row = conn.execute(
        "select 1 from authorizations where id = %s and schedule_id = %s"
        " and payment_method_id = %s and revoked_at is null"
        " and kind in ('recurring_card', 'recurring_bank')",
        (authorization_id, schedule_id, payment_method_id),
    ).fetchone()
    return row is not None
