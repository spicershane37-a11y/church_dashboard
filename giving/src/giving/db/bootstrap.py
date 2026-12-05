# SPDX-License-Identifier: AGPL-3.0-or-later
"""Creating the two database roles and an empty database (run once, by an administrator).

Migration 0001 assumes two roles exist (decision D9):

``giving_owner``  owns every table and function; used only to run migrations.
``giving_app``    the running program. Owns nothing, is not a superuser, has no BYPASSRLS,
                  cannot create roles or databases. Row-level security binds it.

Neither role inherits from the other. These functions need a superuser (or a role with
CREATEROLE and CREATEDB) connection in autocommit mode. The test suite uses them, and the
operator's command line (Phase 2) will.
"""

from __future__ import annotations

import re
from typing import LiteralString

from psycopg import sql

from giving.core.errors import DatabaseError
from giving.db.pool import Conn

OWNER_ROLE = "giving_owner"
APP_ROLE = "giving_app"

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


def harden_database(admin_on_database: Conn) -> None:
    """Revoke what PostgreSQL grants PUBLIC by default and this program never needs.

    Run once per database, after ``create_database``, on a superuser connection **to that
    database** (the large-object functions are per database).
    """
    for statement in _HARDENING:
        admin_on_database.execute(statement)


def drop_database(admin: Conn, name: str) -> None:
    """Drop a database, disconnecting anyone still using it. For tests and scratch copies."""
    if not _DATABASE_NAME.match(name):
        raise DatabaseError("database names are lower-case letters, digits and underscores")
    admin.execute(sql.SQL("drop database if exists {} with (force)").format(sql.Identifier(name)))
