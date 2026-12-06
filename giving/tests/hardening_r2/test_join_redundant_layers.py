# SPDX-License-Identifier: AGPL-3.0-or-later
"""The two redundant-layer pairs R2 F8 named and fix A left (``fix-A.md`` item 9), each layer
tested with the other out of the way (join of fixes A and B; ``join-A-B.md``).

**The church setting of a pooled connection.** ``giving.db.tx`` sets ``app.tenant_id`` and
``app.scope`` with ``set_config(..., true)``: they end with the transaction. The pool also
runs ``RESET ALL`` on every connection it takes back (``giving.db.pool._reset``). Either alone
keeps a church's setting out of the next use of the connection:

* ``test_the_transaction_local_setting_alone_ends_with_the_transaction``: a plain connection
  with no pool (no reset), the program's own set-up statement in a transaction: gone after
  the commit, and after a rollback.
* ``test_the_pools_reset_alone_clears_a_setting_left_for_the_session``: a setting made for
  the whole session (as a defect in the program would) on a pooled connection: gone when the
  pool hands the connection out again.
* ``test_a_pooled_connection_never_carries_a_church_into_its_next_use``: the two together, as
  the program uses them.

**Whose session a token is.** ``AuthService.principal_for`` refuses a token unless the
transaction is the church's own (``_church(conn) != tenant_id``), and row security hides
another church's sessions from the program's login:

* ``test_row_security_alone_hides_another_churchs_session``: the program's login in church
  B sees none of church A's sessions, so asking for A's token there finds nothing; with the
  code's check removed (scratch copy) it still finds nothing.
* ``test_the_church_check_alone_refuses_another_churchs_session``: a connection that row
  security does not bind (the superuser's), set to church B, asking for church A's token
  named as A: the code's check refuses it.

Removal proofs (``join-A-B.md``): each test was run in a scratch copy with its own layer
removed (it failed) and with the other layer removed (it passed)."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from giving.contracts.auth import SESSION_COOKIE
from giving.db import service_tx, tenant_tx
from giving.db.pool import make_pool
from giving.db.tx import _SET_TENANT
from tests.conftest import TestDatabase
from tests.fixtures.real_stack import ready_church
from tests.web.support import Site

pytestmark = pytest.mark.db


def _setting(conn: Any) -> tuple[str, str]:
    row = conn.execute(
        "select coalesce(current_setting('app.tenant_id', true), ''),"
        " coalesce(current_setting('app.scope', true), '')"
    ).fetchone()
    return str(row[0]), str(row[1])


def test_the_transaction_local_setting_alone_ends_with_the_transaction(
    test_db: TestDatabase, site: Site
) -> None:
    tid = str(site.church.tenant_id)
    with psycopg.Connection.connect(test_db.app_url, autocommit=True) as conn:  # no pool
        with conn.transaction():
            conn.execute(_SET_TENANT, (tid,))
            assert _setting(conn) == (tid, "tenant")
        assert _setting(conn) == ("", "")
        with pytest.raises(ZeroDivisionError), conn.transaction():
            conn.execute(_SET_TENANT, (tid,))
            raise ZeroDivisionError
        assert _setting(conn) == ("", "")


def test_the_pools_reset_alone_clears_a_setting_left_for_the_session(
    test_db: TestDatabase, site: Site
) -> None:
    pool = make_pool(test_db.app_url, min_size=1, max_size=1, name="giving-reset")
    try:
        with pool.connection() as conn:
            pid = conn.execute("select pg_backend_pid()").fetchone()
            conn.execute(  # session-wide: what a defect would leave behind
                "select set_config('app.tenant_id', %s, false), set_config('app.scope',"
                " 'tenant', false)",
                (str(site.church.tenant_id),),
            )
        with pool.connection() as conn:
            assert conn.execute("select pg_backend_pid()").fetchone() == pid  # the same one
            assert _setting(conn) == ("", "")
    finally:
        pool.close()


def test_a_pooled_connection_never_carries_a_church_into_its_next_use(
    test_db: TestDatabase, site: Site
) -> None:
    pool = make_pool(test_db.app_url, min_size=1, max_size=1, name="giving-both")
    try:
        with tenant_tx(pool, site.church.tenant_id) as conn:
            assert _setting(conn)[0] == str(site.church.tenant_id)
        with pool.connection() as conn:
            assert _setting(conn) == ("", "")
            ((sessions,),) = conn.execute("select count(*) from sessions").fetchall()
            assert sessions == 0  # no church, no rows
        with service_tx(pool) as conn:
            assert _setting(conn) == ("", "service")
    finally:
        pool.close()


def _signed_in_token(site: Site) -> str:
    site.sign_in_officer()
    token = site.client.cookies.get(SESSION_COOKIE)
    assert token
    return str(token)


def test_row_security_alone_hides_another_churchs_session(site: Site) -> None:
    token = _signed_in_token(site)  # church A's officer
    other = ready_church(site.stack)  # church B
    with tenant_tx(site.stack.pool, other.tenant_id) as conn:
        # Row security: B's transaction cannot see A's sessions at all, even by naming A.
        ((visible,),) = conn.execute(
            "select count(*) from sessions where tenant_id = %s", (site.church.tenant_id,)
        ).fetchall()
        assert visible == 0
        # So asking for A's token from B finds nothing, whatever the code's own check does.
        assert site.stack.auth.principal_for(conn, site.church.tenant_id, token,
                                             at=site.now()) is None  # fmt: skip
    with tenant_tx(site.stack.pool, site.church.tenant_id) as conn:  # the token is real
        assert site.stack.auth.principal_for(conn, site.church.tenant_id, token, at=site.now())


def test_the_church_check_alone_refuses_another_churchs_session(
    test_db: TestDatabase, site: Site
) -> None:
    token = _signed_in_token(site)
    other = ready_church(site.stack)
    with psycopg.Connection.connect(test_db.admin_url) as admin, admin.transaction():
        # The superuser: row security does not bind it, so A's sessions are readable here.
        admin.execute(_SET_TENANT, (str(other.tenant_id),))
        ((visible,),) = admin.execute("select count(*) from sessions").fetchall()
        assert visible > 0
        found = site.stack.auth.principal_for(admin, site.church.tenant_id, token, at=site.now())
        assert found is None
