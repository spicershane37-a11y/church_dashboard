# SPDX-License-Identifier: AGPL-3.0-or-later
"""Database access: the connection pool, the two transaction kinds, and the migration runner.

Package code reaches church data only through ``tenant_tx`` and the global tables only
through ``service_tx`` (BUILD.md 4.2). Nothing else may set ``app.tenant_id`` or
``app.scope``; a test fails the build if any file outside this package mentions them.
"""

from giving.db.pool import Pool, assert_safe_role, make_pool
from giving.db.tx import service_tx, tenant_tx

__all__ = ["Pool", "assert_safe_role", "make_pool", "service_tx", "tenant_tx"]
