# SPDX-License-Identifier: AGPL-3.0-or-later
"""The two ways package code may use the database (BUILD.md 4.2).

``tenant_tx(pool, tenant_id)``
    One transaction in which ``app.tenant_id`` is the church's id and ``app.scope`` is
    ``tenant``. Row-level security then shows and accepts only that church's rows in every
    church table. The global tables (``tenants``, ``service_switches``,
    ``schema_migrations``) show nothing. The only way package code touches church data.

``service_tx(pool)``
    One transaction in which ``app.scope`` is ``service`` and no church is set. Only the
    global tables are visible. Every church table shows nothing and refuses writes, because
    their policies need ``app.tenant_id``.

Both use ``set_config(name, value, true)``: the setting lasts only until the transaction ends
(commit or rollback), so a pooled connection carries nothing over to its next user. If the
block raises, the transaction is rolled back and the error propagates.

The database enforces all of this; these functions are the only code that sets the values.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from giving.core.ids import TenantId
from giving.db.pool import Conn, Pool

_SET_TENANT = (
    "select set_config('app.tenant_id', %s, true), set_config('app.scope', 'tenant', true)"
)
_SET_SERVICE = (
    "select set_config('app.tenant_id', '', true), set_config('app.scope', 'service', true)"
)


@contextmanager
def tenant_tx(pool: Pool, tenant_id: TenantId) -> Iterator[Conn]:
    """A transaction that can see and change only church ``tenant_id``'s rows."""
    with pool.connection() as conn, conn.transaction():
        conn.execute(_SET_TENANT, (str(tenant_id),))
        yield conn


@contextmanager
def service_tx(pool: Pool) -> Iterator[Conn]:
    """A transaction for the global tables only. It cannot see any church's rows."""
    with pool.connection() as conn, conn.transaction():
        conn.execute(_SET_SERVICE)
        yield conn
