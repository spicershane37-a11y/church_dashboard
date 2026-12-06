# SPDX-License-Identifier: AGPL-3.0-or-later
"""The migration runner (decision D5).

Migrations are numbered SQL files in ``giving/migrations``: ``0001_initial.sql``,
``0002_<what>.sql``, ... They are applied in order, each in its own transaction, by the
``giving_owner`` login, and recorded in ``schema_migrations`` with the SHA-256 of the file.

Rules the runner enforces:

* File names are ``NNNN_lowercase_words.sql`` and the numbers run 1, 2, 3 ... with no gaps.
* A file is never edited once applied: if an applied file's SHA-256 has changed, or an
  applied file is missing, the runner stops with ``MigrationError`` and changes nothing.
* Only one runner works at a time (a PostgreSQL advisory lock).
* It refuses to run as a superuser, so that every object is owned by ``giving_owner`` and
  ``FORCE ROW LEVEL SECURITY`` binds everyone else.
* Running it again when nothing is pending changes nothing.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

import psycopg
from psycopg import Connection, sql
from psycopg.rows import TupleRow

from giving.core.clock import Clock
from giving.core.errors import MigrationError

MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "migrations"
"""``giving/migrations`` in a source checkout."""

_FILE_NAME = re.compile(r"^(\d{4})_([a-z0-9]+(?:_[a-z0-9]+)*)\.sql$")

# An arbitrary constant: the key of the advisory lock that lets only one runner work at once.
_LOCK_KEY = 7_406_330_001

_BOOTSTRAP = """
create table if not exists schema_migrations (
  version integer primary key check (version > 0),
  name text not null,
  sha256 text not null check (sha256 ~ '^[0-9a-f]{64}$'),
  applied_at timestamptz not null
)
"""


@dataclass(frozen=True, slots=True)
class MigrationFile:
    """One migration file on disk."""

    version: int
    name: str
    sha256: str
    sql: bytes


def discover(directory: Path) -> list[MigrationFile]:
    """Read and check the migration files in ``directory``, in version order."""
    files: list[MigrationFile] = []
    for path in sorted(directory.glob("*.sql")):
        match = _FILE_NAME.match(path.name)
        if match is None:
            raise MigrationError(f"badly named migration file: {path.name}")
        sql = path.read_bytes()
        files.append(
            MigrationFile(
                version=int(match.group(1)),
                name=match.group(2),
                sha256=hashlib.sha256(sql).hexdigest(),
                sql=sql,
            )
        )
    for expected, migration in enumerate(files, start=1):
        if migration.version != expected:
            raise MigrationError(
                f"migration numbers must run 1, 2, 3 ... without gaps; found {migration.version}"
                f" where {expected} was expected"
            )
    return files


def _check_login(conn: Connection[TupleRow]) -> None:
    row = conn.execute("select rolsuper from pg_roles where rolname = current_user").fetchone()
    if row is None or row[0]:
        raise MigrationError("run migrations as giving_owner, not as a superuser")


LOCK_TIMEOUT = "60s"
"""How long one migration waits for a table another session holds (CONFIRM-2 X9: a backup
login that lifted its own time limits and held a lock stalled ``migrate`` without end)."""


def migrate(
    conninfo: str,
    clock: Clock,
    directory: Path = MIGRATIONS_DIR,
    *,
    lock_timeout: str = LOCK_TIMEOUT,
) -> list[int]:
    """Apply every pending migration in ``directory`` to the database at ``conninfo``.

    ``conninfo`` is the ``giving_owner`` login. Returns the versions applied by this call
    (empty when the database was already up to date).
    """
    files = discover(directory)
    applied_now: list[int] = []
    with Connection.connect(conninfo, autocommit=True) as conn:
        _check_login(conn)
        conn.execute("select pg_advisory_lock(%s)", (_LOCK_KEY,))
        try:
            conn.execute(_BOOTSTRAP)
            recorded = conn.execute(
                "select version, name, sha256 from schema_migrations order by version"
            ).fetchall()
            by_version = {m.version: m for m in files}
            for version, name, digest in recorded:
                on_disk = by_version.get(version)
                if on_disk is None:
                    raise MigrationError(
                        f"the database has migration {version:04d}_{name} but the files do not"
                    )
                if on_disk.sha256 != digest:
                    raise MigrationError(
                        f"migration {version:04d}_{name} was edited after it was applied"
                    )
            done = {row[0] for row in recorded}
            for migration in files:
                if migration.version in done:
                    continue
                try:
                    with conn.transaction():
                        conn.execute(
                            sql.SQL("set local lock_timeout = {}").format(sql.Literal(lock_timeout))
                        )
                        conn.execute(migration.sql)
                        conn.execute(
                            "insert into schema_migrations (version, name, sha256, applied_at)"
                            " values (%s, %s, %s, %s)",
                            (migration.version, migration.name, migration.sha256, clock.now()),
                        )
                except psycopg.errors.LockNotAvailable as exc:
                    raise MigrationError(
                        f"migration {migration.version:04d}_{migration.name} waited {lock_timeout}"
                        " for a table another session holds (a backup still running?) and was"
                        " rolled back; nothing changed: stop that session and run it again"
                    ) from exc
                except psycopg.Error as exc:
                    raise MigrationError(
                        f"migration {migration.version:04d}_{migration.name} failed and was"
                        f" rolled back: {exc}"
                    ) from exc
                applied_now.append(migration.version)
        finally:
            conn.execute("select pg_advisory_unlock(%s)", (_LOCK_KEY,))
    return applied_now
