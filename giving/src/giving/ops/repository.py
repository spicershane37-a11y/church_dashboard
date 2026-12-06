# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every SQL statement of ``giving.ops``, in one place (decision D4: no ORM, explicit SQL).

``ops`` writes one table of its own, ``job_state`` (migration 0004, service scope only). The
rest are reads the command line and the readiness page need and no package's API offers:
which processor accounts are active (for the daily re-probe), whether a year already has
statements, which migrations the database has, and the age of a church's oldest item still
waiting. Every change to another package's table goes through that package.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Final

from giving.contracts.scheduler import ADVISORY_TRY_LOCK, ADVISORY_UNLOCK, lock_text_for_job
from giving.contracts.stuck import StuckKind
from giving.core.ids import ProviderAccountId

if TYPE_CHECKING:
    from giving.db.pool import Conn

_START: Final = (
    "insert into job_state (job, running_since, last_started_at) values (%s, %s, %s)"
    " on conflict (job) do update set running_since = excluded.running_since,"
    " last_started_at = excluded.last_started_at"
)
_FINISH: Final = (
    "update job_state set running_since = null, last_finished_at = %s, last_outcome = %s,"
    " last_ok_at = case when %s then %s else last_ok_at end,"
    " churches_visited = %s, churches_failed = %s where job = %s"
)
_STATES: Final = (
    "select job, running_since, last_started_at, last_finished_at, last_outcome, last_ok_at,"
    " churches_visited, churches_failed from job_state order by job"
)


_ITEMS_FAILED: Final = (
    "select count(*) from stuck_items where kind = any(%s) and status <> 'resolved'"
    " and last_failed_at >= %s"
)


def items_failed_since(conn: Conn, kinds: tuple[StuckKind, ...], since: datetime) -> int:
    """How many of the church's items of ``kinds`` failed at or after ``since`` and are not
    resolved (``ops.jobs``: a job's items that failed during its step)."""
    row = conn.execute(_ITEMS_FAILED, ([k.value for k in kinds], since)).fetchone()
    return int(row[0]) if row else 0


@dataclass(frozen=True, slots=True)
class ChurchUser:
    """One church user as the operator may see it: an id, a status, roles. Never a name or
    an address (those are sealed and stay so)."""

    id: str
    status: str
    roles: tuple[str, ...]
    created_on: str


_USERS: Final = (
    "select u.id::text, u.status, coalesce(array_agg(r.role order by r.role)"
    " filter (where r.role is not null), '{}'), u.created_at::date::text"
    " from users u left join user_roles r on r.user_id = u.id"
    " group by u.id, u.status, u.created_at order by u.created_at, u.id"
)


def church_users(conn: Conn) -> list[ChurchUser]:
    """The church's users (the ``tenant_tx``'s church), oldest first (``list-users``)."""
    return [
        ChurchUser(id=row[0], status=row[1], roles=tuple(row[2]), created_on=row[3])
        for row in conn.execute(_USERS).fetchall()
    ]


@dataclass(frozen=True, slots=True)
class JobStateRow:
    """One ``job_state`` row."""

    job: str
    running_since: datetime | None
    last_started_at: datetime
    last_finished_at: datetime | None
    last_outcome: str | None
    last_ok_at: datetime | None
    churches_visited: int
    churches_failed: int


def try_lock_job(conn: Conn, job: str) -> bool:
    """The job's session lock on ``conn`` (a connection held for the whole run)."""
    row = conn.execute(ADVISORY_TRY_LOCK, (lock_text_for_job(job),)).fetchone()
    return bool(row and row[0])


def unlock_job(conn: Conn, job: str) -> None:
    conn.execute(ADVISORY_UNLOCK, (lock_text_for_job(job),))


def start_job(conn: Conn, job: str, *, at: datetime) -> None:
    conn.execute(_START, (job, at, at))


def finish_job(conn: Conn, job: str, *, at: datetime, ok: bool, visited: int, failed: int) -> None:
    conn.execute(_FINISH, (at, "ok" if ok else "failed", ok, at, visited, failed, job))


def job_states(conn: Conn) -> list[JobStateRow]:
    """Every job's state (service scope)."""
    return [JobStateRow(*row) for row in conn.execute(_STATES).fetchall()]


def active_accounts(conn: Conn) -> list[ProviderAccountId]:
    """The church's ``active`` processor accounts, oldest first (the daily re-probe)."""
    rows = conn.execute(
        "select id from provider_accounts where status = 'active' order by created_at, id"
    ).fetchall()
    return [ProviderAccountId(row[0]) for row in rows]


def year_has_statements(conn: Conn, year: int) -> bool:
    row = conn.execute("select exists (select 1 from statements where year = %s)", (year,))
    return bool(row.fetchall()[0][0])


def applied_migrations(conn: Conn) -> dict[int, str]:
    """Version to SHA-256 of every applied migration (service scope)."""
    rows = conn.execute("select version, sha256 from schema_migrations").fetchall()
    return {int(version): str(digest) for version, digest in rows}


def oldest_waiting_item(conn: Conn) -> datetime | None:
    """When the church's oldest stuck item that is not resolved first failed."""
    rows = conn.execute(
        "select min(first_failed_at) from stuck_items where status <> 'resolved'"
    ).fetchall()
    found: datetime | None = rows[0][0]
    return found
