# SPDX-License-Identifier: AGPL-3.0-or-later
"""The checkout world: one church and the fakes of every package checkout calls."""

from __future__ import annotations

import pytest

from tests.conftest import EPOCH
from tests.unit.checkout.fakes import World


@pytest.fixture
def world() -> World:
    return World(EPOCH)
