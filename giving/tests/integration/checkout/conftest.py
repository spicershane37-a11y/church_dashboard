# SPDX-License-Identifier: AGPL-3.0-or-later
"""Checkout on the real packages: ``giving`` with the interim neighbour members, ``pure_giving``
on the untouched stack (``support`` module docstring)."""

from __future__ import annotations

import pytest

from tests.fixtures.real_stack import RealStack
from tests.integration.checkout.support import Giving, giving_for, interim_neighbours


@pytest.fixture
def giving(real_stack: RealStack, monkeypatch: pytest.MonkeyPatch) -> Giving:
    interim_neighbours(monkeypatch)
    return giving_for(real_stack)


@pytest.fixture
def pure_giving(real_stack: RealStack) -> Giving:
    return giving_for(real_stack)
