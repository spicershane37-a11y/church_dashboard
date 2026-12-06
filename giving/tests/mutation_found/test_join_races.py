# SPDX-License-Identifier: AGPL-3.0-or-later
"""The R1 mutation review's race-only gaps (``R1-mutation.md``: verdict R), closed with the
driven two-transactions harness ``tests/fixtures/races.py`` at the join of fixes A and B
(``join-A-B.md``). Each test passes on the real code and failed on its mutant in a scratch
copy; R1's ids are named beside each."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from typing import Any

import pytest

from giving.contracts.authz import Principal, PrincipalKind, Role
from giving.core.errors import Conflict
from giving.db import tenant_tx
from tests.fixtures.races import while_held
from tests.integration.scheduler.harness import World, world
from tests.web.support import Site

pytestmark = pytest.mark.db
__all__ = ["world"]  # the scheduler harness fixture

D = date(2026, 12, 1)


def test_a_repeating_gift_paused_while_the_run_reaches_it_is_not_charged(world: World) -> None:
    # SQL mutant scheduler/repository.py:164 schedule lock: drop FOR UPDATE (100026), and
    # scheduler/runner.py:376 the re-check after the lock (1156): the run reads the schedule
    # active, the giver's pause commits meanwhile, and the run charged it anyway.
    sid = world.schedule(start=D)

    def pause(conn: Any) -> None:
        world.scheduler.pause_schedule(conn, sid, at=world.clock.now())

    raced = while_held(world.tx, pause, lambda: world.run(D))
    assert raced.error is None
    assert raced.waited  # the run waited for the pause to commit or roll back
    assert world.gifts(sid) == []
    assert world.provider.payments == []
    assert world.one("select status from schedules where id = %s", sid) == "paused"


def test_a_repeating_gift_stopped_while_the_run_reaches_it_is_not_charged(world: World) -> None:
    # The same lock and re-check, through the stop (cancel) path: cancelled is final.
    sid = world.schedule(start=D)
    raced = while_held(
        world.tx,
        lambda conn: world.scheduler.cancel_schedule(conn, sid, at=world.clock.now()),
        lambda: world.run(D),
    )
    assert raced.error is None
    assert raced.waited
    assert world.provider.payments == []
    assert world.one("select status from schedules where id = %s", sid) == "cancelled"


def test_the_harness_lets_the_contender_through_when_nothing_is_held(world: World) -> None:
    """The harness itself: with no lock taken by A, the contender does not wait."""
    sid = world.schedule(start=D)
    raced = while_held(lambda: tenant_tx(world.pool, world.tenant_id), lambda conn: None,
                       lambda: world.run(D))  # fmt: skip
    assert raced.error is None
    assert not raced.waited
    assert world.gifts(sid) == [(D, "succeeded")]


def test_two_officers_proposing_at_once_leave_one_proposal(site: Site) -> None:
    # tenancy/admin.py:253 the proposal lock (4730): two privacy changes proposed at once each
    # saw none pending and both were written; a second officer then had two to approve.
    second = site.person(63, Role.OFFICER, settle=timedelta(days=91)).user_id
    other = Principal(kind=PrincipalKind.USER, tenant_id=site.church.tenant_id,
                      user_id=second, roles=frozenset({Role.OFFICER}), stepped_up=True)  # fmt: skip
    admin = site.stack.church_admin

    def propose(conn: Any, who: Principal) -> Any:
        policy = site.stack.tenancy.get_policy(conn)
        return admin.propose_policy(conn, who, replace(policy, reviewer_enabled=True),
                                    at=site.now())  # fmt: skip

    def contender() -> Any:
        with site.tx() as conn:
            return propose(conn, other)

    raced = while_held(site.tx, lambda conn: propose(conn, site.church.officer_principal()),
                       contender)  # fmt: skip
    assert raced.waited
    assert isinstance(raced.error, Conflict)
    assert site.rows("select count(*) from policy_proposals where status = 'pending'") == [(1,)]
