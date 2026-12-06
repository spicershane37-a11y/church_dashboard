# SPDX-License-Identifier: AGPL-3.0-or-later
"""The steward explains a payment no gift's in a deposit (fix-round-3 item 4): reconcile
finds the line (``unmatched_line``) and, once the ledger has recorded the decision, works the
deposit out again (``recheck_payout``)."""

from __future__ import annotations

from datetime import date

import pytest

from giving.contracts.provider import PayoutLineCategory as C
from giving.contracts.reasons import UnmatchedReason, UnmatchedResolution
from giving.core.errors import Conflict, NotFound
from giving.core.ids import GiftId, PayoutId, PayoutLineId
from giving.core.money import Cents
from giving.db.tx import tenant_tx
from giving.ledger import Ledger
from giving.reconcile import repository
from giving.vault import open_sealed, seal
from tests.integration.reconcile.conftest import Church, World, pl

pytestmark = pytest.mark.db

SINCE = date(2026, 10, 1)


def _deposit(
    world: World, church: Church, *, claimed: GiftId | None
) -> tuple[PayoutId, PayoutLineId, PayoutLineId, str]:
    """A paid deposit of one gift and one second payment the ledger holds as unmatched
    (naming ``claimed``, or no gift): the payout, the gift's line, the payment's line and
    the payment's reference."""
    _, paid = world.gift(church, 1_000)
    second = "pi_FAKESECOND" + str(church.tenant_id)[:8]
    with tenant_tx(world.pool, church.tenant_id) as conn:
        Ledger(seal=seal, open_sealed=open_sealed).record_unmatched_payment(
            conn, provider_account_id=church.account_id, payment_ref=second,
            amount_cents=Cents(1_000), claimed_gift_id=claimed,
            reason=UnmatchedReason.DUPLICATE_PAYMENT, at=world.clock.now(),
        )  # fmt: skip
    gift_line, other = pl(C.CHARGE, 1_000, payment=paid), pl(C.CHARGE, 1_000, payment=second)
    summary = church.processor.add_payout([gift_line, other], arrival=date(2026, 11, 10))
    world.reconciler.pull_payouts(church.tenant_id, since=SINCE)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        payout = repository.payout_by_ref(conn, summary.payout_ref)
        assert payout is not None
        ids = [repository.line_by_ref(conn, ref) for ref in (gift_line.line_ref, other.line_ref)]
    assert payout.reconcile_status.value == "mismatch"
    return payout.id, ids[0].id, ids[1].id, second  # type: ignore[union-attr]


def test_the_steward_finds_the_payment_and_the_deposit_agrees_once_it_is_decided(
    world: World,
) -> None:
    church = world.church()
    officer = world.officer(church)
    claimed, _ = world.gift(church, 1_000)
    payout, _, line, payment = _deposit(world, church, claimed=claimed)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        found = world.reconciler.unmatched_line(conn, payout, line)
        assert (found.payment_ref, found.claimed_gift_id) == (payment, claimed)
        world.reconciler.recheck_payout(conn, payout, at=world.clock.now())  # nothing yet
        assert repository.payout_by_id(conn, payout).reconcile_status.value == "mismatch"
        Ledger(seal=seal, open_sealed=open_sealed).resolve_unmatched_payment(
            conn, payment, resolution=UnmatchedResolution.REFUNDED_BY_CHURCH, by=officer,
            at=world.clock.now(),
        )  # fmt: skip
        world.reconciler.recheck_payout(conn, payout, at=world.clock.now())
        assert repository.payout_by_id(conn, payout).reconcile_status.value == "matched"
        with pytest.raises(NotFound):  # decided: nothing left to explain
            world.reconciler.unmatched_line(conn, payout, line)


def test_a_payment_that_named_no_gift_claims_none(world: World) -> None:
    church = world.church()
    payout, _, line, _ = _deposit(world, church, claimed=None)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        assert world.reconciler.unmatched_line(conn, payout, line).claimed_gift_id is None


def test_only_an_open_unmatched_payment_of_that_deposit_is_found(world: World) -> None:
    church = world.church()
    payout, gift_line, line, _ = _deposit(world, church, claimed=None)
    other_payout, _, other_line, _ = _deposit(world, church, claimed=None)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        with pytest.raises(NotFound):  # a gift's line
            world.reconciler.unmatched_line(conn, payout, gift_line)
        with pytest.raises(NotFound):  # another deposit's line
            world.reconciler.unmatched_line(conn, payout, other_line)
        with pytest.raises(NotFound):
            world.reconciler.unmatched_line(conn, other_payout, line)


def test_a_deposit_whose_stored_verdict_is_stale_is_pulled_again_first(world: World) -> None:
    church = world.church()
    payout, _, line, _ = _deposit(world, church, claimed=None)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        conn.execute("update payouts set mismatch_cents = mismatch_cents + 7 where id = %s",
                     (payout,))  # fmt: skip
        with pytest.raises(Conflict, match="pulled again"):
            world.reconciler.unmatched_line(conn, payout, line)
