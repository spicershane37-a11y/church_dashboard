# SPDX-License-Identifier: AGPL-3.0-or-later
"""The migration runner (decision D5; BUILD.md Phase 0: "applies cleanly to an empty database,
and a second run changes nothing")."""

from __future__ import annotations

import shutil
from pathlib import Path

import psycopg
import pytest

from giving.core.clock import FakeClock
from giving.core.errors import MigrationError
from giving.db.migrate import MIGRATIONS_DIR, discover, migrate
from tests.conftest import EPOCH, TestDatabase

NEXT = len(sorted(MIGRATIONS_DIR.glob("[0-9][0-9][0-9][0-9]_*.sql"))) + 1
"""The number the next migration file would take."""

SNAPSHOT = """
select string_agg(item, E'\\n' order by item) from (
  select 'rel ' || c.relname || ' ' || c.relkind::text || ' ' || c.relrowsecurity::text
         || c.relforcerowsecurity::text || ' ' || coalesce(array_to_string(c.relacl, ','), '')
    from pg_class c join pg_namespace n on n.oid = c.relnamespace where n.nspname = 'public'
  union all
  select 'con ' || conrelid::regclass || ' ' || conname || ' ' || pg_get_constraintdef(oid)
    from pg_constraint where connamespace = 'public'::regnamespace
  union all
  select 'pol ' || tablename || ' ' || policyname || ' ' || coalesce(qual, '')
    from pg_policies where schemaname = 'public'
  union all
  select 'trg ' || tgrelid::regclass || ' ' || tgname from pg_trigger where not tgisinternal
  union all
  select 'fn ' || proname || ' ' || md5(prosrc) from pg_proc
    where pronamespace = 'public'::regnamespace
  union all
  select 'mig ' || version || ' ' || sha256 || ' ' || applied_at from schema_migrations
) items (item)
"""


def snapshot(url: str) -> str:
    with psycopg.Connection.connect(url) as conn:
        row = conn.execute(SNAPSHOT).fetchone()
    assert row is not None
    return str(row[0])


def copy_migrations(tmp_path: Path) -> Path:
    target = tmp_path / "migrations"
    shutil.copytree(MIGRATIONS_DIR, target)
    return target


def test_migrations_apply_cleanly_to_an_empty_database(empty_database: TestDatabase) -> None:
    applied = migrate(empty_database.owner_url, FakeClock(EPOCH))
    assert applied == [m.version for m in discover(MIGRATIONS_DIR)]
    assert applied[0] == 1


def test_a_second_run_changes_nothing(empty_database: TestDatabase) -> None:
    migrate(empty_database.owner_url, FakeClock(EPOCH))
    before = snapshot(empty_database.owner_url)
    assert migrate(empty_database.owner_url, FakeClock(EPOCH)) == []
    assert snapshot(empty_database.owner_url) == before


def test_a_migration_edited_after_it_was_applied_stops_the_runner(
    empty_database: TestDatabase, tmp_path: Path
) -> None:
    directory = copy_migrations(tmp_path)
    migrate(empty_database.owner_url, FakeClock(EPOCH), directory)
    first = directory / "0001_initial.sql"
    first.write_bytes(first.read_bytes() + b"\n-- an innocent-looking edit\n")
    with pytest.raises(MigrationError, match="edited after it was applied"):
        migrate(empty_database.owner_url, FakeClock(EPOCH), directory)


def test_a_database_ahead_of_the_files_stops_the_runner(
    empty_database: TestDatabase, tmp_path: Path
) -> None:
    directory = copy_migrations(tmp_path)
    extra = directory / f"{NEXT:04d}_add_nothing.sql"
    extra.write_text("-- SPDX-License-Identifier: AGPL-3.0-or-later\nselect 1;\n")
    assert migrate(empty_database.owner_url, FakeClock(EPOCH), directory) == list(
        range(1, NEXT + 1)
    )
    extra.unlink()
    with pytest.raises(MigrationError, match="the files do not"):
        migrate(empty_database.owner_url, FakeClock(EPOCH), directory)


def test_a_failing_migration_is_rolled_back_and_reported(
    empty_database: TestDatabase, tmp_path: Path
) -> None:
    directory = copy_migrations(tmp_path)
    (directory / f"{NEXT:04d}_broken.sql").write_text(
        "create table half_done (x int);\nselect * from no_such_table;\n"
    )
    with pytest.raises(MigrationError, match=f"{NEXT:04d}_broken failed and was rolled back"):
        migrate(empty_database.owner_url, FakeClock(EPOCH), directory)
    with psycopg.Connection.connect(empty_database.owner_url) as conn:
        versions = [r[0] for r in conn.execute("select version from schema_migrations")]
        assert versions == list(range(1, NEXT))
        assert conn.execute("select to_regclass('half_done')").fetchone() == (None,)


def test_a_table_held_by_another_session_stops_a_migration_soon_not_never(
    empty_database: TestDatabase, tmp_path: Path
) -> None:
    """CONFIRM-2 X9: a session holding a table (the backup login can lift its own time limits
    and keep a transaction open) used to stall ``migrate`` without end; now the migration
    waits ``lock_timeout``, is rolled back, and says why."""
    directory = copy_migrations(tmp_path)
    migrate(empty_database.owner_url, FakeClock(EPOCH), directory)
    scratch = len(list(MIGRATIONS_DIR.glob("*.sql"))) + 1  # the next number after the real ones
    (directory / f"{scratch:04d}_scratch.sql").write_text(
        "alter table funds add column scratch int;\n"
    )
    with psycopg.Connection.connect(empty_database.admin_url) as holder:
        holder.execute("lock table funds in access share mode")  # an open transaction
        with pytest.raises(MigrationError, match="another session holds"):
            migrate(empty_database.owner_url, FakeClock(EPOCH), directory, lock_timeout="1s")
    assert scratch not in migrate(empty_database.owner_url, FakeClock(EPOCH), MIGRATIONS_DIR)


def test_the_runner_refuses_to_run_as_a_superuser(empty_database: TestDatabase) -> None:
    with pytest.raises(MigrationError, match="not as a superuser"):
        migrate(empty_database.admin_url, FakeClock(EPOCH))


@pytest.mark.parametrize(
    ("names", "message"),
    [
        (["0001_a.sql", "0003_c.sql"], "without gaps"),
        (["0002_b.sql"], "without gaps"),
        (["1_a.sql"], "badly named"),
        (["0001_Has_Capitals.sql"], "badly named"),
        (["0001_a.sql", "0001_b.sql"], "without gaps"),
    ],
)
def test_migration_files_must_be_numbered_1_2_3_without_gaps(
    tmp_path: Path, names: list[str], message: str
) -> None:
    for name in names:
        (tmp_path / name).write_text("select 1;\n")
    with pytest.raises(MigrationError, match=message):
        discover(tmp_path)


def test_the_shipped_migrations_are_well_formed() -> None:
    files = discover(MIGRATIONS_DIR)
    assert [f.name for f in files][:1] == ["initial"]
    assert all(len(f.sha256) == 64 for f in files)
