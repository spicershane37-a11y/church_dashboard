# SPDX-License-Identifier: AGPL-3.0-or-later
"""CONFIRM N7 (MEDIUM): the "read only" backup login stops any job and freezes any church.

``backup-restore.md``: the backup login "may read every row of every table ... and nothing
else". PostgreSQL lets every login run ``pg_advisory_lock``, and the program's locks have
fixed, public names (``contracts.scheduler``): ``giving.ops.job:<job>`` for each job, and
``giving.audit_log:<church>`` taken by ``append_audit`` for every entry. Holding the first stops
that job for every church ("another runner has this job; nothing done": the alert outbox, the
charging run, the change-applying job); holding the second blocks every audited action of the
church (sign-in, settings, gifts' records, operator commands), which then waits with no limit.

Seen on the running install: ``run-job outbox`` and ``run-job apply_changes`` exit 1 with
"another runner has this job" while giving_backup holds the locks; ``verify-audit test-church``
hung until killed while giving_backup held the church's audit lock.

Not collected (``defect_*``): fails while the defect stands."""

from __future__ import annotations

import secrets
from collections.abc import Iterator

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from giving.db.bootstrap import BACKUP_ROLE, ensure_backup_role, grant_backup_reads
from tests.conftest import TestDatabase, admin_connect

pytestmark = pytest.mark.db


@pytest.fixture
def backup_conn(
    test_db: TestDatabase, admin_url: str
) -> Iterator[psycopg.Connection[tuple[object, ...]]]:
    password = secrets.token_hex(12)
    with admin_connect(admin_url) as admin:
        ensure_backup_role(admin, password=password)
    with admin_connect(test_db.admin_url) as admin:
        grant_backup_reads(admin)
    parts = conninfo_to_dict(test_db.app_url)
    parts.update(user=BACKUP_ROLE, password=password)
    with psycopg.Connection.connect(make_conninfo(**parts), autocommit=True) as conn:
        yield conn


def test_the_backup_login_cannot_take_the_programs_locks(backup_conn: psycopg.Connection) -> None:  # type: ignore[type-arg]
    for name in ("giving.ops.job:outbox", "giving.ops.job:daily_run", "giving.audit_log:x"):
        try:
            ((held,),) = backup_conn.execute(
                "select pg_try_advisory_lock(hashtextextended(%s, 0))", (name,)
            ).fetchall()
        except psycopg.errors.InsufficientPrivilege:
            held = False
        assert not held, f"the read-only backup login holds the program's lock {name}"
