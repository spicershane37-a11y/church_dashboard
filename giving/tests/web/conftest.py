# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fixtures for the web app's tests: ``site`` is one ready church served by the app on the
real stack (``tests/web/support.py``)."""

from __future__ import annotations

import pytest

from tests.fixtures.real_stack import RealStack
from tests.web.support import Site, make_site


@pytest.fixture
def site(real_stack: RealStack) -> Site:
    return make_site(real_stack)
