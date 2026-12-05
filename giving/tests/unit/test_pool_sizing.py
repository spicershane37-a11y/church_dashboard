# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pool sizing (``giving.db.pool``): a request that shows something takes a second connection
for its committed read log (decision 15), so the program's pool is two per request and job
(integration; R5)."""

from __future__ import annotations

import pytest

from giving.core.errors import ConfigError
from giving.db.pool import CONNECTIONS_PER_REQUEST, MIN_POOL_SIZE, pool_size_for


def test_the_pool_holds_two_connections_for_each_request_and_job() -> None:
    assert CONNECTIONS_PER_REQUEST == 2
    assert pool_size_for(8, 2) == 20
    assert pool_size_for(0, 0) == MIN_POOL_SIZE == 2
    assert pool_size_for(1, 0) == 2


def test_negative_counts_are_refused() -> None:
    for requests, jobs in ((-1, 0), (0, -1)):
        with pytest.raises(ConfigError):
            pool_size_for(requests, jobs)
