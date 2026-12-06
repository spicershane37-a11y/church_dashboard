# SPDX-License-Identifier: AGPL-3.0-or-later
"""Review R2 F8 (hardening fix A item 9): protections kept in two layers, each tested with
the other out of the way, so removing either one fails a test.

* The self-steward rule: ``role_grant``'s own check (``tests/integration/authz/
  test_authz_roles.py::test_nobody_makes_themselves_a_steward``) and the CHECK
  ``user_roles_no_self_granted_steward``, tested here by writing past the function as the
  table's owner.
* The fee-rate limits: the code's check (``tests/integration/test_tenancy_real_stack.py::
  test_lock_outs_and_greedy_fee_rates_are_refused_and_nothing_is_logged``) and the CHECK
  ``tenant_settings_fee_rates_within_limits``, tested here the same way.

The other two pairs R2 named (the transaction-local church setting with the pool's
``RESET ALL``; ``principal_for``'s church check with row security) are not covered here yet
(fix-A.md)."""

from __future__ import annotations

from datetime import timedelta

import psycopg
import pytest

from tests.fixtures.factories import owner_tx
from tests.fixtures.real_stack import RealStack, ready_church

pytestmark = pytest.mark.db


def test_the_check_alone_refuses_a_self_granted_steward(real_stack: RealStack) -> None:
    church = ready_church(real_stack)
    now = real_stack.clock.now()
    with (
        pytest.raises(psycopg.errors.CheckViolation, match="no_self_granted_steward"),
        owner_tx(church.tenant_id) as owner,
    ):
        owner.execute(
            "insert into user_roles (tenant_id, user_id, role, granted_at, granted_by,"
            " effective_at) values (%s, %s, 'steward', %s, %s, %s)",
            (church.tenant_id, church.officer, now, church.officer, now + timedelta(days=2)),
        )


def test_the_check_alone_refuses_fee_rates_above_the_limits(real_stack: RealStack) -> None:
    church = ready_church(real_stack)
    with (
        pytest.raises(psycopg.errors.CheckViolation, match="fee_rates_within"),
        owner_tx(church.tenant_id) as owner,
    ):
        owner.execute(
            "update tenant_settings set fee_rates ="
            " jsonb_set(fee_rates, '{bank,cap_cents}', '5000')"
        )
