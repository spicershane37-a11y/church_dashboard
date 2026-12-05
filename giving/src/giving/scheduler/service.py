# SPDX-License-Identifier: AGPL-3.0-or-later
"""``Scheduler``: the scheduler package behind ``contracts.scheduler.SchedulerApi``."""

from __future__ import annotations

from typing import TYPE_CHECKING

from giving.scheduler import charging, resolver, runner, schedules

if TYPE_CHECKING:
    from datetime import date, datetime

    from giving.contracts.provider import FailureCode
    from giving.contracts.scheduler import NewSchedule, SchedulerApi
    from giving.core.ids import (
        AttemptId,
        AuthorizationId,
        GiftId,
        PaymentMethodId,
        ScheduleId,
        TenantId,
    )
    from giving.db.pool import Conn
    from giving.scheduler.charging import SchedulerDeps
    from giving.scheduler.schedules import ScheduleChange


class Scheduler:
    """P06. Built once at start-up with ``SchedulerDeps``; the only writer of ``schedules``
    and ``scheduler_runs``. The schedule functions take the caller's ``tenant_tx``; the two
    jobs open their own transactions."""

    def __init__(self, deps: SchedulerDeps) -> None:
        self.deps = deps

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
        """Not in ``SchedulerApi`` (a contract gap, reported): a giver's change of amount,
        method or dates, with the new authorization P05 or I1 recorded first."""
        schedules.change_schedule(self.deps, conn, schedule_id, change, at=at)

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
        """Not in ``SchedulerApi`` (a contract gap, reported): for P07, after it finished an
        attempt as ``failed`` and moved its gift to ``failed`` (a bank debit that came back
        days later). Emails the giver, then retries, or blocks the method and its
        schedules, by the same rules as a failure the run saw itself."""
        charging.failure_learned_later(self.deps, conn, gift_id, attempt_id, failure_code, at=at)

    def run_day(self, tenant_id: TenantId, *, run_date: date) -> None:
        self.run(tenant_id, run_date=run_date)

    def run(self, tenant_id: TenantId, *, run_date: date) -> runner.RunReport:
        """``run_day``, returning how the run ended."""
        return runner.run_day(self.deps, tenant_id, run_date)

    def resolve_unknown(self, tenant_id: TenantId) -> None:
        self.resolve(tenant_id)

    def resolve(self, tenant_id: TenantId) -> resolver.ResolveReport:
        """``resolve_unknown``, returning what the pass did."""
        return resolver.resolve_unknown(self.deps, tenant_id)


if TYPE_CHECKING:

    def _conforms(scheduler: Scheduler) -> SchedulerApi:
        return scheduler
