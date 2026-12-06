# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fixtures and helpers of the integrity leftovers (``fix-integrity-2.md``): the integrity
round's ``site``, the owner and the superuser (each WITHOUT the master keys), and the
program's own login as the attacker holds it (``app``: ``giving_app`` with the church set,
outside any program code)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg

from giving.contracts.authz import ChurchPolicy
from giving.integrity.sweep import sweep
from tests.conftest import SESSION_DB
from tests.hardening_confirm.conftest import site, superuser
from tests.hardening_integrity.conftest import (
    as_church,
    events,
    integrity_alerts,
    owner,
    run_job,
    second_officer,
)
from tests.web.support import Site

__all__ = [
    "as_church",
    "events",
    "integrity_alerts",
    "owner",
    "run_job",
    "second_officer",
    "site",
    "superuser",
]


@contextmanager
def app(site: Site) -> Iterator[Any]:
    """One transaction of ``giving_app`` in the church, as an attacker with the program's
    database password (not its code, not its keys) holds it."""
    with site.tx() as conn:
        yield conn


def refused(site: Site, purpose: str) -> None:
    """The program recorded a ``purpose`` row as failing its check and alerted everyone."""
    assert purpose in {p for _, p in events(site)}, events(site)
    assert integrity_alerts(site) > 0


def sweep_finds(site: Site) -> list[str]:
    """What the daily check finds failing now (recorded and alerted, as the job does)."""
    found: list[str] = []

    def report(conn: Any, bound: Any) -> None:
        found.append(bound.purpose.value)
        site.stack.outbox.report_hostile(
            conn, site.church.tenant_id, bound, vault=site.stack.vault, at=site.now()
        )

    with site.tx() as conn:
        sweep(conn, site.church.tenant_id, vault=site.stack.vault, report=report)
    return found


def policy_now(site: Site) -> ChurchPolicy:
    """The policy the program uses now."""
    with site.tx() as conn:
        return site.stack.tenancy.get_policy(conn)


def owner_conn() -> psycopg.Connection[Any]:
    return psycopg.Connection.connect(SESSION_DB["owner_url"], autocommit=True)
