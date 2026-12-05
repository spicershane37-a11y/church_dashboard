# SPDX-License-Identifier: AGPL-3.0-or-later
"""Recurring schedules, due gifts, the daily runner, retries and unknown outcomes (P06).

``Scheduler(SchedulerDeps(...))`` implements ``contracts.scheduler.SchedulerApi``;
``calendar.next_due_date`` implements ``contracts.scheduler.DueDates``. Read
``docs/build-notes/scheduler.md`` for how it is wired in.
"""

from giving.contracts.scheduler import ScheduleChange
from giving.scheduler.calendar import next_due_date
from giving.scheduler.charging import SchedulerDeps
from giving.scheduler.resolver import ResolveReport
from giving.scheduler.runner import Outcome, RunReport
from giving.scheduler.service import Scheduler

__all__ = [
    "Outcome",
    "ResolveReport",
    "RunReport",
    "ScheduleChange",
    "Scheduler",
    "SchedulerDeps",
    "next_due_date",
]
