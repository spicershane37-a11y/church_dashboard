# SPDX-License-Identifier: AGPL-3.0-or-later
"""R2 finding F6 (decision 17), fixed by hardening fix A item 7 (migration 0009). Was
``defect_forward_dated_audit_locks_the_log.py``. R2's finding:

Decision 17: audit rows go in only through ``append_audit``, which "stamps the time and
sequence itself; the program cannot backdate". It refuses an entry dated more than five
minutes before the church's **latest** ``occurred_at``, but nothing bounds an entry dated in
the future. One entry with a future ``occurred_at`` (a clock that jumped forward, an NTP
correction, a bug or a FakeClock left running) makes every later, correctly dated entry
"backdated", so every audited action of that church (sign-in confirmation, steward look-ups,
settings, role changes, every operator command) fails until the real clock passes the bad
entry. The database's own ``recorded_at`` is available to bound it.

Now an entry dated more than ``audit_future_allowance()`` after the database's clock is
refused, and an entry already so dated (written before 0009) is left out of the backdating
comparison, so it cannot lock the log.
"""

from __future__ import annotations

from datetime import timedelta

import psycopg
import pytest

from giving.core.clock import FakeClock
from giving.db import tenant_tx
from giving.db.pool import Pool
from tests.conftest import TestDatabase, admin_connect, relax_audit_clock, set_audit_allowance
from tests.fixtures.factories import append_audit_row, make_church

pytestmark = pytest.mark.db


def test_an_entry_dated_in_the_future_is_refused_and_cannot_lock_the_log(
    app_pool: Pool, clock: FakeClock, strict_audit_clock: None
) -> None:
    church = make_church(app_pool, clock)
    honest = FakeClock(clock.now())
    ahead = FakeClock(clock.now() + timedelta(days=365))
    refused = False
    try:
        with tenant_tx(app_pool, church.tenant_id) as conn:
            append_audit_row(conn, church.tenant_id, ahead)
    except psycopg.errors.RaiseException:
        refused = True
    # Either the future entry is refused, or (if it got in) the church's log still works.
    if not refused:
        with tenant_tx(app_pool, church.tenant_id) as conn:
            append_audit_row(conn, church.tenant_id, honest)
    assert refused  # with the production allowance (5 minutes), it is refused


def test_an_entry_dated_ahead_before_the_rule_cannot_lock_the_log(
    app_pool: Pool, clock: FakeClock, test_db: TestDatabase
) -> None:
    """An entry already dated far ahead (written before 0009, here with the tests' wide
    allowance) is left out of the backdating comparison once the real allowance applies."""
    church = make_church(app_pool, clock)
    with tenant_tx(app_pool, church.tenant_id) as conn:
        append_audit_row(conn, church.tenant_id, FakeClock(clock.now() + timedelta(days=365)))
    with admin_connect(test_db.admin_url) as admin:
        set_audit_allowance(admin, "5 minutes")
    try:
        with tenant_tx(app_pool, church.tenant_id) as conn:
            append_audit_row(conn, church.tenant_id, FakeClock(clock.now()))
    finally:
        relax_audit_clock(test_db.admin_url)
