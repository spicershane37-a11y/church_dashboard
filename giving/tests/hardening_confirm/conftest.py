# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fixtures for the confirming review of the hardening fixes
(``docs/build-notes/hardening/CONFIRM.md``).

``site`` is one ready church on the web app and the real stack (``tests/web/support.py``; its
officer has been an officer for more than a week); ``officer`` is that officer signed in with
a fresh code. Files named ``defect_*.py`` show a real defect and are **not collected** (run one
by hand: ``pytest tests/hardening_confirm/defect_x.py``); they fail while the defect stands.
``test_*.py`` hold attacks that were tried and held."""

from __future__ import annotations

import re
from collections.abc import Iterator
from uuid import UUID

import psycopg
import pytest

from tests.conftest import TestDatabase
from tests.fixtures.factories import restricted_key
from tests.fixtures.real_stack import RealStack
from tests.ops.conftest import ops
from tests.web.support import Site, make_site

__all__ = ["ops"]


@pytest.fixture
def site(real_stack: RealStack) -> Site:
    return make_site(real_stack)


@pytest.fixture
def officer(site: Site) -> Site:
    site.sign_in_officer()
    site.step_up()
    return site


@pytest.fixture
def superuser(test_db: TestDatabase) -> Iterator[psycopg.Connection[tuple[object, ...]]]:
    """The database superuser of the test database (what the operator, or anyone who has the
    server, holds), WITHOUT the master keys."""
    with psycopg.Connection.connect(test_db.admin_url, autocommit=True) as conn:
        yield conn


def propose_new_account(by: Site, n: int = 666) -> str:
    """``by`` (a signed-in officer with a fresh code) adds a restricted key of another processor
    account, its webhook secret, and asks to use it. Returns the new account's id."""
    page = by.post(
        f"{by.base}/church/processor",
        {"processor": "fake", "mode": "test", "key": restricted_key(n)},
    )
    assert page.status_code == 200, page.text
    found = re.search(r"/hooks/[0-9a-f-]+/([0-9a-f-]+)", page.text)
    assert found is not None
    account = found.group(1)
    UUID(account)
    secret = by.post(f"{by.base}/church/processor/{account}/secret", {"secret": f"whsec_FAKE{n}"})
    assert secret.status_code == 303, secret.text
    by.post(f"{by.base}/church/processor/{account}/activate")
    return account


def open_change(site: Site) -> tuple[str, str, str]:
    """The church's open account change: (id, mode, proposer)."""
    ((change, mode, proposer),) = site.rows(
        "select id::text, mode, proposed_by::text from church_changes"
        " where kind = 'processor_account' and status in ('pending', 'approved')"
    )
    return str(change), str(mode), str(proposer)


def alerts(site: Site, code: str) -> list[str]:
    """The recipients of every officer alert ``code`` queued so far (``contact`` or a user)."""
    return [
        str(key).rsplit(":", 1)[1]
        for (key,) in site.rows(
            "select dedupe_key from outbox_emails where dedupe_key like %s order by dedupe_key",
            f"officer_alert:{code}:%",
        )
    ]
