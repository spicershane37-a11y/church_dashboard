# SPDX-License-Identifier: AGPL-3.0-or-later
"""Backups hold every row, and restores never touch a live system (fix B item 1; R4
findings 1 and 2; R2 F4).

The round trip: a database seeded through the real web pages, the processor (``FakeProvider``)
and the job runner is backed up with the backup login, restored into a second database, and
checked there: the same row counts in every table, every church's audit chain verifies, and
every sealed value opens with the master keys (``restore_check``)."""

from __future__ import annotations

import io
import os
import secrets
import stat
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

import psycopg
import pytest
from psycopg import errors
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from giving.audit.verify import Problem, Verification
from giving.core.clock import FakeClock
from giving.core.errors import ConfigError
from giving.db.bootstrap import (
    APP_ROLE,
    BACKUP_ROLE,
    create_database,
    database_exists,
    drop_database,
    ensure_backup_role,
    grant_backup_reads,
)
from giving.db.migrate import migrate
from giving.db.pool import make_pool
from giving.ops import backup
from giving.ops.backup import (
    SEAL_PURPOSES,
    BackupFailed,
    BackupRefused,
    PgTools,
    dump_counts,
    restore,
    restore_check,
    table_counts,
)
from giving.ops.cli import EXIT_OK, EXIT_PROBLEMS, EXIT_USAGE, main
from giving.vault import LocalKeyVault
from giving.vault.rotation import SEALED_COLUMNS
from tests.conftest import EPOCH, TestDatabase, admin_connect
from tests.e2e.support import make_world
from tests.fixtures.real_stack import BASE_URL, RealStack, build_real_stack

pytestmark = pytest.mark.db

TOOLS = PgTools.find(os.environ.get("GIVING_PG_BIN"))


def _url(conninfo: str, user: str | None = None, password: str | None = None) -> str:
    parts = conninfo_to_dict(conninfo)
    user = user or str(parts["user"])
    secret = password if password is not None else parts.get("password")
    login = f"{quote(user)}:{quote(str(secret))}" if secret else quote(user)
    return f"postgresql://{login}@{parts['host']}:{parts['port']}/{parts['dbname']}"


@dataclass
class Seeded:
    db: TestDatabase
    stack: RealStack
    backup_url: str
    server_admin: str  # a superuser URL to the server (database "postgres")


@pytest.fixture
def seeded(empty_database: TestDatabase, admin_url: str) -> Iterator[Seeded]:
    """A database of its own with one church, a card gift paid on the processor's page and
    its events delivered, and the jobs run: givers, permission texts, emails, audit."""
    migrate(empty_database.owner_url, FakeClock(EPOCH))
    password = secrets.token_hex(12)
    with admin_connect(admin_url) as admin:
        ensure_backup_role(admin, password=password)
    with admin_connect(empty_database.admin_url) as admin:
        grant_backup_reads(admin)
    pool = make_pool(empty_database.app_url, min_size=1, max_size=8)
    try:
        stack = build_real_stack(pool, FakeClock(EPOCH))
        world = make_world(stack)
        checkout = world.start(1)
        world.pay(checkout)
        assert set(world.deliver()) == {200}
        world.jobs("outbox", "sign_in_queue")
        yield Seeded(
            db=empty_database,
            stack=stack,
            backup_url=_url(empty_database.app_url, BACKUP_ROLE, password),
            server_admin=_url(admin_url),
        )
    finally:
        pool.close()


def _app_password_hash(admin_url: str) -> Any:
    with admin_connect(admin_url) as admin:
        return admin.execute(
            "select rolpassword from pg_authid where rolname = %s", (APP_ROLE,)
        ).fetchone()


def test_the_seal_purposes_cover_every_sealed_column() -> None:
    assert set(SEAL_PURPOSES) == set(SEALED_COLUMNS)


def test_a_backup_restored_into_a_second_database_holds_everything_and_opens(
    seeded: Seeded, tmp_path: Path
) -> None:
    """The lead's test (fix B item 1): back up, restore into a second database, verify the
    audit chain, open sealed data with the keys, compare row counts."""
    dump = tmp_path / "giving.dump"
    counts = backup.backup(seeded.backup_url, dump, TOOLS)
    assert stat.S_IMODE(dump.stat().st_mode) == 0o600
    assert not dump.with_name("giving.dump.partial").exists()
    assert counts["public.gifts"] >= 1
    assert counts["public.audit_log"] > 0
    assert counts["public.givers"] == 1
    with psycopg.Connection.connect(seeded.db.admin_url) as conn:
        assert table_counts(conn) == counts  # the superuser's view: every row
    assert dump_counts(TOOLS, dump) == counts

    password_before = _app_password_hash(seeded.server_admin)
    name = f"giving_test_{secrets.token_hex(6)}"
    try:
        restored = restore(seeded.server_admin, dump, name, TOOLS)
        assert restored == counts
        assert _app_password_hash(seeded.server_admin) == password_before  # nothing reset
        with pytest.raises(BackupRefused, match="already exists"):
            restore(seeded.server_admin, dump, name, TOOLS)
    finally:
        with admin_connect(seeded.server_admin) as admin:
            drop_database(admin, name)

    report = restore_check(
        seeded.server_admin, dump, TOOLS, vault=seeded.stack.vault, clock=seeded.stack.clock
    )
    assert report.problems == []
    assert (report.tables, report.rows, report.churches) == (
        len(counts), sum(counts.values()), 1
    )  # fmt: skip
    assert report.audit_entries == counts["public.audit_log"]
    # Fix A's tables travel too, and the restored record's keyed MACs check (join A and B).
    assert counts["public.audit_macs"] > 0
    assert counts["public.church_changes"] >= 1  # the first account's change
    assert 0 < report.audit_macs_through <= report.audit_entries
    with psycopg.Connection.connect(seeded.db.admin_url) as conn:
        sealed = sum(
            conn.execute(f"select count({c}) from {t}").fetchone()[0]  # type: ignore[index]  # noqa: S608
            for t, c in SEALED_COLUMNS
            if SEAL_PURPOSES[(t, c)] is not None  # processor keys stay with providers/ (S7)
        )
    assert report.sealed_opened == sealed > 0
    with admin_connect(seeded.server_admin) as admin:
        assert not database_exists(admin, report.database)  # the scratch copy is gone


def test_the_restore_check_finds_wrong_keys_and_keeps_the_copy_when_asked(
    seeded: Seeded, tmp_path: Path
) -> None:
    dump = tmp_path / "giving.dump"
    backup.backup(seeded.backup_url, dump, TOOLS)
    other = LocalKeyVault.from_spec(LocalKeyVault.generate_spec())
    report = restore_check(
        seeded.server_admin, dump, TOOLS, vault=other, clock=seeded.stack.clock, keep=True
    )
    try:
        assert len(report.problems) == 1
        assert report.problems[0].startswith("master keys: master key version 1 does not open")
        assert report.sealed_opened == 0
    finally:
        with admin_connect(seeded.server_admin) as admin:
            assert database_exists(admin, report.database)
            drop_database(admin, report.database)


def test_the_restore_check_reports_a_broken_chain_values_that_do_not_open_and_old_migrations(
    seeded: Seeded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dump = tmp_path / "giving.dump"
    backup.backup(seeded.backup_url, dump, TOOLS)
    monkeypatch.setattr(backup, "migrations_match", lambda applied: False)
    monkeypatch.setattr(
        backup, "verify_chain",
        lambda conn, tenant_id, vault: Verification(checked=3, head=None,
                                                    problem=Problem.HASH, bad_seq=4),
    )  # fmt: skip

    def refuse(*args: object, **kwargs: object) -> bytes:
        raise backup.GivingError("does not open")

    monkeypatch.setattr(backup, "open_sealed", refuse)
    report = restore_check(
        seeded.server_admin, dump, TOOLS, vault=seeded.stack.vault, clock=seeded.stack.clock
    )
    assert report.problems[0] == "migrations: not the program's (run migrate on the copy)"
    assert report.problems[1].endswith("audit chain broken at 4 (hash)")
    assert "sealed values did not open" in report.problems[2]
    assert report.sealed_opened == 0


def test_the_restore_check_checks_the_keyed_macs_of_the_record(
    seeded: Seeded, tmp_path: Path
) -> None:
    """Join of fixes A and B: ``restore-check`` checks each entry's keyed MAC, not only the
    hash chain. A backup whose MAC table was altered (here by the superuser, past the
    table's append-only trigger) is reported. Removal proof (join-A-B.md): without the
    vault passed to ``verify_chain`` in ``_check_copy`` this test fails."""
    with admin_connect(seeded.db.admin_url) as admin:
        admin.execute("set session_replication_role = replica")
        changed = admin.execute(
            "update audit_macs set mac = sha256(mac) where seq = (select max(seq) from audit_macs)"
        )
        assert changed.rowcount == 1
    dump = tmp_path / "giving.dump"
    backup.backup(seeded.backup_url, dump, TOOLS)
    report = restore_check(
        seeded.server_admin, dump, TOOLS, vault=seeded.stack.vault, clock=seeded.stack.clock
    )
    assert len(report.problems) == 1
    assert report.problems[0].endswith("(mac)")
    assert "audit chain broken at" in report.problems[0]


def test_a_login_bound_by_row_security_is_refused_and_writes_nothing(
    seeded: Seeded, tmp_path: Path
) -> None:
    """R4 finding 1: the owner's dump either stops or holds no church rows. Removal proof
    (fix-B.md): without the login check the owner's ``--snapshot`` dump stops on the first
    church table, and with row security switched on it would be empty."""
    dump = tmp_path / "giving.dump"
    for url in (_url(seeded.db.owner_url), _url(seeded.db.app_url)):
        with pytest.raises(BackupRefused, match="bound by row-level security"):
            backup.backup(url, dump, TOOLS)
    assert list(tmp_path.iterdir()) == []


def test_a_dump_that_does_not_hold_every_row_is_deleted_not_reported(
    seeded: Seeded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Refuse to report success on a partial dump (fix B item 1). Removal proof: without
    the comparison this backup succeeds with a table's rows missing."""
    real = backup.dump_counts

    def short(tools: PgTools, path: Path) -> dict[str, int]:
        counts = real(tools, path)
        counts["public.gifts"] -= 1
        del counts["public.funds"]
        return counts

    monkeypatch.setattr(backup, "dump_counts", short)
    dump = tmp_path / "giving.dump"
    with pytest.raises(BackupFailed, match="does not hold every row") as caught:
        backup.backup(seeded.backup_url, dump, TOOLS)
    assert "public.funds: " in str(caught.value)
    assert "missing found" in str(caught.value)
    assert list(tmp_path.iterdir()) == []


def test_a_failed_dump_leaves_no_file(seeded: Seeded, tmp_path: Path) -> None:
    broken = PgTools(pg_dump="/bin/false", pg_restore=TOOLS.pg_restore)
    dump = tmp_path / "giving.dump"
    (tmp_path / "giving.dump.partial").write_text("left by a crash")
    with pytest.raises(BackupFailed, match=r"pg_dump stopped \(exit 1\)"):
        backup.backup(seeded.backup_url, dump, broken)
    assert list(tmp_path.iterdir()) == []


def test_backup_refuses_an_existing_file_or_a_missing_folder(
    seeded: Seeded, tmp_path: Path
) -> None:
    there = tmp_path / "there.dump"
    there.write_text("an older backup")
    with pytest.raises(BackupRefused, match="already exists"):
        backup.backup(seeded.backup_url, there, TOOLS)
    with pytest.raises(BackupRefused, match="folder"):
        backup.backup(seeded.backup_url, tmp_path / "no" / "x.dump", TOOLS)
    assert there.read_text() == "an older backup"


def test_a_table_the_backup_login_may_not_read_is_a_plain_refusal(
    seeded: Seeded, tmp_path: Path
) -> None:
    """CONFIRM-2 X11: before, a traceback (``InsufficientPrivilege``); now a refusal that
    names the table, and no file."""
    with admin_connect(seeded.db.admin_url) as admin:
        admin.execute("create table public.scratch_fake (n int)")
        admin.execute("revoke all on public.scratch_fake from public")
    dump = tmp_path / "giving.dump"
    with pytest.raises(BackupRefused, match=r"may not read the table public\.scratch_fake"):
        backup.backup(seeded.backup_url, dump, TOOLS)
    assert list(tmp_path.iterdir()) == []


def test_reading_back_a_missing_or_broken_file(tmp_path: Path) -> None:
    with pytest.raises(BackupRefused, match="no backup file"):
        dump_counts(TOOLS, tmp_path / "none.dump")
    junk = tmp_path / "junk.dump"
    junk.write_bytes(b"PGDMP not really")
    with pytest.raises(BackupFailed, match="could not be read back"):
        dump_counts(TOOLS, junk)


def test_a_restore_that_fails_or_does_not_hold_every_row_is_removed(
    seeded: Seeded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dump = tmp_path / "giving.dump"
    backup.backup(seeded.backup_url, dump, TOOLS)
    name = f"giving_test_{secrets.token_hex(6)}"
    broken = PgTools(pg_dump=TOOLS.pg_dump, pg_restore=TOOLS.pg_restore)
    real_counts = backup.table_counts

    def fewer(conn: Any) -> dict[str, int]:
        counts = real_counts(conn)
        counts["public.audit_log"] = 0
        return counts

    monkeypatch.setattr(backup, "table_counts", fewer)
    with pytest.raises(BackupFailed, match="restored copy does not hold every row"):
        restore(seeded.server_admin, dump, name, broken)
    monkeypatch.undo()

    def stop(argv: list[str], env: dict[str, str], what: str) -> None:
        raise BackupFailed(f"{what} stopped (exit 1): error: test")

    monkeypatch.setattr(backup, "_run", stop)
    with pytest.raises(BackupFailed, match="pg_restore stopped"):
        restore(seeded.server_admin, dump, name, TOOLS)
    with admin_connect(seeded.server_admin) as admin:
        assert not database_exists(admin, name)


def test_a_restore_killed_part_way_is_cleaned_up_by_the_next(
    seeded: Seeded, tmp_path: Path
) -> None:
    """CONFIRM N13: a restore is made under a name of its own and renamed only once complete;
    a killed one (here: its half-made database left behind) is removed by the next, and the
    name asked for never holds a half-made copy."""
    dump = tmp_path / "giving.dump"
    backup.backup(seeded.backup_url, dump, TOOLS)
    name = f"giving_test_{secrets.token_hex(6)}"
    left = backup.staging_name(name)
    with admin_connect(seeded.server_admin) as admin:
        create_database(admin, left)  # what a SIGKILL during pg_restore leaves
    try:
        restore(seeded.server_admin, dump, name, TOOLS)
        with admin_connect(seeded.server_admin) as admin:
            assert database_exists(admin, name)
            assert not database_exists(admin, left)
    finally:
        with admin_connect(seeded.server_admin) as admin:
            drop_database(admin, name)
            drop_database(admin, left)
    assert backup.staging_name("x" * 63).endswith("_restoring")
    assert len(backup.staging_name("x" * 63)) == 63


def test_the_tools_are_found_or_named(tmp_path: Path) -> None:
    assert PgTools.find(None).pg_dump.endswith("pg_dump")
    with pytest.raises(ConfigError, match="pg_dump was not found"):
        PgTools.find(str(tmp_path))
    assert PgTools.find(str(Path(TOOLS.pg_dump).parent)) == PgTools(
        pg_dump=str(Path(TOOLS.pg_dump).parent / "pg_dump"),
        pg_restore=str(Path(TOOLS.pg_dump).parent / "pg_restore"),
    )


def test_the_backup_login_reads_everything_and_changes_nothing(seeded: Seeded) -> None:
    with psycopg.Connection.connect(seeded.backup_url) as conn:
        assert conn.execute("select count(*) from gifts").fetchone()[0] >= 1  # type: ignore[index]
        statements = (
            "delete from gifts",
            "update funds set name = name",
            "insert into job_state (job, last_started_at) values ('x', now())",
        )
        for statement in statements:
            # Refused twice over: no privilege, and read only by default (CONFIRM N7).
            with pytest.raises((errors.InsufficientPrivilege, errors.ReadOnlySqlTransaction)):
                conn.execute(statement)
            conn.rollback()
            conn.execute("set transaction read write")
            with pytest.raises(errors.InsufficientPrivilege):
                conn.execute(statement)
            conn.rollback()
    from giving.core.errors import UnsafeDatabaseRole

    with pytest.raises(UnsafeDatabaseRole, match="BYPASSRLS"):
        make_pool(make_conninfo(seeded.backup_url), min_size=1, max_size=1)


# --- the command line ---------------------------------------------------------------------


def _env(seeded: Seeded, **more: str) -> dict[str, str]:
    return {
        "GIVING_ENVIRONMENT": "test",
        "GIVING_DATABASE_URL": _url(seeded.db.app_url),
        "GIVING_MASTER_KEYS": LocalKeyVault.generate_spec(),
        "GIVING_PUBLIC_BASE_URL": BASE_URL,
        **more,
    }


def test_the_commands_back_up_restore_and_check(seeded: Seeded, tmp_path: Path) -> None:
    dump = tmp_path / "nightly.dump"
    out = io.StringIO()
    keys = _spec_of(seeded.stack.vault)
    env = _env(seeded, GIVING_BACKUP_DATABASE_URL=seeded.backup_url, GIVING_MASTER_KEYS=keys)
    assert main(["backup", "--file", str(dump)], env=env, out=out) == EXIT_OK
    lines = out.getvalue().splitlines()
    assert lines[0] == f"backup: {dump}"
    assert lines[2] == "checked: every table's rows are in the file"
    assert lines[3] == "recorded in each church's record: 1 churches"  # CONFIRM N10
    # With master keys that are not the database's, the backup is made but the command says
    # it could not be recorded, and fails.
    out = io.StringIO()
    wrong = {**env, "GIVING_MASTER_KEYS": LocalKeyVault.generate_spec()}
    assert main(["backup", "--file", str(tmp_path / "b2.dump")], env=wrong, out=out) == 1
    assert "NOT recorded in the churches' records" in out.getvalue()
    out = io.StringIO()
    assert main(["backup", "--file", str(dump)], env=env, out=out) == 3
    assert out.getvalue() == "refused: that backup file already exists: choose a new name\n"

    name = f"giving_test_{secrets.token_hex(6)}"
    admin_env = _env(seeded, GIVING_ADMIN_DATABASE_URL=seeded.server_admin)
    try:
        out = io.StringIO()
        code = main(["restore", "--file", str(dump), "--database", name], env=admin_env, out=out)
        assert code == EXIT_OK
        assert out.getvalue().startswith(f"restored into: {name}\ntables: ")
    finally:
        with admin_connect(seeded.server_admin) as admin:
            drop_database(admin, name)

    out = io.StringIO()
    code = main(["restore-check", "--file", str(dump)], env=admin_env, out=out)
    text = out.getvalue()
    assert code == EXIT_PROBLEMS  # these master keys are not the database's
    assert "PROBLEM: master keys:" in text
    assert text.endswith("result: FAILED\n")
    good = {**admin_env, "GIVING_MASTER_KEYS": _spec_of(seeded.stack.vault)}
    out = io.StringIO()
    assert main(["restore-check", "--file", str(dump)], env=good, out=out) == EXIT_OK
    assert "(removed)\nresult: ok\n" in out.getvalue()
    # CONFIRM N10: the check read every church's sealed values; each church's record says so.
    assert out.getvalue().endswith("recorded in each church's record: 1 churches\n")
    with admin_connect(seeded.db.admin_url) as admin:
        commands = [
            r[0]
            for r in admin.execute(
                "select data::jsonb ->> 'command' from audit_log"
                " where action = 'operator.access' order by seq"
            )
        ]
    assert commands[-1] == "restore_check"
    assert "Test Giver" not in text + out.getvalue()


def _spec_of(vault: LocalKeyVault) -> str:
    keys = vault._keys
    import base64

    return ",".join(f"{v}:{base64.b64encode(k).decode()}" for v, k in keys.items())


def test_the_commands_say_what_they_need_and_report_failures(
    seeded: Seeded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dump = tmp_path / "x.dump"
    out = io.StringIO()
    assert main(["backup", "--file", str(dump)], env=_env(seeded), out=out) == EXIT_USAGE
    assert out.getvalue() == "error: GIVING_BACKUP_DATABASE_URL is required to back up\n"
    for command in (["restore", "--file", str(dump), "--database", "giving_x"],
                    ["restore-check", "--file", str(dump)]):  # fmt: skip
        out = io.StringIO()
        assert main(command, env=_env(seeded), out=out) == EXIT_USAGE
        assert "GIVING_ADMIN_DATABASE_URL is required" in out.getvalue()

    def fail(*args: object, **kwargs: object) -> None:
        raise BackupFailed("the backup does not hold every row: public.gifts: 1 expected")

    for name in ("backup", "restore", "restore_check"):
        monkeypatch.setattr(backup, name, fail)
    env = _env(seeded, GIVING_BACKUP_DATABASE_URL=seeded.backup_url,
               GIVING_ADMIN_DATABASE_URL=seeded.server_admin)  # fmt: skip
    for command, last in (
        (["backup", "--file", str(dump)], "no backup was kept"),
        (
            ["restore", "--file", str(dump), "--database", "giving_x"],
            "the new database was removed",
        ),
        (["restore-check", "--file", str(dump)], "FAILED: the backup does not hold every row"),
    ):
        out = io.StringIO()
        assert main(command, env=env, out=out) == EXIT_PROBLEMS
        assert out.getvalue().splitlines()[-1].startswith(last.split(":")[0])
