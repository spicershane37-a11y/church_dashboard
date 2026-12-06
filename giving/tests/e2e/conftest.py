# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fixtures for the end-to-end tests: ``world`` is one ready church on the web app and the
job runner (``tests/e2e/support.py``).

The marker ``long`` names the simulations that move the clock day by day for weeks or months.
They run in ``scripts/check.sh`` like every other test (the marker only lets a person pick or
leave them out by hand: ``pytest -m "not long"``)."""

from __future__ import annotations

import time
from collections.abc import Iterator

import pytest

from giving.db.pool import Pool
from tests.e2e.support import World, make_world
from tests.fixtures.real_stack import RealStack


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers", "long: a simulation over weeks or months (still run by scripts/check.sh)"
    )


@pytest.fixture
def world(real_stack: RealStack) -> World:
    return make_world(real_stack)


@pytest.fixture(autouse=True)
def pool_settled(app_pool: Pool) -> Iterator[None]:
    """After each test, wait (at most two seconds) until the session's pool has every
    connection back. psycopg's pool takes a returned connection back in a worker thread, so
    for a moment after a test a connection still counts as in use; a later test that counts
    the pool's connections in use (``tests/integration/checkout/test_checkout_flows.py::
    test_the_return_page_holds_no_connection_while_the_processor_is_asked``) then fails
    depending on which test ran just before it (seen once in a full run)."""
    yield
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        stats = app_pool.get_stats()
        if stats["pool_size"] == stats["pool_available"]:
            return
        time.sleep(0.01)
