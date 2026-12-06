# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fixtures for the R3 threat walk-through (``docs/build-notes/hardening/R3-threat-walk.md``).

``site`` is one ready church on the web app and the real stack (``tests/web/support.py``);
``officer`` is its first officer, signed in with a fresh code. Files named ``defect_*.py``
here show a real defect and are not collected (``pytest tests/hardening_r3/defect_x.py`` runs
one by hand); ``test_*.py`` hold attacks that were tried and held."""

from __future__ import annotations

import pytest

from tests.fixtures.real_stack import RealStack
from tests.web.support import Site, make_site


@pytest.fixture
def site(real_stack: RealStack) -> Site:
    return make_site(real_stack)


@pytest.fixture
def officer(site: Site) -> Site:
    site.sign_in_officer()
    site.step_up()
    return site


def officer_alerts(site: Site) -> int:
    ((count,),) = site.rows(
        "select count(*) from outbox_emails"
        " where kind in ('officer_alert', 'operator_access_notice')"
    )
    return int(count)
