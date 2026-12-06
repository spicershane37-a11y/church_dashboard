# SPDX-License-Identifier: AGPL-3.0-or-later
"""R1 mutation review, the officers' "policy changed" alert (R1-mutation.md).

The alert was only checked when a policy did change. A mutant that alerted on every
settings change (``policy is not None or policy != before.policy``) lived."""

from __future__ import annotations

from giving.core.clock import FakeClock
from giving.db import tenant_tx
from giving.db.pool import Pool
from giving.tenancy import ChurchAdmin
from tests.fixtures.factories import make_church
from tests.fixtures.strict import StrictOutbox
from tests.integration.test_tenancy_admin import (
    NEW_LIMITS,
    accounts,
    admin,
    audit,
    decisions,
    officer,
    outbox,
)

# fixtures of the tenancy admin tests
__all__ = ["accounts", "admin", "audit", "decisions", "outbox"]


def test_a_settings_change_without_a_policy_alerts_nobody(
    app_pool: Pool, clock: FakeClock, admin: ChurchAdmin, outbox: StrictOutbox
) -> None:
    # mutant tenancy/admin.py:224 "policy is not None and ..." -> "or"
    church = make_church(app_pool, clock)
    with tenant_tx(app_pool, church.tenant_id) as conn:
        admin.change_settings(conn, officer(church.tenant_id), at=clock.now(), limits=NEW_LIMITS)
    assert outbox.alerts() == []
