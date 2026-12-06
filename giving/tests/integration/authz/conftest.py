# SPDX-License-Identifier: AGPL-3.0-or-later
"""``books``: a church's books on the real stack (``tests/integration/authz/books.py``)."""

from __future__ import annotations

import pytest

from giving.db import tenant_tx
from tests.fixtures.factories import insert_fund, make_church
from tests.fixtures.real_stack import RealStack
from tests.integration.authz.books import Books


@pytest.fixture
def books(real_stack: RealStack) -> Books:
    clock = real_stack.clock
    tid = make_church(real_stack.pool, clock).tenant_id
    with tenant_tx(real_stack.pool, tid) as conn:
        funds = [insert_fund(conn, tid, clock), insert_fund(conn, tid, clock)]
    return Books(real_stack.pool, clock, real_stack, tid, funds)
