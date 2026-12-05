# SPDX-License-Identifier: AGPL-3.0-or-later
"""The connection pool for the running program, which logs in as ``giving_app``.

Every new connection is checked before use. The pool refuses, with ``UnsafeDatabaseRole``, a
login that could get round row-level security or change its own powers (decision D33):

* a superuser, or a role with BYPASSRLS, CREATEROLE or CREATEDB;
* a role that owns anything in the database (a table, view, sequence, function or schema):
  an owner can switch row security off;
* a role that is a member of any other role, for example ``giving_owner``: ``NOINHERIT``
  does not stop a member from switching to the owner's role (review M1);
* a role with stored per-role settings, which could, for example, switch row security off
  for every session (review L2).

This is the code half of rule S1; the database half is ``FORCE ROW LEVEL SECURITY`` in
migration 0001.

**Sizing (R5, decision 15).** A web request that shows something (a steward's look-up, the
log screen, an export, totals, a deposit) holds its own ``tenant_tx`` **and** takes a second
connection to commit the read's audit entry first (``authz.readlog``); a job holds a lock
connection beside each transaction. So size the pool at ``pool_size_for(requests, jobs)``:
two connections per request handled at once, two per job worker, never fewer than
``MIN_POOL_SIZE``. A smaller pool lets requests that hold every connection wait for their own
second one until the pool times out, showing nothing. (``make_pool`` itself accepts any size:
the separation tests use a pool of exactly one connection to prove a reused connection keeps
nothing.)

Connections are in autocommit mode so that ``tenant_tx`` and ``service_tx`` control the
transaction themselves. When a connection goes back to the pool its session settings are
reset (``RESET ALL``) and any session-level advisory lock is released, so nothing a
transaction set or took can reach the next user.
"""

from __future__ import annotations

from typing import Final

from psycopg import Connection
from psycopg.rows import TupleRow
from psycopg_pool import ConnectionPool

from giving.core.errors import ConfigError, UnsafeDatabaseRole

type Conn = Connection[TupleRow]
type Pool = ConnectionPool[Conn]

_ROLE_CHECK = """
select r.rolsuper, r.rolbypassrls, r.rolcreaterole or r.rolcreatedb,
       exists (select 1 from pg_class c where c.relowner = r.oid)
         or exists (select 1 from pg_proc p where p.proowner = r.oid)
         or exists (select 1 from pg_namespace n where n.nspowner = r.oid),
       exists (select 1 from pg_auth_members m where m.member = r.oid),
       exists (select 1 from pg_db_role_setting s where s.setrole = r.oid)
from pg_roles r
where r.rolname = current_user
"""


def assert_safe_role(conn: Conn) -> None:
    """Raise ``UnsafeDatabaseRole`` unless the connection's login is bound by row security."""
    row = conn.execute(_ROLE_CHECK).fetchone()
    if row is None:  # pragma: no cover - current_user always has a pg_roles row
        raise UnsafeDatabaseRole("cannot find the current database role")
    is_super, bypasses, creates, owns, is_member, has_settings = row
    if is_super:
        raise UnsafeDatabaseRole("the database login is a superuser")
    if bypasses:
        raise UnsafeDatabaseRole("the database login has BYPASSRLS")
    if creates:
        raise UnsafeDatabaseRole("the database login may make new roles or databases")
    if owns:
        raise UnsafeDatabaseRole("the database login owns tables; use giving_app, not the owner")
    if is_member:
        raise UnsafeDatabaseRole(
            "the database login is a member of another role (such as giving_owner)"
        )
    if has_settings:
        raise UnsafeDatabaseRole("the database login has stored per-role settings")


def _reset(conn: Conn) -> None:
    conn.execute("RESET ALL")
    conn.execute("select pg_advisory_unlock_all()")


CONNECTIONS_PER_REQUEST: Final = 2
"""A request's own transaction plus the committed read log (module docstring)."""

MIN_POOL_SIZE: Final = CONNECTIONS_PER_REQUEST


def pool_size_for(requests: int, jobs: int) -> int:
    """The pool size for ``requests`` web requests and ``jobs`` job workers at once."""
    if requests < 0 or jobs < 0:
        raise ConfigError("counts of requests and jobs are not negative")
    return max(MIN_POOL_SIZE, CONNECTIONS_PER_REQUEST * (requests + jobs))


def make_pool(
    conninfo: str, *, min_size: int = 1, max_size: int = 10, name: str = "giving"
) -> Pool:
    """Open a pool of checked, autocommit connections to ``conninfo`` (the ``giving_app`` login).
    The program sizes it with ``pool_size_for`` (module docstring).

    The login is checked on a separate connection first, so an unsafe login raises
    ``UnsafeDatabaseRole`` here rather than leaving a pool that retries for ever. Each pooled
    connection is checked again as it is made. The caller closes the pool (``pool.close()``)
    when the program stops.
    """
    with Connection.connect(conninfo, autocommit=True) as first:
        assert_safe_role(first)
    pool: Pool = ConnectionPool(
        conninfo,
        min_size=min_size,
        max_size=max_size,
        kwargs={"autocommit": True},
        configure=assert_safe_role,
        reset=_reset,
        name=name,
        open=True,
    )
    return pool
