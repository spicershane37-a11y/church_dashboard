# SPDX-License-Identifier: AGPL-3.0-or-later
"""Counting the connections the program has checked out of a pool, exactly (R5 tests).

psycopg's pool takes a returned connection back **in a worker thread** (it resets it
first), so ``pool_size - pool_available`` still counts a connection as in use for a moment
after the code returned it: a test that read those statistics just after an earlier test
or request could see one too many (the flaky checkout test, i2-e2e note section 6). This
counts instead at the two calls the program makes, ``getconn`` (inside
``pool.connection()``, when a transaction is about to begin) and ``putconn`` (once it has
committed or rolled back), on the program's own thread: no lag, no waiting, and a
connection still held is never missed.
"""

from __future__ import annotations

from typing import Any

import pytest

from giving.db.pool import Pool


class CheckedOut:
    """How many connections are checked out of ``pool`` right now (``count``), from when
    this was made: connections already out before are not counted."""

    def __init__(self, pool: Pool, monkeypatch: pytest.MonkeyPatch) -> None:
        self.count = 0
        getconn, putconn = pool.getconn, pool.putconn

        def counted_get(*args: Any, **kwargs: Any) -> Any:
            conn = getconn(*args, **kwargs)
            self.count += 1
            return conn

        def counted_put(*args: Any, **kwargs: Any) -> Any:
            self.count -= 1
            return putconn(*args, **kwargs)

        monkeypatch.setattr(pool, "getconn", counted_get)
        monkeypatch.setattr(pool, "putconn", counted_put)
