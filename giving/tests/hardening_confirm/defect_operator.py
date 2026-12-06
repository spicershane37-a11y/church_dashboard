# SPDX-License-Identifier: AGPL-3.0-or-later
"""CONFIRM N6 (MEDIUM): the operator adds officers of their own to a new church, before its
first officer has signed in, and nobody is told; the command says the contact address was.

``invite-officer`` is refused only for a church with an **active** officer. A new church's
first officer stays ``invited`` until they sign in and set up their authenticator, so in that
window the operator may run ``invite-officer`` again, for themselves. That officer starts after
72 hours, but the church has no contact address yet and no active officer, so the alert goes
to nobody; the command still prints "the church's contact address was told and can cancel
it". Once the real officer signs in, the operator's officer is a full officer (after 7 days,
an eligible second person for the real officer's changes, and the real officer for theirs).

Seen on the self-host install: ``create-church test-church``, ``invite-officer`` twice, no
outbox row at all (``CONFIRM.md``).

Not collected (``defect_*``): fails while the defect stands."""

from __future__ import annotations

import pytest

from giving.core.errors import PermissionDenied
from giving.db import tenant_tx
from giving.ops import commands
from tests.fixtures.factories import user_email, user_name
from tests.ops.conftest import Ops

pytestmark = pytest.mark.db


def test_a_second_operator_officer_before_the_first_signs_in_is_refused_or_told(
    ops: Ops,
) -> None:
    s = ops.services
    church = commands.create_church(
        s, slug="new-church", display_name="New Church", time_zone="America/New_York"
    )
    commands.invite_officer(s, church, name=user_name(80), email=user_email(80))
    try:
        commands.invite_officer(s, church, name=user_name(81), email=user_email(81))
    except PermissionDenied:
        return  # refused: the defect is gone
    with tenant_tx(s.pool, church) as conn:
        queued = conn.execute("select count(*) from outbox_emails").fetchall()
    assert queued != [(0,)], (
        "the operator made a second officer of a new church before its first officer signed"
        " in, and nothing was queued for anyone"
    )
