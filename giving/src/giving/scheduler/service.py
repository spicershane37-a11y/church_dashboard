# SPDX-License-Identifier: AGPL-3.0-or-later
"""``Scheduler``: the scheduler package behind ``contracts.scheduler.SchedulerApi``."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from giving.contracts.scheduler import GiverSchedule
from giving.core.errors import Conflict
from giving.core.ids import FundId, GiverId, PaymentMethodId, ScheduleId
from giving.core.money import Cents
from giving.scheduler import charging, resolver, runner, schedules, settle

_GIVER_SCHEDULES = (
    "select id, fund_id, amount_cents, fee_cover_cents, cadence, next_due_date, status,"
    " payment_method_id, method_kind from schedules where giver_id = %s"
    " and status <> 'pending_setup' order by created_at desc, id"
)
_ALL_SCHEDULES = (
    "select id, fund_id, amount_cents, fee_cover_cents, cadence, next_due_date, status,"
    " payment_method_id, method_kind, giver_id from schedules"
    " where status <> 'pending_setup' order by created_at, id"
)


def _schedule(r: tuple[Any, ...]) -> GiverSchedule:
    return GiverSchedule(
        id=ScheduleId(r[0]),
        fund_id=FundId(r[1]),
        amount_cents=Cents(r[2]),
        fee_cover_cents=Cents(r[3]),
        cadence=str(r[4]),
        next_due_date=r[5],
        status=str(r[6]),
        payment_method_id=None if r[7] is None else PaymentMethodId(r[7]),
        method_kind=None if r[8] is None else str(r[8]),
    )


_SET_SETUP_CHECKOUT = (
    "update schedules set setup_checkout_ref = %s, setup_provider_account_id = %s,"
    " updated_at = %s where id = %s and status = 'pending_setup'"
    " and setup_checkout_ref is null"
)

if TYPE_CHECKING:
    from datetime import date, datetime

    from giving.contracts.audit import AuditFunction
    from giving.contracts.authz import Principal
    from giving.contracts.ledger import Cadence
    from giving.contracts.provider import FailureCode
    from giving.contracts.scheduler import NewSchedule, ScheduleChange, SchedulerApi
    from giving.core.ids import (
        AttemptId,
        AuthorizationId,
        GiftId,
        ProviderAccountId,
        TenantId,
    )
    from giving.db.pool import Conn
    from giving.scheduler.charging import SchedulerDeps


class Scheduler:
    """P06. Built once at start-up with ``SchedulerDeps``; the only writer of ``schedules``
    and ``scheduler_runs``. The schedule functions take the caller's ``tenant_tx``; the two
    jobs open their own transactions."""

    def __init__(self, deps: SchedulerDeps) -> None:
        self.deps = deps

    def schedules_for_giver(self, conn: Conn, giver_id: GiverId) -> list[GiverSchedule]:
        return [_schedule(r) for r in conn.execute(_GIVER_SCHEDULES, (giver_id,)).fetchall()]

    def all_schedules(self, conn: Conn) -> list[tuple[GiverId, GiverSchedule]]:
        return [(GiverId(r[9]), _schedule(r)) for r in conn.execute(_ALL_SCHEDULES).fetchall()]

    def create_pending_schedule(
        self, conn: Conn, schedule: NewSchedule, *, at: datetime
    ) -> ScheduleId:
        return schedules.create_pending_schedule(self.deps, conn, schedule, at=at)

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
        schedules.activate_schedule(
            self.deps,
            conn,
            schedule_id,
            payment_method_id=payment_method_id,
            authorization_id=authorization_id,
            first_gift_taken=first_gift_taken,
            at=at,
        )

    def pause_schedule(self, conn: Conn, schedule_id: ScheduleId, *, at: datetime) -> None:
        schedules.pause_schedule(self.deps, conn, schedule_id, at=at)

    def resume_schedule(self, conn: Conn, schedule_id: ScheduleId, *, at: datetime) -> None:
        schedules.resume_schedule(self.deps, conn, schedule_id, at=at)

    def cancel_schedule(self, conn: Conn, schedule_id: ScheduleId, *, at: datetime) -> None:
        schedules.cancel_schedule(self.deps, conn, schedule_id, at=at)

    def change_schedule(
        self, conn: Conn, schedule_id: ScheduleId, change: ScheduleChange, *, at: datetime
    ) -> None:
        """``SchedulerApi.change_schedule`` (contract-gaps 23): a giver's change of amount,
        method or dates, with the new authorization P05 or I1 recorded first."""
        schedules.change_schedule(self.deps, conn, schedule_id, change, at=at)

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
        """``SchedulerApi.next_date_for_change`` (fix-round-3 item 2)."""
        return schedules.next_date_for_change(
            self.deps,
            conn,
            schedule_id,
            cadence=cadence,
            anchor_weekday=anchor_weekday,
            anchor_day_1=anchor_day_1,
            anchor_day_2=anchor_day_2,
        )

    def block_schedules_using(
        self, conn: Conn, payment_method_id: PaymentMethodId, *, at: datetime
    ) -> list[ScheduleId]:
        return schedules.block_schedules_using(self.deps, conn, payment_method_id, at=at)

    def record_failure(
        self,
        conn: Conn,
        gift_id: GiftId,
        attempt_id: AttemptId,
        failure_code: FailureCode,
        *,
        at: datetime,
    ) -> None:
        """``SchedulerApi.record_failure``, the single owner of the rules for a failure
        learned later (decision 7; contract-gaps 22): for P07, after it finished an attempt
        as ``failed`` and moved its gift to ``failed`` (a bank debit that came back days
        later). Emails the giver, then retries (within ``RETRY_EXPIRES_AFTER``), or blocks
        the method and its schedules, by the same rules as a failure the run saw itself; in
        a savepoint, so a refusal there never undoes the caller's move."""
        charging.record_failure(self.deps, conn, gift_id, attempt_id, failure_code, at=at)

    def set_setup_checkout(
        self,
        conn: Conn,
        schedule_id: ScheduleId,
        *,
        checkout_ref: str,
        account_id: ProviderAccountId,
        at: datetime,
    ) -> None:
        """``SchedulerApi.set_setup_checkout`` (added by the fix-phase foundations; the
        database's ``schedules_setup_checkout_guard`` refuses a second or late write too)."""
        done = conn.execute(_SET_SETUP_CHECKOUT, (checkout_ref, account_id, at, schedule_id))
        if done.rowcount != 1:
            raise Conflict("only a schedule being set up, once, names its set-up page")

    def run_day(self, tenant_id: TenantId, *, run_date: date) -> None:
        self.run(tenant_id, run_date=run_date)

    def run(self, tenant_id: TenantId, *, run_date: date) -> runner.RunReport:
        """``run_day``, returning how the run ended."""
        return runner.run_day(self.deps, tenant_id, run_date)

    def resolve_unknown(self, tenant_id: TenantId) -> None:
        self.resolve(tenant_id)

    def settle_items(self, conn: Conn) -> list[settle.SettleItem]:
        """The items an officer may settle: unknown and held attempts (``settle``)."""
        return settle.settle_items(self.deps, conn)

    def settle(
        self,
        tenant_id: TenantId,
        attempt_id: AttemptId,
        *,
        actor: Principal,
        check: settle.Check,
        audit: AuditFunction,
    ) -> settle.SettleOutcome:
        """An officer asks the processor about one item and the answer is recorded
        (``scheduler.settle``; no transaction open while the processor is asked)."""
        return settle.settle(
            self.deps, tenant_id, attempt_id, actor=actor, check=check, audit=audit
        )

    def resolve(self, tenant_id: TenantId) -> resolver.ResolveReport:
        """``resolve_unknown``, returning what the pass did."""
        return resolver.resolve_unknown(self.deps, tenant_id)


if TYPE_CHECKING:

    def _conforms(scheduler: Scheduler) -> SchedulerApi:
        return scheduler
