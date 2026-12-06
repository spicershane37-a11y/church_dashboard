# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fixtures for the integrity round (``docs/build-notes/hardening/fix-integrity.md``): the
confirming reviews' ``site`` (one ready church on the web app and the real stack), and
helpers that read what the program recorded about rows that failed their check."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from giving.contracts.authz import Role
from giving.ops.jobs import apply_changes
from tests.conftest import TestDatabase
from tests.hardening_confirm.conftest import site
from tests.web.support import Site, services_of

__all__ = ["site"]

UNLINKED = timedelta(days=91)
"""How long after its grant a second officer is eligible to approve the first's changes: an
officer for 7 days and no link in the record within 90 days (CONFIRM N1)."""


def events(site: Site) -> list[tuple[str, str]]:
    """``(ref, purpose)`` of every row the program found failing its check."""
    return [(str(r), str(p)) for r, p in site.rows("select ref, purpose from integrity_events")]


def integrity_alerts(site: Site) -> int:
    """How many integrity alerts were queued (one per recipient)."""
    ((n,),) = site.rows(
        "select count(*) from outbox_emails where dedupe_key like %s",
        "officer_alert:integrity_failed:%",
    )
    return int(n)


def run_job(site: Site) -> Any:
    return apply_changes(services_of(site.stack), site.church.tenant_id, site.now())


def second_officer(site: Site, n: int = 64) -> Site:
    """A second officer the first did not bring in within 90 days: eligible to approve."""
    return site.person(n, Role.OFFICER, settle=UNLINKED)


@pytest.fixture
def owner(test_db: TestDatabase) -> Iterator[Any]:
    """The database owner (``giving_owner``), WITHOUT the master keys; row security binds it
    too, so it names the church it works on (``as_church``)."""
    with psycopg.Connection.connect(test_db.owner_url, autocommit=True) as conn:
        yield conn


def as_church(conn: Any, site: Site) -> None:
    conn.execute("select set_config('app.tenant_id', %s, false)", (str(site.church.tenant_id),))
