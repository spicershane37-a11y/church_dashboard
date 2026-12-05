# SPDX-License-Identifier: AGPL-3.0-or-later
"""P08's reads see only the church of their transaction (S1): a transaction for a church
that does not exist, or for another church, finds nothing of this one."""

from __future__ import annotations

from datetime import date

import pytest

from giving.contracts.provider import PayoutLineCategory as C
from giving.core.errors import NotFound
from giving.core.ids import PayoutId, TenantId, new_uuid
from giving.db.tx import tenant_tx
from giving.reconcile import repository
from tests.integration.reconcile.conftest import World, pl

pytestmark = pytest.mark.db


def test_a_transaction_without_a_real_church_finds_nothing(world: World) -> None:
    with tenant_tx(world.pool, TenantId(new_uuid())) as conn:
        with pytest.raises(NotFound):
            world.reconciler.deposit_lines(conn, PayoutId(new_uuid()))
        with pytest.raises(NotFound):
            repository.read_rate(conn)
        with pytest.raises(NotFound):
            world.reconciler.get_rate_check(conn)


def test_another_churchs_payout_is_not_found(world: World) -> None:
    mine, theirs = world.church(), world.church()
    _, pay = world.gift(theirs, 1_000)
    summary = theirs.processor.add_payout(
        [pl(C.CHARGE, 1_000, 59, payment=pay)], arrival=date(2026, 11, 3)
    )
    world.reconciler.pull_payouts(theirs.tenant_id, since=date(2026, 11, 1))
    with tenant_tx(world.pool, theirs.tenant_id) as conn:
        found = repository.payout_by_ref(conn, summary.payout_ref)
    assert found is not None
    with tenant_tx(world.pool, mine.tenant_id) as conn:
        assert repository.payout_by_ref(conn, summary.payout_ref) is None
        assert repository.line_by_ref(conn, summary.payout_ref) is None
        assert repository.lines_of(conn, found.id) == {}
        with pytest.raises(NotFound):
            world.reconciler.payout_verdict(conn, found.id)
        with pytest.raises(NotFound):
            repository.payout_by_id(conn, PayoutId(new_uuid()))
