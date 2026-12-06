# SPDX-License-Identifier: AGPL-3.0-or-later
"""DEFECT (R2 finding F6; decision 17). Named ``defect_*`` so it is not collected: it FAILS
on the real code.

Decision 17: audit rows go in only through ``append_audit``, which "stamps the time and
sequence itself; the program cannot backdate". It refuses an entry dated more than five
minutes before the church's **latest** ``occurred_at``, but nothing bounds an entry dated in
the future. One entry with a future ``occurred_at`` (a clock that jumped forward, an NTP
correction, a bug or a FakeClock left running) makes every later, correctly dated entry
"backdated", so every audited action of that church (sign-in confirmation, steward look-ups,
settings, role changes, every operator command) fails until the real clock passes the bad
entry. The database's own ``recorded_at`` is available to bound it.

Run with: pytest tests/hardening_r2/defect_forward_dated_audit_locks_the_log.py
"""

from __future__ import annotations

from datetime import timedelta

import psycopg
import pytest

from giving.core.clock import FakeClock
from giving.db import tenant_tx
from giving.db.pool import Pool
from tests.fixtures.factories import append_audit_row, make_church

pytestmark = pytest.mark.db


def test_an_entry_dated_in_the_future_is_refused_and_cannot_lock_the_log(
    app_pool: Pool, clock: FakeClock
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
