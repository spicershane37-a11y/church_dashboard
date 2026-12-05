# SPDX-License-Identifier: AGPL-3.0-or-later
"""The connection pool for the running program, which logs in as ``giving_app``.

Every new connection is checked before use: if the login could get round row-level
security (a superuser, a role with BYPASSRLS, or a role that owns any table or view in the
database), the pool refuses it with ``UnsafeDatabaseRole``. This is the code half of rule S1;
the database half is ``FORCE ROW LEVEL SECURITY`` in migration 0001.

Connections are in autocommit mode so that ``tenant_tx`` and ``service_tx`` control the
transaction themselves. When a connection goes back to the pool its session settings are
reset (``RESET ALL``), so nothing a transaction set can reach the next user.
"""

from __future__ import annotations

from psycopg import Connection
from psycopg.rows import TupleRow
from psycopg_pool import ConnectionPool

from giving.core.errors import UnsafeDatabaseRole

type Conn = Connection[TupleRow]
type Pool = ConnectionPool[Conn]

_ROLE_CHECK = """
select r.rolname, r.rolsuper, r.rolbypassrls,
       exists (
         select 1 from pg_class c
         where c.relowner = r.oid and c.relkind in ('r', 'p', 'v', 'm', 'f')
       ) as owns_tables
from pg_roles r
where r.rolname = current_user
"""


def assert_safe_role(conn: Conn) -> None:
    """Raise ``UnsafeDatabaseRole`` unless the connection's login is bound by row security."""
    row = conn.execute(_ROLE_CHECK).fetchone()
    if row is None:  # pragma: no cover - current_user always has a pg_roles row
        raise UnsafeDatabaseRole("cannot find the current database role")
    _name, is_super, bypasses, owns_tables = row
    if is_super:
        raise UnsafeDatabaseRole("the database login is a superuser")
    if bypasses:
        raise UnsafeDatabaseRole("the database login has BYPASSRLS")
    if owns_tables:
        raise UnsafeDatabaseRole("the database login owns tables; use giving_app, not the owner")


def _reset(conn: Conn) -> None:
    conn.execute("RESET ALL")


def make_pool(
    conninfo: str, *, min_size: int = 1, max_size: int = 10, name: str = "giving"
) -> Pool:
    """Open a pool of checked, autocommit connections to ``conninfo`` (the ``giving_app`` login).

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
