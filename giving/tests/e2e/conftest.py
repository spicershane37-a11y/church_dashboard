# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fixtures for the end-to-end tests: ``world`` is one ready church on the web app and the
job runner (``tests/e2e/support.py``).

The marker ``long`` names the simulations that move the clock day by day for weeks or months.
They run in ``scripts/check.sh`` like every other test (the marker only lets a person pick or
leave them out by hand: ``pytest -m "not long"``)."""

from __future__ import annotations

import pytest

from tests.e2e.support import World, make_world
from tests.fixtures.real_stack import RealStack


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers", "long: a simulation over weeks or months (still run by scripts/check.sh)"
    )


@pytest.fixture
def world(real_stack: RealStack) -> World:
    return make_world(real_stack)
