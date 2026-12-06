# SPDX-License-Identifier: AGPL-3.0-or-later
"""A schedule's life: set up, activate, pause, resume, change, block, cancel (PLAN 4.2;
decision D28).

Each function runs in the caller's ``tenant_tx``, locks the schedule row first (so it and the
daily run take their turns), and lets the database's own checks have the last word: a
schedule is ``active`` only with its own unrevoked authorization for an active method.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Final

from giving.contracts.email import TemplateKind
from giving.contracts.ledger import Cadence, PaymentMethodStatus, ScheduleStatus
from giving.contracts.reasons import GiftEventReason, RevocationReason
from giving.contracts.scheduler import ScheduleChange
from giving.core.clock import local_date
from giving.core.errors import Conflict, InvalidInput
from giving.scheduler import repository as repo
from giving.scheduler.calendar import (
    check_anchors,
    check_start_on_rule,
    first_on_rule,
    next_due_date,
    next_period_starts,
)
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


MAX_START_AHEAD: Final = timedelta(days=366)
"""How far ahead a schedule may start (review L4; the same bound checkout offers)."""


def _check_money(
    deps: SchedulerDeps,
    conn: Conn,
    amount: Cents,
    fee_cover: Cents,
    fee_rate: FeeRate | None,
    method_kind: MethodKind | None,
) -> None:
    if amount <= 0 or not 0 <= fee_cover <= amount:
        raise InvalidInput("a schedule's gift is above zero and its covered fee at most the gift")
    if fee_cover and (fee_rate is None or method_kind is None):
        raise InvalidInput("a covered fee needs the rate and the one method it was for")
    if not deps.tenancy.get_settings(conn).limits.allows(amount):
        raise InvalidInput("the gift is outside the church's limits")  # review L4


def _check_dates(
    cadence: Cadence,
    *,
    start_date: date,
    anchor_weekday: int | None,
    anchor_day_1: int | None,
    anchor_day_2: int | None,
    today: date,
) -> None:
    """Anchors that fit the cadence, a start date on the rule (review L3), from today and
    within a year (review L4)."""
    check_anchors(
        cadence,
        start_date=start_date,
        anchor_weekday=anchor_weekday,
        anchor_day_1=anchor_day_1,
        anchor_day_2=anchor_day_2,
    )
    check_start_on_rule(
        cadence, start_date=start_date, anchor_day_1=anchor_day_1, anchor_day_2=anchor_day_2
    )
    if not today <= start_date <= today + MAX_START_AHEAD:
        raise InvalidInput("a schedule starts from today and within a year")


def _check_usable(deps: SchedulerDeps, conn: Conn, method_id: PaymentMethodId | None) -> None:
    """A ``Conflict`` for a method that can no longer be charged, before the database's own
    rule would refuse it with a raw error (review L5)."""
    if (
        method_id is None
        or deps.givers.get_payment_method(conn, method_id).status is not PaymentMethodStatus.ACTIVE
    ):
        raise Conflict("that payment method can no longer be used")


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


def first_date_after_change(
    conn: Conn,
    s: repo.ScheduleRow,
    today: date,
    *,
    cadence: Cadence,
    anchor_weekday: int | None,
    anchor_day_1: int | None,
    anchor_day_2: int | None,
) -> date:
    """The first due date of a schedule whose days change (fix-round-3 item 2; R3). Never two
    charges in one giving period, never a charge sooner than the giver is shown:

    * after the last gift that took, may take or may have taken money
      (``repo.last_charged_date``: succeeded, processing, pending, unknown, held, or money
      recorded for it), the first day of the rule in the next period, by the old cadence and
      the new one, whichever is later (``calendar.next_period_starts``: monthly, the next
      calendar month; weekly and every two weeks, one full period after that due date);
    * never before today, and never on or before a date that already has a gift (one gift per
      schedule and date).

    With nothing charged yet, the first day of the rule from today."""
    earliest = today
    charged = repo.last_charged_date(conn, s.id)
    if charged is not None:
        earliest = max(
            earliest, next_period_starts(s.cadence, charged), next_period_starts(cadence, charged)
        )
    last = repo.last_gift_date(conn, s.id)
    if last is not None and last >= earliest:
        earliest = last + timedelta(days=1)
    return first_on_rule(
        cadence,
        anchor_weekday=anchor_weekday,
        anchor_day_1=anchor_day_1,
        anchor_day_2=anchor_day_2,
        on_or_after=earliest,
    )


def next_date_for_change(
    deps: SchedulerDeps,
    conn: Conn,
    schedule_id: ScheduleId,
    *,
    cadence: Cadence,
    anchor_weekday: int | None,
    anchor_day_1: int | None,
    anchor_day_2: int | None,
) -> date:
    """``SchedulerApi.next_date_for_change``: what the giver is shown before confirming."""
    s = repo.lock_schedule(conn, schedule_id)
    return first_date_after_change(
        conn,
        s,
        _today(deps, conn),
        cadence=cadence,
        anchor_weekday=anchor_weekday,
        anchor_day_1=anchor_day_1,
        anchor_day_2=anchor_day_2,
    )


def create_pending_schedule(
    deps: SchedulerDeps, conn: Conn, new: NewSchedule, *, at: datetime
) -> ScheduleId:
    _check_money(deps, conn, new.amount_cents, new.fee_cover_cents, new.fee_rate, new.method_kind)
    _check_dates(
        new.cadence,
        start_date=new.start_date,
        anchor_weekday=new.anchor_weekday,
        anchor_day_1=new.anchor_day_1,
        anchor_day_2=new.anchor_day_2,
        today=_today(deps, conn),
    )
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
    _check_usable(deps, conn, s.payment_method_id)
    if s.authorization_id is None or repo.authorization_revoked(conn, s.authorization_id):
        raise Conflict("the schedule's authorization has ended")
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
    cancelled; a charge in flight finishes under the terms it was made with. New days start
    exactly on ``first_date_after_change`` (``Conflict`` otherwise): never two charges in one
    giving period, never sooner than the giver was shown (fix-round-3 item 2)."""
    s = repo.lock_schedule(conn, schedule_id)
    if s.status not in {_S.ACTIVE, _S.PAUSED, _S.BLOCKED}:
        raise Conflict("only a set-up, uncancelled schedule can be changed")
    if change.authorization_id == s.authorization_id:
        raise Conflict("a change needs the giver's new authorization")
    _check_money(
        deps, conn, change.amount_cents, change.fee_cover_cents, change.fee_rate, change.method_kind
    )
    method = deps.givers.get_payment_method(conn, change.payment_method_id)
    _check_usable(deps, conn, change.payment_method_id)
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
        if change.start_date is None:
            raise InvalidInput("new dates need a start date")
        cadence, start = change.cadence, change.start_date
        anchors = (change.anchor_weekday, change.anchor_day_1, change.anchor_day_2)
        _check_dates(
            cadence,
            start_date=start,
            anchor_weekday=anchors[0],
            anchor_day_1=anchors[1],
            anchor_day_2=anchors[2],
            today=today,
        )
        expected = first_date_after_change(
            conn,
            s,
            today,
            cadence=cadence,
            anchor_weekday=anchors[0],
            anchor_day_1=anchors[1],
            anchor_day_2=anchors[2],
        )
        if start != expected:
            # Fix-round-3 item 2: only the first date the giver was shown, and only the one
            # the period rule gives now (a charge since the page was shown moves it).
            raise Conflict("the first date of the new days has moved: check the change again")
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
