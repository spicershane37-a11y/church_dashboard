# SPDX-License-Identifier: AGPL-3.0-or-later
"""DEFECT (R2 finding F1; ENGINEERING-STANDARDS S15). Named ``defect_*`` so it is not
collected: it FAILS on the real code.

S15: "The operator has no standing access to live data. Any emergency access is logged in the
affected church's log **and the church is told**." The operator's ``invite-officer`` command
works on any church at any time (not only a new one) and makes a full officer, but the church
is not told: only an ``operator.access`` audit entry is written; no email is queued to the
church's officers or contact address. ``reset-authenticator`` does queue
``operator_access_notice``; ``invite-officer`` does not.

Run it with: pytest tests/hardening_r2/defect_operator_invite_is_silent.py
"""

from __future__ import annotations

import pytest

from giving.db import tenant_tx
from giving.ops import commands
from tests.fixtures.factories import user_email, user_name
from tests.fixtures.real_stack import ready_church
from tests.ops.conftest import Ops

pytestmark = pytest.mark.db

NOTICE_KINDS = ("operator_access_notice", "officer_alert")


def _notices(ops: Ops, tenant_id: object) -> int:
    with tenant_tx(ops.services.pool, tenant_id) as conn:  # type: ignore[arg-type]
        ((count,),) = conn.execute(
            "select count(*) from outbox_emails where kind = any(%s)", (list(NOTICE_KINDS),)
        ).fetchall()
    return int(count)


def test_an_operator_made_officer_in_a_running_church_is_told_to_the_church(ops: Ops) -> None:
    church = ready_church(ops.services)  # type: ignore[arg-type]
    before = _notices(ops, church.tenant_id)
    commands.invite_officer(
        ops.services, church.tenant_id, name=user_name(77), email=user_email(77)
    )
    assert _notices(ops, church.tenant_id) > before, (
        "the operator added an officer to a running church and nobody in the church was told"
    )
