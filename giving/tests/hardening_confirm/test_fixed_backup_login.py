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

Fixed (fix-confirm item 8): ``db.bootstrap.harden_database`` revokes every advisory-lock
function from PUBLIC and grants them to the program's and the owner's logins only; the backup
login has a connection limit, a lock timeout, an idle-transaction timeout and is read only by
default. Was ``defect_backup_login.py``; now collected."""

from __future__ import annotations

import secrets
from collections.abc import Iterator

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from giving.contracts.audit import SubjectRef
from giving.db import tenant_tx
from giving.db.bootstrap import (
    BACKUP_CONNECTIONS,
    BACKUP_ROLE,
    ensure_backup_role,
    grant_backup_reads,
)
from tests.conftest import TestDatabase, admin_connect
from tests.fixtures.real_stack import RealStack, ready_church

pytestmark = pytest.mark.db


@pytest.fixture
def backup_conn(
    test_db: TestDatabase, admin_url: str
) -> Iterator[psycopg.Connection[tuple[object, ...]]]:
    password = secrets.token_hex(12)
    with admin_connect(admin_url) as admin:
        # The role's settings outlive a database: start from none, so they are proved made.
        if admin.execute("select 1 from pg_roles where rolname = %s", (BACKUP_ROLE,)).fetchone():
            admin.execute(f"alter role {BACKUP_ROLE} reset all")
        ensure_backup_role(admin, password=password)
    with admin_connect(test_db.admin_url) as admin:
        grant_backup_reads(admin)
    parts = conninfo_to_dict(test_db.app_url)
    parts.update(user=BACKUP_ROLE, password=password)
    with psycopg.Connection.connect(make_conninfo(**parts), autocommit=True) as conn:
        yield conn


def test_the_backup_login_cannot_take_the_programs_locks(backup_conn: psycopg.Connection) -> None:  # type: ignore[type-arg]
    for name in ("giving.ops.job:outbox", "giving.ops.job:daily_run", "giving.audit_log:x"):
        for function in ("pg_try_advisory_lock", "pg_advisory_lock", "pg_advisory_xact_lock",
                         "pg_try_advisory_lock_shared", "pg_advisory_lock_shared"):  # fmt: skip
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                backup_conn.execute(f"select {function}(hashtextextended(%s, 0))", (name,))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            backup_conn.execute("select pg_advisory_lock(1, 2)")


def test_the_backup_login_cannot_stall_the_outbox_or_a_church(
    backup_conn: psycopg.Connection,  # type: ignore[type-arg]
    real_stack: RealStack,
) -> None:
    """It may not lock rows or lock a table in any mode that blocks a write; while it holds
    a table open for reading, the outbox job and a church's record still go on."""
    for sql in (
        "select id from outbox_emails for update",
        "select tenant_id from audit_log for share",
        "lock table outbox_emails in exclusive mode",
        "lock table audit_log in share row exclusive mode",
        "lock table tenants in row exclusive mode",
    ):
        with pytest.raises(psycopg.Error), backup_conn.transaction():
            backup_conn.execute(sql)
    church = ready_church(real_stack)
    with backup_conn.transaction():
        backup_conn.execute("lock table outbox_emails, audit_log in access share mode")
        backup_conn.execute("select count(*) from outbox_emails").fetchall()
        # The program writes the church's record and sends its mail meanwhile, unblocked.
        with tenant_tx(real_stack.pool, church.tenant_id) as conn:
            conn.execute("set local lock_timeout = '2s'")
            seq = real_stack.audit(
                conn, actor=church.officer_principal(), action="settings.update",
                subject=SubjectRef(kind="settings", id=str(church.tenant_id)),
                data={"changed": ["profile"]}, occurred_at=real_stack.clock.now(),
                vault=real_stack.vault,
            )  # fmt: skip
        assert seq > 0
        report = real_stack.delivery.deliver_due(real_stack.pool, church.tenant_id)
        assert report.failed == 0


def test_the_backup_login_is_read_only_and_limited(
    backup_conn: psycopg.Connection,  # type: ignore[type-arg]
) -> None:
    ((read_only, lock_timeout, idle),) = backup_conn.execute(
        "select current_setting('default_transaction_read_only'),"
        " current_setting('lock_timeout'), current_setting('idle_in_transaction_session_timeout')"
    ).fetchall()
    assert (read_only, lock_timeout, idle) == ("on", "5s", "10min")
    ((limit,),) = backup_conn.execute(
        "select rolconnlimit from pg_roles where rolname = current_user"
    ).fetchall()
    assert limit == BACKUP_CONNECTIONS
    with pytest.raises(psycopg.Error), backup_conn.transaction():
        backup_conn.execute("create temporary table t (x int)")


def test_no_other_login_but_the_programs_may_take_an_advisory_lock(test_db: TestDatabase) -> None:
    """Every login but giving_app and giving_owner is refused (PUBLIC has no grant)."""
    with admin_connect(test_db.admin_url) as admin:
        rows = admin.execute(
            "select p.oid::regprocedure::text, p.proacl::text from pg_proc p"
            " where p.proname like 'pg%%advisory%%'"
        ).fetchall()
    assert len(rows) == 21
    for name, acl in rows:
        assert acl is not None, name
        grantees = {item.split("=", 1)[0] for item in acl.strip("{}").split(",")}
        assert "" not in grantees, f"{name} is still granted to PUBLIC"
        assert {"giving_app", "giving_owner"} <= grantees, name
