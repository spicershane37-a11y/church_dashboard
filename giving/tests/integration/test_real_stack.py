# SPDX-License-Identifier: AGPL-3.0-or-later
"""The real packages, wired as the wiring map says, work together where Phase 1's stand-ins
hid that they did not (contract-gaps section 2, X1 and X2): the settings screen's audit
entries and the provider factory's key-opened entry are accepted by the real writer."""

from __future__ import annotations

from giving.contracts.settings import Limits
from giving.core.money import Cents
from giving.db import tenant_tx
from tests.fixtures.real_stack import RealStack, ready_church


def test_a_ready_church_opens_its_processor_key_and_logs_it(real_stack: RealStack) -> None:
    church = ready_church(real_stack)
    with tenant_tx(real_stack.pool, church.tenant_id) as conn:
        bound = real_stack.factory.provider_for(church.tenant_id, conn)
        actions = [r[0] for r in conn.execute("select action from audit_log order by seq")]
    assert bound.account_id == church.account_id
    assert actions[-1] == "provider.key_opened"  # X2: the real writer accepts it


def test_the_settings_screen_is_logged_by_the_real_writer(real_stack: RealStack) -> None:
    church = ready_church(real_stack)
    stack, clock = real_stack, real_stack.clock
    with tenant_tx(stack.pool, church.tenant_id) as conn:
        stack.church_admin.change_settings(
            conn, church.officer_principal(), at=clock.now(),
            limits=Limits(Cents(500), Cents(900_000), Cents(5_000_000)),
        )  # fmt: skip
        stack.church_admin.set_church_switches(
            conn, church.officer_principal(), at=clock.now(), recurring_paused=True
        )
        actions = [r[0] for r in conn.execute("select action from audit_log order by seq")]
    assert actions[-2:] == ["settings.update", "switch.church"]  # X1
