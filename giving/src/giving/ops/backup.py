# SPDX-License-Identifier: AGPL-3.0-or-later
"""Backups that hold every row, and restores that never touch a live system (hardening fix
B, item 1; R4 findings 1 and 2, R2 F4).

Every church table has ``FORCE ROW LEVEL SECURITY`` (S1), which binds even the tables'
owner. So ``pg_dump`` as ``giving_owner`` either stops at the first church table or, with
``--enable-row-security``, writes a dump with **no church rows** and exits 0. This module
never trusts an exit code alone:

``backup(url, dest, tools)``
    Logs in with the backup login (``giving_backup``: SELECT and BYPASSRLS, nothing else;
    ``db.bootstrap``) or a superuser, and refuses any login that row-level security binds.
    In one read-only snapshot it counts every table's rows, runs ``pg_dump --snapshot`` of
    that same snapshot into ``<dest>.partial`` (created ``0600``), reads the dump back with
    ``pg_restore`` and counts each table's rows in it. Only when every table is there with
    exactly the source's count is the file renamed to ``dest``. Otherwise the partial file
    is deleted and ``BackupFailed`` names the tables that differ (names only, never a row).

``restore(admin_url, dump, name, tools)``
    Restores into a **new** database ``name`` on the server of ``admin_url`` (a superuser
    login: a FORCE-RLS table can be filled only by a role that bypasses row security). It
    refuses a name that exists, makes any of the three roles that are missing with no login
    and no password (``db.bootstrap.restore_roles``) and changes no role that exists, so a
    restore on the live server never resets a live password. After ``pg_restore
    --exit-on-error --single-transaction`` it compares every table's row count with the
    dump's; on any failure the new database is dropped.

``restore_check(...)``
    ``restore`` into a scratch database, then, acting as ``giving_app`` under the same
    row-level security as the program (``db.bootstrap.acting_as_app``): the migrations match
    the program's, the master keys are this database's (``vault.keycheck``), every church's
    audit chain verifies, and every sealed value of every church opens with the master keys,
    except the processor keys: only the processor package opens those, each opening audited
    (S7), so here they are proved only by their church's data keys opening.
    Then the scratch database is dropped (unless ``keep``). This is the weekly restore test
    of ``docs/self-host/backup-restore.md``, as one command for a timer.

A backup holds sealed values (names, emails, processor keys, authenticator secrets) that
open only with the master keys, which are never in it. Keep the keys apart from the backups.
"""

from __future__ import annotations

import os
import re
import secrets
import shutil

# Only pg_dump and pg_restore are run, from a fixed path, with an argv list and no shell.
import subprocess  # nosec B404
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Final

from psycopg import Connection, errors, sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg_pool import ConnectionPool

from giving.audit.verify import verify_chain
from giving.contracts.vault import Sealed, SealPurpose, bind
from giving.core.errors import ConfigError, GivingError
from giving.db.bootstrap import (
    acting_as_app,
    create_database,
    database_exists,
    drop_database,
    harden_database,
    restore_roles,
)
from giving.db.pool import assert_safe_role
from giving.db.tx import service_tx, tenant_tx
from giving.integrity import manifest
from giving.ops import repository as repo
from giving.ops.health import migrations_match
from giving.vault.keycheck import WrongMasterKey, check_master_keys
from giving.vault.rotation import SEALED_COLUMNS
from giving.vault.sealing import open_sealed

if TYPE_CHECKING:
    from giving.core.clock import Clock
    from giving.core.ids import TenantId
    from giving.db.pool import Conn, Pool
    from giving.vault.local import LocalKeyVault

type TableCounts = dict[str, int]

SEAL_PURPOSES: Final[dict[tuple[str, str], SealPurpose | None]] = {
    ("provider_accounts", "key_sealed"): None,  # never opened outside providers/ (S7)
    ("provider_accounts", "webhook_secret_sealed"): SealPurpose.PROVIDER_WEBHOOK_SIGNING_KEY,
    ("givers", "identity_sealed"): SealPurpose.GIVER_IDENTITY,
    ("payment_methods", "bank_name_sealed"): SealPurpose.BANK_NAME,
    ("authorizations", "text_sealed"): SealPurpose.AUTHORIZATION_TEXT,
    ("users", "identity_sealed"): SealPurpose.USER_IDENTITY,
    ("users", "totp_secret_sealed"): SealPurpose.USER_TOTP_SEED,
    ("audit_log", "reason_sealed"): SealPurpose.AUDIT_REASON_NOTE,
    ("outbox_emails", "recipient_sealed"): SealPurpose.OUTBOX_RECIPIENT,
    ("outbox_emails", "params_sealed"): SealPurpose.OUTBOX_PARAMS,
    ("statements", "content_sealed"): SealPurpose.STATEMENT_CONTENT,
    ("payout_lines", "ack_note_sealed"): SealPurpose.AUDIT_REASON_NOTE,
    ("payout_status_changes", "ack_note_sealed"): SealPurpose.AUDIT_REASON_NOTE,
}
"""What each sealed column holds (its seal purpose; ``None``: not opened here); a test keeps
it equal to ``vault.rotation.SEALED_COLUMNS``."""

_COPY = re.compile(rb"^COPY ([^ (]+)")


class BackupRefused(GivingError):  # noqa: N818 - reads as a sentence
    """The request is unsafe or impossible as given; nothing was written or changed."""


class BackupFailed(GivingError):  # noqa: N818 - reads as a sentence
    """The dump or restore did not complete or did not hold every row; what it wrote was
    removed. The message names tables and counts, never a row."""


@dataclass(frozen=True, slots=True)
class PgTools:
    """Where ``pg_dump`` and ``pg_restore`` are (``GIVING_PG_BIN``, else the ``PATH``)."""

    pg_dump: str
    pg_restore: str

    @classmethod
    def find(cls, folder: str | None) -> PgTools:
        found: list[str] = []
        for name in ("pg_dump", "pg_restore"):
            path = os.path.join(folder, name) if folder else shutil.which(name)
            if not path or not os.access(path, os.X_OK):
                raise ConfigError(
                    f"{name} was not found: install the PostgreSQL 16 client programs or set"
                    " GIVING_PG_BIN to their folder"
                )
            found.append(path)
        return cls(pg_dump=found[0], pg_restore=found[1])


def _login(url: str) -> tuple[str, dict[str, str]]:
    """``url`` without its password (for a command line anyone on the machine can read),
    and an environment for the child process carrying the password and nothing of ours."""
    params = {k: str(v) for k, v in conninfo_to_dict(url).items() if v is not None}
    password = params.pop("password", None)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIVING_", "PG"))}
    if password is not None:
        env["PGPASSWORD"] = password
    return make_conninfo(**params), env


def _run(argv: list[str], env: dict[str, str], what: str) -> None:
    result = subprocess.run(argv, env=env, capture_output=True, check=False)  # noqa: S603  # nosec B603
    if result.returncode != 0:
        # Only the first line that says "error": a later line can quote a row.
        lines = result.stderr.decode("utf-8", "replace").splitlines()
        first = next((line for line in lines if "error" in line.lower()), "no message")
        raise BackupFailed(f"{what} stopped (exit {result.returncode}): {first[:200]}")


def table_counts(conn: Conn) -> TableCounts:
    """Every ordinary table outside the system schemas and its row count, as this login
    sees it (``schema.table``)."""
    names = conn.execute(
        "select n.nspname, c.relname from pg_class c join pg_namespace n on n.oid = c.relnamespace"
        " where c.relkind = 'r' and n.nspname not in ('pg_catalog', 'information_schema')"
        " and n.nspname not like 'pg\\_%' order by 1, 2"
    ).fetchall()
    counts: TableCounts = {}
    for schema, table in names:
        try:
            row = conn.execute(
                sql.SQL("select count(*) from {}.{}").format(
                    sql.Identifier(schema), sql.Identifier(table)
                )
            ).fetchone()
        except errors.InsufficientPrivilege:
            # CONFIRM-2 X11: a plain refusal, never a traceback; no backup is written.
            raise BackupRefused(
                f"this login may not read the table {schema}.{table}, so a backup would not"
                " hold it: grant the backup login read access to it, or remove the table"
            ) from None
        counts[f"{schema}.{table}"] = int(row[0]) if row else 0
    return counts


def dump_counts(tools: PgTools, dump: Path) -> TableCounts:
    """Each table's row count in a custom-format dump, read back with ``pg_restore``: the
    lines of its ``COPY`` block (text format writes one line per row)."""
    if not dump.is_file():
        raise BackupRefused("there is no backup file at that path")
    argv = [tools.pg_restore, "--data-only", "--file=-", str(dump)]
    counts: TableCounts = {}
    current: str | None = None
    with subprocess.Popen(  # noqa: S603  # nosec B603
        argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
    ) as proc:
        for raw in proc.stdout or ():
            if current is None:
                match = _COPY.match(raw)
                if match:
                    current = match.group(1).decode("utf-8").replace('"', "")
                    counts[current] = 0
            elif raw.rstrip(b"\r\n") == b"\\.":
                current = None
            else:
                counts[current] += 1
        code = proc.wait()
    if code != 0 or current is not None:
        raise BackupFailed("the backup file could not be read back in full")
    return counts


def _differences(want: TableCounts, got: TableCounts) -> list[str]:
    return [
        f"{name}: {want.get(name, 'missing')} expected, {got.get(name, 'missing')} found"
        for name in sorted(set(want) | set(got))
        if want.get(name) != got.get(name)
    ]


def backup(url: str, dest: Path, tools: PgTools) -> TableCounts:
    """Write a complete, checked backup to ``dest`` (module docstring); every table's count."""
    if dest.exists():
        raise BackupRefused("that backup file already exists: choose a new name")
    if not dest.parent.is_dir():
        raise BackupRefused("the folder for the backup does not exist")
    partial = dest.with_name(dest.name + ".partial")
    with Connection.connect(url, autocommit=True) as conn:
        row = conn.execute(
            "select rolsuper or rolbypassrls from pg_roles where rolname = current_user"
        ).fetchone()
        if not row or not row[0]:
            raise BackupRefused(
                "this login is bound by row-level security, so its dump would hold no church"
                " rows: use the giving_backup login (GIVING_BACKUP_DATABASE_URL) or a superuser"
            )
        conn.execute("begin transaction isolation level repeatable read, read only")
        snapshot = conn.execute("select pg_export_snapshot()").fetchone()
        source = table_counts(conn)
        partial.unlink(missing_ok=True)
        os.close(os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        try:
            dbname, env = _login(url)
            _run(
                [tools.pg_dump, "--format=custom", f"--file={partial}", "--no-password",
                 f"--snapshot={snapshot[0] if snapshot else ''}", f"--dbname={dbname}"],
                env,
                "pg_dump",
            )  # fmt: skip
            conn.execute("commit")
            differ = _differences(source, dump_counts(tools, partial))
            if differ:
                raise BackupFailed("the backup does not hold every row: " + "; ".join(differ))
        except BaseException:
            partial.unlink(missing_ok=True)
            raise
    os.replace(partial, dest)
    return source


def restore(admin_url: str, dump: Path, name: str, tools: PgTools) -> TableCounts:
    """Restore ``dump`` into the new database ``name`` (module docstring); its counts."""
    expected = dump_counts(tools, dump)
    staging = staging_name(name)
    with Connection.connect(admin_url, autocommit=True) as admin:
        if database_exists(admin, name):
            raise BackupRefused(
                "a database of that name already exists: a restore goes only into a new one"
            )
        # CONFIRM N13: a restore is made under a name of its own and renamed only once
        # complete and checked. One killed part-way left that name behind: removed here.
        drop_database(admin, staging)
        restore_roles(admin)
        create_database(admin, staging)
    db_url = make_conninfo(admin_url, dbname=staging)
    try:
        with Connection.connect(db_url, autocommit=True) as conn:
            harden_database(conn)
        login, env = _login(db_url)
        _run(
            [tools.pg_restore, "--exit-on-error", "--single-transaction", "--no-password",
             f"--dbname={login}", str(dump)],
            env,
            "pg_restore",
        )  # fmt: skip
        with Connection.connect(db_url, autocommit=True) as conn:
            got = table_counts(conn)
        differ = _differences(expected, got)
        if differ:
            raise BackupFailed("the restored copy does not hold every row: " + "; ".join(differ))
        with Connection.connect(admin_url, autocommit=True) as admin:
            admin.execute(
                sql.SQL("alter database {} rename to {}").format(
                    sql.Identifier(staging), sql.Identifier(name)
                )
            )
    except BaseException:
        with Connection.connect(admin_url, autocommit=True) as admin:
            drop_database(admin, staging)
        raise
    return got


STAGING_SUFFIX = "_restoring"


def staging_name(name: str) -> str:
    """The name a restore into ``name`` is made under until it is complete (a database name
    holds at most 63 characters, so a long name is cut to fit)."""
    return name[: 63 - len(STAGING_SUFFIX)] + STAGING_SUFFIX


@dataclass
class CheckReport:
    """What ``restore_check`` found. ``problems`` empty means the backup is good."""

    database: str
    tables: int = 0
    rows: int = 0
    churches: int = 0
    audit_entries: int = 0
    audit_macs_through: int = 0
    sealed_opened: int = 0
    problems: list[str] = field(default_factory=list)


def _app_pool(db_url: str) -> Pool:
    def configure(conn: Conn) -> None:
        acting_as_app(conn)
        assert_safe_role(conn)

    def reset(conn: Conn) -> None:
        conn.execute("RESET ALL")

    pool: Pool = ConnectionPool(
        db_url,
        min_size=1,
        max_size=2,
        kwargs={"autocommit": True},
        configure=configure,
        reset=reset,
        name="giving-restore-check",
        open=True,
    )
    return pool


def _open_all(pool: Pool, tenant_id: TenantId, vault: LocalKeyVault) -> tuple[int, int]:
    """Open every sealed value of the church; (opened, did not open)."""
    opened = failed = 0
    with tenant_tx(pool, tenant_id) as conn:
        for table, column in SEALED_COLUMNS:
            purpose = SEAL_PURPOSES[(table, column)]
            if purpose is None:
                continue
            key = "seq" if table == "audit_log" else "id"
            rows = conn.execute(
                sql.SQL("select {k}, {c} from {t} where {c} is not null").format(
                    k=sql.Identifier(key), c=sql.Identifier(column), t=sql.Identifier(table)
                )
            ).fetchall()
            for row_key, value in rows:
                try:
                    open_sealed(Sealed.decode(bytes(value)), tenant_id=tenant_id,
                                purpose=purpose, vault=vault, conn=conn,
                                bind=bind(table, column, row_key))  # fmt: skip
                    opened += 1
                except GivingError:  # SealedValueDoesNotOpen, or bytes that are not sealed
                    failed += 1
    return opened, failed


def restore_check(
    admin_url: str,
    dump: Path,
    tools: PgTools,
    *,
    vault: LocalKeyVault,
    clock: Clock,
    keep: bool = False,
) -> CheckReport:
    """Restore into a scratch database and check it (module docstring)."""
    name = f"giving_restore_check_{secrets.token_hex(4)}"
    counts = restore(admin_url, dump, name, tools)
    report = CheckReport(database=name, tables=len(counts), rows=sum(counts.values()))
    try:
        pool = _app_pool(make_conninfo(admin_url, dbname=name))
        try:
            _check_copy(pool, vault, clock, report)
        finally:
            pool.close()
    finally:
        if not keep:
            with Connection.connect(admin_url, autocommit=True) as admin:
                drop_database(admin, name)
    return report


def _check_copy(pool: Pool, vault: LocalKeyVault, clock: Clock, report: CheckReport) -> None:
    with service_tx(pool) as conn:
        if not migrations_match(repo.applied_migrations(conn)):
            report.problems.append("migrations: not the program's (run migrate on the copy)")
        churches = [r[0] for r in conn.execute("select id from tenants order by slug")]
    report.churches = len(churches)
    try:
        check_master_keys(pool, vault, churches, at=clock.now())
    except WrongMasterKey as exc:
        report.problems.append(f"master keys: {exc}")
        return
    for tenant_id in churches:
        with tenant_tx(pool, tenant_id) as conn:
            # With the vault: every keyed MAC as well (fix A item 7), so a restored copy whose
            # record was rebuilt, cut or given wrong MACs is reported (join of fixes A and B).
            result = verify_chain(conn, tenant_id=tenant_id, vault=vault)
            # And the church's signed manifest (fix-integrity-2 item 5): the copy's protected
            # state is what the program signed.
            try:
                manifest.verify(conn, tenant_id, vault=vault)
            except manifest.Broken as broken:
                parts = ", ".join(broken.parts[:5])
                report.problems.append(f"church {tenant_id}: signed list does not match ({parts})")
        report.audit_entries += result.checked
        report.audit_macs_through += result.sealed_through or 0
        if not result.ok:
            problem = "" if result.problem is None else f" ({result.problem.value})"
            report.problems.append(
                f"church {tenant_id}: audit chain broken at {result.bad_seq}{problem}"
            )
        opened, failed = _open_all(pool, tenant_id, vault)
        report.sealed_opened += opened
        if failed:
            report.problems.append(f"church {tenant_id}: {failed} sealed values did not open")


__all__ = [
    "BackupFailed",
    "BackupRefused",
    "CheckReport",
    "PgTools",
    "backup",
    "dump_counts",
    "restore",
    "restore_check",
    "table_counts",
]
