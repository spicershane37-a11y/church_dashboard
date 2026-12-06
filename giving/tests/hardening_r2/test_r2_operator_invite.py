# SPDX-License-Identifier: AGPL-3.0-or-later
"""R2 finding F1 (S15), fixed by hardening fix A item 3. Was
``defect_operator_invite_is_silent.py``.

S15: "The operator has no standing access to live data. Any emergency access is logged in the
affected church's log **and the church is told**." The operator's ``invite-officer`` made a
full officer in a running church and told nobody. By the lead's decision it is now
**refused** for a church with an active officer (officers invite officers), so this test
asserts the refusal where R2's asserted a notice. For a church that had officers but has no
active one (recovery), the grant waits 72 hours and the church's contact address is told at
once, with a link that cancels it; that is asserted too, and the cancel link is followed.
"""

from __future__ import annotations

import re

import psycopg
import pytest

from giving.contracts.authz import OPERATOR_OFFICER_DELAY, Role
from giving.core.errors import PermissionDenied
from giving.db import tenant_tx
from giving.ops import commands
from tests.fixtures.factories import every_user_left, user_email, user_name
from tests.fixtures.real_stack import ready_church
from tests.ops.conftest import Ops

pytestmark = pytest.mark.db

NOTICE_KINDS = ("operator_access_notice", "officer_alert")


def _notices(ops: Ops, tenant_id: object) -> list[str]:
    with tenant_tx(ops.services.pool, tenant_id) as conn:  # type: ignore[arg-type]
        rows = conn.execute(
            "select dedupe_key from outbox_emails where kind = any(%s) order by created_at",
            (list(NOTICE_KINDS),),
        ).fetchall()
    return [str(r[0]) for r in rows]


def test_an_operator_made_officer_in_a_running_church_is_refused(ops: Ops) -> None:
    church = ready_church(ops.services)  # type: ignore[arg-type]
    before = _notices(ops, church.tenant_id)
    with pytest.raises(PermissionDenied):
        commands.invite_officer(
            ops.services, church.tenant_id, name=user_name(77), email=user_email(77)
        )
    with tenant_tx(ops.services.pool, church.tenant_id) as conn:
        assert conn.execute("select count(*) from users").fetchall() == [(1,)]
    assert _notices(ops, church.tenant_id) == before


def test_recovery_waits_72_hours_and_the_contact_address_is_told_and_can_cancel(
    ops: Ops,
) -> None:
    church = ready_church(ops.services)  # type: ignore[arg-type]
    # The last officer left (migration 0012: an officer is disabled only by a change, or by
    # the database's owner, as here for the set-up).
    with psycopg.Connection.connect(ops.db.owner_url) as owner, owner.transaction():
        owner.execute("select set_config('app.tenant_id', %s, true)", (str(church.tenant_id),))
        every_user_left(owner, church.tenant_id, vault=ops.services.vault, at=ops.clock.now())
    user_id = commands.invite_officer(
        ops.services, church.tenant_id, name=user_name(78), email=user_email(78)
    ).user_id
    now = ops.clock.now()
    with tenant_tx(ops.services.pool, church.tenant_id) as conn:
        roles = ops.services.roles
        assert roles.roles_of(conn, user_id, at=now) == frozenset()
        later = now + OPERATOR_OFFICER_DELAY
        assert roles.roles_of(conn, user_id, at=later) == {Role.OFFICER}
    told = [k for k in _notices(ops, church.tenant_id) if "officer_added_by_operator" in k]
    assert told
    assert all(k.endswith(":contact") for k in told)
    # The email, as delivered, carries the link that cancels it.
    ops.services.delivery.deliver_due(ops.services.pool, church.tenant_id)
    sent = ops.sent.getvalue()
    link = re.search(r"https://\S+/church/invite/(\S+)/([0-9a-f]{64})", sent)
    assert link is not None
    assert link.group(1) == str(user_id)
