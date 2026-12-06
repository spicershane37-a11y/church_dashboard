# SPDX-License-Identifier: AGPL-3.0-or-later
"""R1 mutation review, ledger row locks (docs/build-notes/hardening/R1-mutation.md).

Hand-made SQL mutants dropped ``for update`` from the ledger's unmatched-payment and
authorization reads and no test noticed. These race two transactions of one church through
``two_at_once`` and check that the second sees the first's decision as our own error."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from giving.contracts.ledger import AuthorizationKind
from giving.contracts.reasons import RevocationReason, UnmatchedReason, UnmatchedResolution
from giving.core.clock import FakeClock
from giving.core.errors import Conflict
from giving.core.ids import AuthorizationId
from giving.core.money import Cents
from giving.db.pool import Conn, Pool
from tests.fixtures.factories import insert_payment_method, insert_schedule, insert_user
from tests.integration.ledger.support import FakeVault, World, make_world, two_at_once


@pytest.fixture
def world(app_pool: Pool, clock: FakeClock) -> World:
    return make_world(app_pool, clock)


def test_two_officers_deciding_one_unmatched_payment_at_once_decide_it_once(
    world: World,
) -> None:
    with world.tx() as conn:
        officer = insert_user(conn, world.tenant_id, world.clock)
        world.ledger.record_unmatched_payment(
            conn,
            provider_account_id=world.account_id,
            payment_ref="pi_FAKE_race_decide",
            amount_cents=Cents(700),
            claimed_gift_id=None,
            reason=UnmatchedReason.UNKNOWN_REFERENCE,
            at=world.clock.now(),
        )

    def decide(resolution: UnmatchedResolution) -> Callable[[Conn], object]:
        def go(conn: Conn) -> object:
            world.ledger.resolve_unmatched_payment(
                conn, "pi_FAKE_race_decide", resolution=resolution, by=officer, at=world.clock.now()
            )
            return "done"

        return go

    first, second = two_at_once(
        world,
        decide(UnmatchedResolution.REFUNDED_BY_CHURCH),
        decide(UnmatchedResolution.NOT_A_GIFT),
    )
    assert first == "done"
    assert isinstance(second, Conflict), second
    with world.tx() as conn:
        row = conn.execute(
            "select resolution_code from unmatched_payments where payment_ref = %s",
            ("pi_FAKE_race_decide",),
        ).fetchone()
    assert row == ("refunded_by_church",)


def _authorization(world: World, conn: Conn) -> AuthorizationId:
    schedule = insert_schedule(conn, world.tenant_id, world.giver_id, world.fund_id, world.clock)
    return world.ledger.record_authorization(
        conn,
        world.giver_id,
        kind=AuthorizationKind.RECURRING_CARD,
        wording_version="draft-1",
        text="DRAFT. Test wording for Test Church 001.",
        schedule_id=schedule,
        payment_method_id=None,
        accepted_at=world.clock.now(),
        vault=FakeVault(),
    )


def test_a_method_named_while_the_permission_is_revoked_is_refused(world: World) -> None:
    with world.tx() as conn:
        made = _authorization(world, conn)
        card = insert_payment_method(conn, world.tenant_id, world.giver_id, world.clock)

    def revoke(conn: Conn) -> object:
        world.ledger.revoke_authorization(
            conn, made, reason=RevocationReason.GIVER_STOPPED, at=world.clock.now()
        )
        return "revoked"

    def attach(conn: Conn) -> object:
        world.ledger.attach_authorization_method(conn, made, card)
        return "attached"

    first, second = two_at_once(world, revoke, attach)
    assert first == "revoked"
    assert isinstance(second, Conflict), second
    with world.tx() as conn:
        row = conn.execute(
            "select payment_method_id, revoked_at is not null from authorizations where id = %s",
            (made,),
        ).fetchone()
    assert row == (None, True)
