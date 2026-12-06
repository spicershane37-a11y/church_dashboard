# SPDX-License-Identifier: AGPL-3.0-or-later
"""Creating the two database roles and an empty database (run once, by an administrator).

Migration 0001 assumes two roles exist (decision D9):

``giving_owner``  owns every table and function; used only to run migrations.
``giving_app``    the running program. Owns nothing, is not a superuser, has no BYPASSRLS,
                  cannot create roles or databases. Row-level security binds it.

Neither role inherits from the other. These functions need a superuser (or a role with
CREATEROLE and CREATEDB) connection in autocommit mode. The test suite uses them, and so
does the operator's command line.

A third role is for backups only (hardening fix B, item 1):

``giving_backup`` reads every row of every table and nothing else: ``SELECT`` and
                  ``BYPASSRLS``, so ``pg_dump`` sees every church's rows through the
                  ``FORCE ROW LEVEL SECURITY`` that binds even the owner. It cannot write,
                  owns nothing, is never the program's login (``db.pool`` refuses a login
                  with BYPASSRLS) and is used only by ``python -m giving backup``. Anyone
                  holding its password can read the whole database (sealed values stay
                  sealed without the master keys): guard it like the owner's.

``restore_roles`` makes whichever of the three roles a restore needs and is missing, **with
no login and no password**, and never changes a role that exists: a restore never resets a
live system's passwords. ``acting_as_app`` lets an administrator's connection to a restored
copy act as ``giving_app`` (``SET SESSION AUTHORIZATION``), so the restore check reads that
copy under the same row-level security as the program, without knowing the app's password.
"""

from __future__ import annotations

import re
from typing import LiteralString

from psycopg import sql

from giving.core.errors import DatabaseError
from giving.db.pool import Conn

OWNER_ROLE = "giving_owner"
APP_ROLE = "giving_app"
BACKUP_ROLE = "giving_backup"

_DATABASE_NAME = re.compile(r"^[a-z][a-z0-9_]{0,62}$")


def ensure_roles(admin: Conn, *, owner_password: str, app_password: str) -> None:
    """Create the two roles if missing, and (re)set their attributes and passwords."""
    for role, password in ((OWNER_ROLE, owner_password), (APP_ROLE, app_password)):
        if not password:
            raise DatabaseError(f"a password is required for {role}")
        exists = admin.execute("select 1 from pg_roles where rolname = %s", (role,)).fetchone()
        if exists is None:
            admin.execute(sql.SQL("create role {}").format(sql.Identifier(role)))
        admin.execute(
            sql.SQL(
                "alter role {} with login nosuperuser nocreatedb nocreaterole noreplication"
                " nobypassrls noinherit password {}"
            ).format(sql.Identifier(role), sql.Literal(password))
        )


def ensure_backup_role(admin: Conn, *, password: str) -> None:
    """Create ``giving_backup`` if missing and (re)set its attributes and password: a login
    that may read past row-level security (BYPASSRLS) and may do nothing else."""
    if not password:
        raise DatabaseError(f"a password is required for {BACKUP_ROLE}")
    exists = admin.execute("select 1 from pg_roles where rolname = %s", (BACKUP_ROLE,)).fetchone()
    if exists is None:
        admin.execute(sql.SQL("create role {}").format(sql.Identifier(BACKUP_ROLE)))
    admin.execute(
        sql.SQL(
            "alter role {} with login nosuperuser nocreatedb nocreaterole noreplication"
            " bypassrls noinherit connection limit {} password {}"
        ).format(
            sql.Identifier(BACKUP_ROLE),
            sql.Literal(BACKUP_CONNECTIONS),
            sql.Literal(password),
        )
    )
    for setting, value in BACKUP_SETTINGS:
        admin.execute(
            sql.SQL("alter role {} set {} = {}").format(
                sql.Identifier(BACKUP_ROLE), sql.Identifier(setting), sql.Literal(value)
            )
        )


BACKUP_CONNECTIONS = 2
"""How many connections the backup login may hold at once (``pg_dump`` uses one)."""

BACKUP_SETTINGS: tuple[tuple[str, str], ...] = (
    ("default_transaction_read_only", "on"),
    ("lock_timeout", "5s"),
    ("idle_in_transaction_session_timeout", "10min"),
    ("statement_timeout", "2h"),
)
"""The backup login's own settings (CONFIRM N7): read only by default, never waiting long for
a lock, never holding a transaction open while idle. (``pg_dump`` sets its own statement
timeout.) Its privileges already keep it to reading: it may not take the program's advisory
locks (``harden_database``), may lock a table only in ``ACCESS SHARE`` mode (which blocks no
read or write, only a schema change), and may not lock rows."""


_BACKUP_READS: tuple[LiteralString, ...] = (
    "grant usage on schema public to giving_backup",
    "grant select on all tables in schema public to giving_backup",
    "grant select on all sequences in schema public to giving_backup",
    # Tables and sequences later migrations make (they run as giving_owner).
    "alter default privileges for role giving_owner in schema public"
    " grant select on tables to giving_backup",
    "alter default privileges for role giving_owner in schema public"
    " grant select on sequences to giving_backup",
)


def grant_backup_reads(admin_on_database: Conn) -> None:
    """Let ``giving_backup`` read every table and sequence of this database, now and after
    later migrations. Run on a superuser connection **to that database**, after migrating."""
    for statement in _BACKUP_READS:
        admin_on_database.execute(statement)


RESTORE_ROLES: tuple[tuple[str, bool], ...] = (
    (OWNER_ROLE, False),
    (APP_ROLE, False),
    (BACKUP_ROLE, True),
)
"""The roles a restored dump names, and whether each bypasses row security."""


def restore_roles(admin: Conn, roles: tuple[tuple[str, bool], ...] = RESTORE_ROLES) -> list[str]:
    """Create each of the three roles that is missing, as ``NOLOGIN`` with no password and
    the same limits as ``ensure_roles`` (a restored dump names them as owners and grantees).
    A role that exists is left exactly as it is. Returns the roles it made."""
    made: list[str] = []
    for role, bypass in roles:
        exists = admin.execute("select 1 from pg_roles where rolname = %s", (role,)).fetchone()
        if exists is not None:
            continue
        admin.execute(
            sql.SQL(
                "create role {} with nologin nosuperuser nocreatedb nocreaterole noreplication"
                " noinherit {}"
            ).format(sql.Identifier(role), sql.SQL("bypassrls" if bypass else "nobypassrls"))
        )
        made.append(role)
    return made


def acting_as_app(admin_on_database: Conn) -> None:
    """Make this superuser connection act as ``giving_app`` for the rest of its life: from
    here on row-level security binds it exactly as it binds the program."""
    admin_on_database.execute(
        sql.SQL("set session authorization {}").format(sql.Identifier(APP_ROLE))
    )


def database_exists(admin: Conn, name: str) -> bool:
    found = admin.execute("select 1 from pg_database where datname = %s", (name,)).fetchone()
    return found is not None


def create_database(admin: Conn, name: str) -> None:
    """Create an empty database owned by ``giving_owner``. Then run ``harden_database`` on
    it, then migration 0001."""
    if not _DATABASE_NAME.match(name):
        raise DatabaseError("database names are lower-case letters, digits and underscores")
    admin.execute(
        sql.SQL("create database {} owner {} encoding 'UTF8' template template0").format(
            sql.Identifier(name), sql.Identifier(OWNER_ROLE)
        )
    )


# Large objects live outside every table, so row-level security cannot bind them. Nothing in
# this program uses them; PUBLIC (and so giving_app) may not create them (review L3).
_HARDENING: tuple[LiteralString, ...] = (
    "revoke execute on function lo_create(oid) from public",
    "revoke execute on function lo_creat(integer) from public",
    "revoke execute on function lo_import(text) from public",
    "revoke execute on function lo_import(text, oid) from public",
    "revoke execute on function lo_from_bytea(oid, bytea) from public",
)


_LOCK_FUNCTIONS: tuple[str, ...] = (
    "pg_advisory_lock", "pg_advisory_lock_shared", "pg_try_advisory_lock",
    "pg_try_advisory_lock_shared", "pg_advisory_unlock", "pg_advisory_unlock_shared",
    "pg_advisory_xact_lock", "pg_advisory_xact_lock_shared", "pg_try_advisory_xact_lock",
    "pg_try_advisory_xact_lock_shared",
)  # fmt: skip
_ADVISORY_LOCKS: tuple[str, ...] = (
    *(f"{name}({args})" for name in _LOCK_FUNCTIONS for args in ("bigint", "integer, integer")),
    "pg_advisory_unlock_all()",
)
"""Every advisory-lock function. The program's locks have fixed, published names
(``contracts.scheduler``): any login that may take them can stop a job for every church or
freeze one church's record (CONFIRM N7). Only the program's and the owner's logins may."""


def harden_database(admin_on_database: Conn) -> None:
    """Revoke what PostgreSQL grants PUBLIC by default and this program never needs.

    Run once per database, after ``create_database``, on a superuser connection **to that
    database** (the large-object and lock functions are per database); ``setup-database``
    runs it again on every run, so an existing database gets each new rule. The two roles
    must exist (``ensure_roles``).

    The advisory-lock functions are revoked from PUBLIC and granted to ``giving_app`` and
    ``giving_owner`` only: the backup login, or any other login, cannot take the program's
    locks (CONFIRM N7).
    """
    for statement in _HARDENING:
        admin_on_database.execute(statement)
    for function in _ADVISORY_LOCKS:
        admin_on_database.execute(
            sql.SQL("revoke execute on function {} from public").format(sql.SQL(function))
        )
        admin_on_database.execute(
            sql.SQL("grant execute on function {} to {}, {}").format(
                sql.SQL(function), sql.Identifier(APP_ROLE), sql.Identifier(OWNER_ROLE)
            )
        )


def drop_database(admin: Conn, name: str) -> None:
    """Drop a database, disconnecting anyone still using it. For tests and scratch copies."""
    if not _DATABASE_NAME.match(name):
        raise DatabaseError("database names are lower-case letters, digits and underscores")
    admin.execute(sql.SQL("drop database if exists {} with (force)").format(sql.Identifier(name)))
