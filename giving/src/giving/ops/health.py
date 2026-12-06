# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the readiness page and the ``health`` command show (BUILD.md I1).

``check_health(services)`` answers, without raising:

* whether the database answers at all;
* whether its migrations are exactly the files the program was built with (none missing,
  none edited, none unknown): a program must not serve a database it does not match;
* for each job: when it last started and last succeeded, whether it is running now, and
  whether it is **overdue** (no success within ``OVERDUE_AFTER`` of its cadence);
* the oldest item still waiting for a person or a retry (``stuck_items`` not resolved),
  across all churches, and when it first failed.

``Health.ready`` is the readiness answer: the database answers and its migrations match.
Overdue jobs and old stuck items do not make the program unready (a request can still be
served) but are shown, and ``checks`` (the command line) reports them as problems. Nothing
here names a giver, a church's people or any amount; church ids only.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Final

import psycopg

from giving.db import service_tx, tenant_tx
from giving.db.migrate import MIGRATIONS_DIR, discover
from giving.ops import repository as repo
from giving.ops.jobs import JOBS, Job

if TYPE_CHECKING:
    from collections.abc import Sequence

    from giving.ops.compose import Services

OVERDUE_AFTER: Final = 2
"""A job is overdue when its last success is older than this many of its cadences (or it has
never succeeded)."""


@dataclass(frozen=True, slots=True)
class JobHealth:
    name: str
    every: timedelta
    last_started_at: datetime | None
    last_ok_at: datetime | None
    last_outcome: str | None
    running_since: datetime | None
    overdue: bool


@dataclass(frozen=True, slots=True)
class Health:
    database: bool
    migrations_current: bool
    jobs: tuple[JobHealth, ...] = ()
    oldest_waiting_since: datetime | None = None
    oldest_waiting_church: str | None = None

    @property
    def ready(self) -> bool:
        return self.database and self.migrations_current

    @property
    def overdue_jobs(self) -> tuple[str, ...]:
        return tuple(job.name for job in self.jobs if job.overdue)


def migrations_match(applied: dict[int, str], directory: Path = MIGRATIONS_DIR) -> bool:
    """Whether the applied migrations are exactly the files in ``directory``."""
    return applied == {m.version: m.sha256 for m in discover(directory)}


def _job_health(job: Job, row: repo.JobStateRow | None, now: datetime) -> JobHealth:
    if row is None:
        return JobHealth(job.name, job.every, None, None, None, None, overdue=True)
    last_ok = row.last_ok_at
    overdue = last_ok is None or now - last_ok > OVERDUE_AFTER * job.every
    return JobHealth(
        job.name,
        job.every,
        row.last_started_at,
        last_ok,
        row.last_outcome,
        row.running_since,
        overdue=overdue,
    )


def is_ready(s: Services, *, migrations_dir: Path = MIGRATIONS_DIR) -> bool:
    """``Health.ready`` alone, cheaply, for the web's readiness page: the database answers and
    its migrations are exactly the program's (no job table, no church visited). Never raises
    for a database that is down."""
    try:
        with service_tx(s.pool) as conn:
            return migrations_match(repo.applied_migrations(conn), migrations_dir)
    except psycopg.Error:
        return False


def check_health(
    s: Services, *, jobs: Sequence[Job] = JOBS, migrations_dir: Path = MIGRATIONS_DIR
) -> Health:
    """The readiness data (module docstring). Never raises for a database that is down."""
    now = s.clock.now()
    try:
        with service_tx(s.pool) as conn:
            current = migrations_match(repo.applied_migrations(conn), migrations_dir)
            states = {row.job: row for row in repo.job_states(conn)}
            churches = s.tenancy.churches_for_mail(conn)
        oldest: tuple[datetime, str] | None = None
        for tenant_id in churches:
            with tenant_tx(s.pool, tenant_id) as conn:
                since = repo.oldest_waiting_item(conn)
            if since is not None and (oldest is None or since < oldest[0]):
                oldest = (since, str(tenant_id))
    except psycopg.Error:  # the database did not answer (a closed or exhausted pool too)
        return Health(database=False, migrations_current=False)
    return Health(
        database=True,
        migrations_current=current,
        jobs=tuple(_job_health(job, states.get(job.name), now) for job in jobs),
        oldest_waiting_since=None if oldest is None else oldest[0],
        oldest_waiting_church=None if oldest is None else oldest[1],
    )
