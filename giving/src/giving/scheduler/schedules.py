# SPDX-License-Identifier: AGPL-3.0-or-later
"""A schedule's life: set up, activate, pause, resume, change, block, cancel (PLAN 4.2;
decision D28).

Each function runs in the caller's ``tenant_tx``, locks the schedule row first (so it and the
daily run take their turns), and lets the database's own checks have the last word: a
schedule is ``active`` only with its own unrevoked authorization for an active method.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING

from giving.contracts.email import TemplateKind
from giving.contracts.ledger import NO_CENTS, Cadence, ScheduleStatus
from giving.contracts.reasons import GiftEventReason, RevocationReason
from giving.core.clock import local_date
from giving.core.errors import Conflict, InvalidInput
from giving.scheduler import repository as repo
from giving.scheduler.calendar import check_anchors, next_due_date
from giving.scheduler.charging import (
    SchedulerDeps,
    block_schedules,
    cancel_waiting,
    email,
    giver,
    revoke,
)

if TYPE_CHECKING:
    from giving.contracts.provider import MethodKind
    from giving.contracts.scheduler import NewSchedule
    from giving.contracts.settings import FeeRate
    from giving.core.ids import AuthorizationId, PaymentMethodId, ScheduleId
    from giving.core.money import Cents
    from giving.db.pool import Conn

_S = ScheduleStatus


def _check_money(
    amount: Cents, fee_cover: Cents, fee_rate: FeeRate | None, method_kind: MethodKind | None
) -> None:
    if amount <= 0 or not 0 <= fee_cover <= amount:
        raise InvalidInput("a schedule's gift is above zero and its covered fee at most the gift")
    if fee_cover and (fee_rate is None or method_kind is None):
        raise InvalidInput("a covered fee needs the rate and the one method it was for")


def _today(deps: SchedulerDeps, conn: Conn) -> date:
    return local_date(deps.clock.now(), deps.tenancy.get_settings(conn).time_zone)


def _next_from(
    conn: Conn,
    schedule_id: ScheduleId,
    today: date,
    *,
    cadence: Cadence,
    start_date: date,
    anchor_weekday: int | None,
    anchor_day_1: int | None,
    anchor_day_2: int | None,
) -> date:
    """The first due date on or after ``today`` that is later than every gift the schedule
    already has: dates that passed while it was paused or blocked are skipped, never
    caught up (``CATCH_UP_MISSED_GIFTS``), and no date is charged twice."""
    after = today - timedelta(days=1)
    last = repo.last_gift_date(conn, schedule_id)
    if last is not None and last > after:
        after = last
    return next_due_date(
        cadence,
        start_date=start_date,
        anchor_weekday=anchor_weekday,
        anchor_day_1=anchor_day_1,
        anchor_day_2=anchor_day_2,
        after=after,
    )


def create_pending_schedule(
    deps: SchedulerDeps, conn: Conn, new: NewSchedule, *, at: datetime
) -> ScheduleId:
    _check_money(new.amount_cents, new.fee_cover_cents, new.fee_rate, new.method_kind)
    check_anchors(
        new.cadence,
        start_date=new.start_date,
        anchor_weekday=new.anchor_weekday,
        anchor_day_1=new.anchor_day_1,
        anchor_day_2=new.anchor_day_2,
    )
    if new.start_date < _today(deps, conn):
        raise InvalidInput("a schedule cannot start in the past")
    tenant_id = deps.tenancy.get_tenant(conn).id
    return repo.insert_schedule(conn, tenant_id, new, at=at)


def activate_schedule(
    deps: SchedulerDeps,
    conn: Conn,
    schedule_id: ScheduleId,
    *,
    payment_method_id: PaymentMethodId,
    authorization_id: AuthorizationId,
    first_gift_taken: bool,
    at: datetime,
) -> None:
    """``pending_setup`` to ``active``. Doing it again with the same method and
    authorization changes nothing (checkout completes on return or on webhook)."""
    s = repo.lock_schedule(conn, schedule_id)
    if s.status is not _S.PENDING_SETUP:
        if (
            s.status is _S.ACTIVE
            and s.payment_method_id == payment_method_id
            and s.authorization_id == authorization_id
        ):
            return
        raise Conflict("only a schedule being set up can be activated")
    first = s.start_date
    if first_gift_taken:
        first = next_due_date(
            s.cadence,
            start_date=s.start_date,
            anchor_weekday=s.anchor_weekday,
            anchor_day_1=s.anchor_day_1,
            anchor_day_2=s.anchor_day_2,
            after=s.start_date,
        )
    repo.activate(
        conn,
        schedule_id,
        payment_method_id=payment_method_id,
        authorization_id=authorization_id,
        next_due_date=first,
        at=at,
    )
    email(
        deps, conn, TemplateKind.SCHEDULE_CONFIRMATION, giver(s.giver_id),
        {"schedule_id": str(schedule_id), "authorization_id": str(authorization_id)}, at=at,
    )  # fmt: skip


def pause_schedule(
    deps: SchedulerDeps, conn: Conn, schedule_id: ScheduleId, *, at: datetime
) -> None:
    """``active`` to ``paused``; pausing a paused schedule changes nothing. A retry still
    waiting is not charged while paused (the M9 re-check cancels it at charge time)."""
    s = repo.lock_schedule(conn, schedule_id)
    if s.status is _S.PAUSED:
        return
    if s.status is not _S.ACTIVE:
        raise Conflict("only an active schedule can be paused")
    repo.set_status(conn, schedule_id, _S.PAUSED, at=at)


def resume_schedule(
    deps: SchedulerDeps, conn: Conn, schedule_id: ScheduleId, *, at: datetime
) -> None:
    """``paused`` to ``active``; the next due date is the first one from today on. Due
    dates that passed while paused are skipped."""
    s = repo.lock_schedule(conn, schedule_id)
    if s.status is _S.ACTIVE:
        return
    if s.status is not _S.PAUSED:
        raise Conflict("only a paused schedule can be resumed")
    upcoming = _next_from(
        conn,
        schedule_id,
        _today(deps, conn),
        cadence=s.cadence,
        start_date=s.start_date,
        anchor_weekday=s.anchor_weekday,
        anchor_day_1=s.anchor_day_1,
        anchor_day_2=s.anchor_day_2,
    )
    repo.set_status(conn, schedule_id, _S.ACTIVE, at=at)
    repo.set_next_due(conn, schedule_id, upcoming, at=at)


def cancel_schedule(
    deps: SchedulerDeps, conn: Conn, schedule_id: ScheduleId, *, at: datetime
) -> None:
    """Final. Revokes the authorization, cancels the gifts still waiting to be charged and
    tells the giver (if the schedule was ever set up). A charge already in flight (a bank
    debit on its way, an unknown answer) is left to finish: the processor has it. Cancelling
    a cancelled schedule changes nothing."""
    s = repo.lock_schedule(conn, schedule_id)
    if s.status is _S.CANCELLED:
        return
    repo.set_status(conn, schedule_id, _S.CANCELLED, at=at)
    revoke(deps, conn, s, RevocationReason.SCHEDULE_CANCELLED, at=at)
    zone = deps.tenancy.get_settings(conn).time_zone
    cancel_waiting(deps, conn, schedule_id, GiftEventReason.SCHEDULE_CANCELLED, zone=zone, at=at)
    if s.authorization_id is not None:
        email(
            deps, conn, TemplateKind.SCHEDULE_CANCELLED, giver(s.giver_id),
            {"schedule_id": str(schedule_id)}, at=at,
        )  # fmt: skip


def block_schedules_using(
    deps: SchedulerDeps, conn: Conn, payment_method_id: PaymentMethodId, *, at: datetime
) -> list[ScheduleId]:
    """Block every active or paused schedule charging this method (it can no longer be
    used). The caller marks the method ``blocked`` (``GiversApi``) and emails the giver
    with the failure that caused it."""
    return block_schedules(deps, conn, payment_method_id, at=at)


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


def change_schedule(
    deps: SchedulerDeps,
    conn: Conn,
    schedule_id: ScheduleId,
    change: ScheduleChange,
    *,
    at: datetime,
) -> None:
    """Apply a giver's change. A blocked schedule given a new method becomes active again;
    a paused one stays paused. Gifts still waiting to be charged under the old terms are
    cancelled; a charge in flight finishes under the terms it was made with."""
    s = repo.lock_schedule(conn, schedule_id)
    if s.status not in {_S.ACTIVE, _S.PAUSED, _S.BLOCKED}:
        raise Conflict("only a set-up, uncancelled schedule can be changed")
    if change.authorization_id == s.authorization_id:
        raise Conflict("a change needs the giver's new authorization")
    _check_money(change.amount_cents, change.fee_cover_cents, change.fee_rate, change.method_kind)
    method = deps.givers.get_payment_method(conn, change.payment_method_id)
    if change.fee_cover_cents and change.method_kind is not method.kind:
        raise InvalidInput("the covered fee was worked out for another kind of method")
    if not repo.authorization_fits(
        conn, change.authorization_id, schedule_id, change.payment_method_id
    ):
        raise Conflict("the authorization is not this schedule's for this method")
    today = _today(deps, conn)
    if change.cadence is None:
        cadence, start = s.cadence, s.start_date
        anchors = (s.anchor_weekday, s.anchor_day_1, s.anchor_day_2)
    else:
        if change.start_date is None or change.start_date < today:
            raise InvalidInput("new dates need a start date from today on")
        cadence, start = change.cadence, change.start_date
        anchors = (change.anchor_weekday, change.anchor_day_1, change.anchor_day_2)
        check_anchors(
            cadence,
            start_date=start,
            anchor_weekday=anchors[0],
            anchor_day_1=anchors[1],
            anchor_day_2=anchors[2],
        )
    upcoming = _next_from(
        conn,
        schedule_id,
        today,
        cadence=cadence,
        start_date=start,
        anchor_weekday=anchors[0],
        anchor_day_1=anchors[1],
        anchor_day_2=anchors[2],
    )
    repo.write_terms(
        conn,
        schedule_id,
        repo.ScheduleTerms(
            payment_method_id=change.payment_method_id,
            authorization_id=change.authorization_id,
            amount_cents=change.amount_cents,
            fee_cover_cents=change.fee_cover_cents,
            fee_rate=change.fee_rate,
            method_kind=change.method_kind,
            cadence=cadence,
            anchor_weekday=anchors[0],
            anchor_day_1=anchors[1],
            anchor_day_2=anchors[2],
            start_date=start,
            next_due_date=upcoming,
            status=_S.PAUSED if s.status is _S.PAUSED else _S.ACTIVE,
        ),
        at=at,
    )
    only_method = (
        change.cadence is None
        and change.amount_cents == s.amount_cents
        and change.fee_cover_cents == s.fee_cover_cents
    )
    revoke(
        deps,
        conn,
        s,
        RevocationReason.GIVER_CHANGED_METHOD
        if only_method
        else RevocationReason.GIVER_CHANGED_GIFT,
        at=at,
    )
    zone = deps.tenancy.get_settings(conn).time_zone
    cancel_waiting(deps, conn, schedule_id, GiftEventReason.GIVER_CANCELLED, zone=zone, at=at)
    email(
        deps, conn, TemplateKind.SCHEDULE_CHANGED, giver(s.giver_id),
        {"schedule_id": str(schedule_id), "authorization_id": str(change.authorization_id)},
        at=at,
    )  # fmt: skip
