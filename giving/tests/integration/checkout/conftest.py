# SPDX-License-Identifier: AGPL-3.0-or-later
"""Checkout on the real packages exactly as ``tests/fixtures/real_stack.py`` wires them
(``support`` module docstring). ``pure_giving`` is the same world: until the integration it
was the untouched stack beside one with interim neighbour members, and the tests written
against it are kept as they are."""

from __future__ import annotations

import pytest

from tests.fixtures.real_stack import RealStack
from tests.integration.checkout.support import Giving, giving_for


@pytest.fixture
def giving(real_stack: RealStack) -> Giving:
    return giving_for(real_stack)


@pytest.fixture
def pure_giving(real_stack: RealStack) -> Giving:
    return giving_for(real_stack)
