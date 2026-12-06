# SPDX-License-Identifier: AGPL-3.0-or-later
"""R2 findings F2, F3, fixed by hardening fix A (migration 0009): the program's own login
cannot step round these database rules by plain SQL in a church's own transaction. Was
``defect_direct_sql_paths.py``; the tests are unchanged. What follows is R2's finding.

F2 (fix-round-2 C4, decision 18): migration 0007 makes the two-officer rule for privacy
changes a database rule ("the database itself refuses an approval by the proposer"), but the
policy itself, ``tenant_settings.policy``, is directly updatable by ``giving_app`` (0001's
column grant). One UPDATE widens who sees names, or takes settings/roles/off switch from the
officers (decision 18 is checked only in Python; ``settings_policy_ok`` checks only the
threshold). The proposal table's protections guard nothing.

F3 (security-model.md "The database refuses to mark an account active otherwise"; S5): the
CHECK constraints on ``provider_accounts`` only test what the program itself wrote in
``capabilities``. ``giving_app`` has full UPDATE on ``provider_accounts``, so it can mark an
account ``active`` with a claimed-safe ``capabilities`` object without any probe having run.
(The factory's ``check_api_key`` on every open still refuses an ``sk_`` key, so this is a
defence-in-depth gap and an over-claim in the security model, not a direct money path.)

Run with: pytest tests/hardening_r2/defect_direct_sql_paths.py
"""

from __future__ import annotations

import psycopg
import pytest
from psycopg.types.json import Jsonb

from giving.contracts.provider import ALL_MONEY_ROUTES, Capabilities, KeyKind
from giving.core.clock import FakeClock
from giving.db import tenant_tx
from giving.db.pool import Pool
from tests.fixtures.factories import fake_sealed, make_church

pytestmark = pytest.mark.db


def test_the_program_login_cannot_rewrite_the_privacy_policy_directly(
    app_pool: Pool, clock: FakeClock
) -> None:
    church = make_church(app_pool, clock)
    with (
        pytest.raises(psycopg.errors.InsufficientPrivilege),
        tenant_tx(app_pool, church.tenant_id) as conn,
    ):
        # Give the leader role the steward's look-up, and take settings from the officers,
        # with no proposal, no second officer and no audit entry.
        conn.execute(
            "update tenant_settings set policy = jsonb_set(jsonb_set(policy, '{widen}', %s),"
            " '{narrow}', %s)",
            (Jsonb({"leader": ["look_up_giver"]}), Jsonb({"officer": ["manage_settings"]})),
        )


def test_the_program_login_cannot_mark_an_unprobed_account_active(
    app_pool: Pool, clock: FakeClock
) -> None:
    church = make_church(app_pool, clock)
    claimed = Capabilities(
        can_refund=False,
        can_payout=False,
        can_transfer=False,
        can_edit_bank=False,
        can_create_payments=True,
        key_kind=KeyKind.RESTRICTED,
        livemode=False,
        refused_routes=ALL_MONEY_ROUTES,
    )
    with (
        pytest.raises((psycopg.errors.InsufficientPrivilege, psycopg.errors.RaiseException)),
        tenant_tx(app_pool, church.tenant_id) as conn,
    ):
        conn.execute(
            "insert into provider_accounts (tenant_id, processor, mode, status, key_sealed,"
            " webhook_secret_sealed, capabilities, capabilities_probed_at, created_at,"
            " updated_at) values (%s, 'stripe', 'test', 'active', %s, %s, %s, %s, %s, %s)",
            (
                church.tenant_id,
                fake_sealed(),
                fake_sealed(),
                Jsonb(dict(claimed.to_json())),
                clock.now(),
                clock.now(),
                clock.now(),
            ),
        )
