# SPDX-License-Identifier: AGPL-3.0-or-later
"""R1 mutation review, the authorization a schedule change needs (R1-mutation.md).

``authorization_fits`` asks that the new authorization is this schedule's, for this method,
recurring and not revoked. Hand-made SQL mutants dropping ``revoked_at is null`` and the
recurring kinds lived: no test offered a change with a revoked permission."""

from __future__ import annotations

from datetime import date

import pytest

from giving.contracts.reasons import RevocationReason
from giving.core.errors import Conflict
from giving.core.money import Cents
from giving.scheduler import ScheduleChange
from tests.integration.scheduler.harness import World, world

D = date(2026, 12, 1)
__all__ = ["world"]  # the scheduler harness fixture


def test_a_change_with_a_revoked_permission_is_refused(world: World) -> None:
    # SQL mutant scheduler/repository.py:478 "and revoked_at is null" dropped
    giver = world.new_giver()
    sid = world.schedule(start=D, giver=giver)
    new_auth = world.authorize(giver[0], giver[1], sid)
    with world.tx() as conn:
        world.ledger.revoke_authorization(
            conn, new_auth, reason=RevocationReason.GIVER_STOPPED, at=world.clock.now()
        )
    with world.tx() as conn, pytest.raises(Conflict, match="not this schedule's"):
        world.scheduler.change_schedule(
            conn,
            sid,
            ScheduleChange(
                payment_method_id=giver[1], authorization_id=new_auth, amount_cents=Cents(7500)
            ),
            at=world.clock.now(),
        )
    assert world.one("select amount_cents from schedules where id = %s", sid) == 5000
