# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pulling payouts and matching them to the ledger, to the cent, in the database
(PLAN 6.5; ENGINEERING-STANDARDS M7; BUILD P08)."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta

import psycopg
import pytest

from giving.contracts.provider import PayoutLineCategory as C
from giving.contracts.provider import PayoutStatus
from giving.contracts.scheduler import ADVISORY_TRY_LOCK, LockName, lock_text
from giving.core.ids import PayoutId
from giving.core.money import SignedCents
from giving.db.tx import tenant_tx
from giving.reconcile import repository
from giving.reconcile.matching import LineProblem, PayoutProblem
from tests.integration.reconcile.conftest import Church, World, pl

pytestmark = pytest.mark.db

NOV = date(2026, 11, 1)
SINCE = date(2026, 10, 1)


def stored(world: World, church: Church, ref: str) -> repository.StoredPayout:
    with tenant_tx(world.pool, church.tenant_id) as conn:
        found = repository.payout_by_ref(conn, ref)
    assert found is not None
    return found


def links(world: World, church: Church, payout_id: PayoutId) -> dict[str, tuple[object, object]]:
    with tenant_tx(world.pool, church.tenant_id) as conn:
        lines = repository.lines_of(conn, payout_id)
    return {ref: (s.gift_id, s.adjustment_id) for ref, s in lines.items()}


def every_line_payout(world: World, church: Church) -> tuple[list, list, list]:  # type: ignore[type-arg]
    """Gifts and corrections of every kind, and the payout lines that carry them."""
    a, pa = world.gift(church, 10_000)
    b, pb = world.gift(church, 5_000)
    c, pc = world.gift(church, 2_500)
    d, pd = world.gift(church, 4_000)
    e, pe = world.gift(church, 3_000)
    adjustments = [
        world.adjust(church, c, "refund", -2_500, "re_FAKE_full"),
        world.adjust(church, b, "refund", -1_000, "re_FAKE_part"),
        world.adjust(church, d, "dispute", -4_000, "du_FAKE_lost"),
        world.adjust(church, d, "dispute_reversal", 4_000, "du_FAKE_lost"),
        world.adjust(church, e, "return", -3_000, pe),
    ]
    lines = [
        pl(C.CHARGE, 10_000, 320, payment=pa),
        pl(C.CHARGE, 5_000, 175, payment=pb),
        pl(C.CHARGE, 2_500, 103, payment=pc),
        pl(C.CHARGE, 4_000, 146, payment=pd),
        pl(C.CHARGE, 3_000, 24, payment=pe),
        pl(C.REFUND, -2_500, payment=pc, source="re_FAKE_full"),
        pl(C.REFUND, -1_000, payment=pb, source="re_FAKE_part"),
        pl(C.DISPUTE, -4_000, 1_500, payment=pd, source="du_FAKE_lost"),
        pl(C.DISPUTE_REVERSAL, 4_000, payment=pd, source="du_FAKE_lost"),
        pl(C.FEE, -1_500, source="du_FAKE_fee"),
        pl(C.RETURN, -3_000, payment=pe),
        pl(C.FEE, -400),
    ]
    return [a, b, c, d, e], adjustments, lines


def test_a_payout_of_every_line_type_is_recorded_and_matched(world: World) -> None:
    church = world.church()
    gifts, adjustments, lines = every_line_payout(world, church)
    summary = church.processor.add_payout(lines, arrival=date(2026, 11, 3))
    total = summary.amount_cents
    church.processor.lines[summary.payout_ref].append(pl(C.PAYOUT, -total))

    assert world.reconciler.pull_payouts(church.tenant_id, since=SINCE) == 1

    payout = stored(world, church, summary.payout_ref)
    assert payout.reconcile_status.value == "matched"
    assert payout.amount_cents == total
    linked = links(world, church, payout.id)
    assert len(linked) == 13
    assert {g for g, _ in linked.values() if g} == set(gifts)
    assert {a for _, a in linked.values() if a} == set(adjustments)
    assert world.outbox.sent == []
    # Pulling again finds nothing new and writes nothing twice.
    assert world.reconciler.pull_payouts(church.tenant_id, since=SINCE) == 0
    assert len(links(world, church, payout.id)) == 13


def test_a_single_missing_cent_is_caught_alerted_and_blocks_the_month(world: World) -> None:
    church = world.church()
    _, pay = world.gift(church, 1_000)
    summary = church.processor.add_payout(
        [pl(C.CHARGE, 1_000, 59, payment=pay)], arrival=date(2026, 11, 4), amount=940
    )
    world.reconciler.pull_payouts(church.tenant_id, since=SINCE)
    payout = stored(world, church, summary.payout_ref)
    assert payout.reconcile_status.value == "mismatch"
    with tenant_tx(world.pool, church.tenant_id) as conn:
        row = conn.execute("select mismatch_cents from payouts where id = %s", (payout.id,))
        assert row.fetchone() == (-1,)
        verdict = world.reconciler.payout_verdict(conn, payout.id)
    assert verdict.problems == (PayoutProblem.DOES_NOT_ADD_UP,)
    assert world.outbox.alerts() == [("deposit_mismatch", str(payout.id))]


def test_a_negative_payout_is_matched(world: World) -> None:
    church = world.church()
    gift, pay = world.gift(church, 2_000)
    world.adjust(church, gift, "dispute", -2_000, "du_FAKE_neg")
    summary = church.processor.add_payout(
        [pl(C.DISPUTE, -2_000, 1_500, payment=pay, source="du_FAKE_neg")],
        arrival=date(2026, 11, 5),
    )
    assert summary.amount_cents == -3_500
    world.reconciler.pull_payouts(church.tenant_id, since=SINCE)
    assert stored(world, church, summary.payout_ref).reconcile_status.value == "matched"


def test_a_correction_recorded_later_turns_a_mismatch_into_a_match(world: World) -> None:
    church = world.church()
    gift, pay = world.gift(church, 1_000)
    lines = [
        pl(C.CHARGE, 1_000, 59, payment=pay),
        pl(C.REFUND, -400, payment=pay, source="re_FAKE_late"),
    ]
    summary = church.processor.add_payout(lines, arrival=date(2026, 11, 6))
    world.reconciler.pull_payouts(church.tenant_id, since=SINCE)
    payout = stored(world, church, summary.payout_ref)
    assert payout.reconcile_status.value == "mismatch"
    with tenant_tx(world.pool, church.tenant_id) as conn:
        verdict = world.reconciler.payout_verdict(conn, payout.id)
    assert [m.problem for m in verdict.problem_lines] == [LineProblem.NO_ADJUSTMENT]

    world.adjust(church, gift, "refund", -400, "re_FAKE_late")
    # The next pull looks back to the open payout even when asked for a later start.
    assert world.reconciler.pull_payouts(church.tenant_id, since=date(2026, 11, 30)) == 1
    payout = stored(world, church, summary.payout_ref)
    assert payout.reconcile_status.value == "matched"
    assert sum(1 for g, a in links(world, church, payout.id).values() if g or a) == 2


def test_a_pending_payout_waits_and_is_judged_once_paid(world: World) -> None:
    church = world.church()
    _, pay = world.gift(church, 1_000)
    lines = [pl(C.CHARGE, 1_000, 59, payment=pay)]
    summary = church.processor.add_payout(
        lines, arrival=date(2026, 11, 7), status=PayoutStatus.IN_TRANSIT
    )
    world.reconciler.pull_payouts(church.tenant_id, since=SINCE)
    payout = stored(world, church, summary.payout_ref)
    assert payout.reconcile_status.value == "pending"
    assert payout.processor_status is PayoutStatus.IN_TRANSIT
    assert world.outbox.sent == []
    church.processor.add_payout(lines, arrival=date(2026, 11, 7), ref=summary.payout_ref)
    world.reconciler.pull_payouts(church.tenant_id, since=SINCE)
    payout = stored(world, church, summary.payout_ref)
    assert payout.reconcile_status.value == "matched"
    assert payout.processor_status is PayoutStatus.PAID


def test_a_failed_payout_is_a_mismatch(world: World) -> None:
    church = world.church()
    _, pay = world.gift(church, 1_000)
    summary = church.processor.add_payout(
        [pl(C.CHARGE, 1_000, 59, payment=pay)],
        arrival=date(2026, 11, 8),
        status=PayoutStatus.FAILED,
    )
    world.reconciler.pull_payouts(church.tenant_id, since=SINCE)
    assert stored(world, church, summary.payout_ref).reconcile_status.value == "mismatch"


@pytest.mark.parametrize(
    "change", [{"amount": 1}, {"arrival": date(2026, 11, 10)}], ids=["amount", "arrival"]
)
def test_changed_payout_facts_make_a_mismatch(world: World, change: dict[str, object]) -> None:
    church = world.church()
    _, pay = world.gift(church, 1_000)
    lines = [pl(C.CHARGE, 1_000, 59, payment=pay)]
    summary = church.processor.add_payout(lines, arrival=date(2026, 11, 9))
    world.reconciler.pull_payouts(church.tenant_id, since=SINCE)
    assert stored(world, church, summary.payout_ref).reconcile_status.value == "matched"
    # The processor now reports the same payout differently. A changed date alone still
    # adds up, so only the comparison with the record sees it.
    church.processor.add_payout(
        lines, ref=summary.payout_ref, **{"arrival": date(2026, 11, 9), **change}
    )
    world.reconciler.pull_payouts(church.tenant_id, since=SINCE)
    payout = stored(world, church, summary.payout_ref)
    assert (payout.amount_cents, payout.arrival_date) == (941, date(2026, 11, 9))  # never change
    assert payout.reconcile_status.value == "mismatch"
    assert world.outbox.alerts() == [("deposit_mismatch", str(payout.id))]


def _in_transit_then_paid(
    world: World, church: Church, before: list, after: list, amount: int
) -> repository.StoredPayout:  # type: ignore[type-arg]
    """A payout first seen in transit with ``before``, then paid, reported with ``after``.
    The amount is the same both times, so only the lines differ."""
    summary = church.processor.add_payout(
        before, arrival=date(2026, 11, 10), amount=amount, status=PayoutStatus.IN_TRANSIT
    )
    world.reconciler.pull_payouts(church.tenant_id, since=SINCE)
    assert stored(world, church, summary.payout_ref).reconcile_status.value == "pending"
    church.processor.add_payout(
        after, arrival=date(2026, 11, 10), ref=summary.payout_ref, amount=amount
    )
    world.reconciler.pull_payouts(church.tenant_id, since=SINCE)
    return stored(world, church, summary.payout_ref)


def test_a_line_the_processor_now_reports_differently_is_a_mismatch(world: World) -> None:
    church = world.church()
    _, pay = world.gift(church, 1_000)
    first, fee = pl(C.CHARGE, 1_000, 59, payment=pay), pl(C.FEE, -10)
    # The new numbers add up to the same amount: only the comparison with the record sees it.
    changed = replace(first, fee_cents=SignedCents(58), net_cents=SignedCents(942))
    payout = _in_transit_then_paid(
        world,
        church,
        [first, fee],
        [changed, replace(fee, gross_cents=SignedCents(-11), net_cents=SignedCents(-11))],
        931,
    )
    assert payout.reconcile_status.value == "mismatch"
    with tenant_tx(world.pool, church.tenant_id) as conn:
        kept = repository.lines_of(conn, payout.id)[first.line_ref].line
    assert kept.fee_cents == 59  # the recorded line keeps its first numbers


def test_a_recorded_line_the_processor_no_longer_reports_is_a_mismatch(world: World) -> None:
    church = world.church()
    _, pay = world.gift(church, 1_000)
    charge, fee = pl(C.CHARGE, 1_000, 59, payment=pay), pl(C.FEE, 0)
    payout = _in_transit_then_paid(world, church, [charge, fee], [charge], 941)
    assert payout.reconcile_status.value == "mismatch"


def test_a_line_reported_under_a_second_payout_is_not_counted_again(world: World) -> None:
    church = world.church()
    _gift, pay = world.gift(church, 1_000)
    charge = pl(C.CHARGE, 1_000, 59, payment=pay)
    one = church.processor.add_payout([charge], arrival=date(2026, 11, 11))
    two = church.processor.add_payout([charge], arrival=date(2026, 11, 12))
    world.reconciler.pull_payouts(church.tenant_id, since=SINCE)
    assert stored(world, church, one.payout_ref).reconcile_status.value == "matched"
    second = stored(world, church, two.payout_ref)
    assert second.reconcile_status.value == "mismatch"
    assert links(world, church, second.id) == {}


def test_the_same_payment_on_two_lines_is_counted_once(world: World) -> None:
    church = world.church()
    _, pay = world.gift(church, 1_000)
    a, b = pl(C.CHARGE, 1_000, 59, payment=pay), pl(C.CHARGE, 1_000, 59, payment=pay)
    one = church.processor.add_payout([a], arrival=date(2026, 11, 13))
    two = church.processor.add_payout([b], arrival=date(2026, 11, 14))
    world.reconciler.pull_payouts(church.tenant_id, since=SINCE)
    assert stored(world, church, one.payout_ref).reconcile_status.value == "matched"
    assert stored(world, church, two.payout_ref).reconcile_status.value == "mismatch"


def test_another_churchs_gift_never_explains_a_line(world: World) -> None:
    mine, theirs = world.church(), world.church()
    _, their_payment = world.gift(theirs, 1_000)
    summary = mine.processor.add_payout(
        [pl(C.CHARGE, 1_000, 59, payment=their_payment)], arrival=date(2026, 11, 15)
    )
    world.reconciler.pull_payouts(mine.tenant_id, since=SINCE)
    payout = stored(world, mine, summary.payout_ref)
    assert payout.reconcile_status.value == "mismatch"
    with tenant_tx(world.pool, mine.tenant_id) as conn:
        verdict = world.reconciler.payout_verdict(conn, payout.id)
    assert verdict.lines[0].problem is LineProblem.NO_GIFT


def test_a_second_worker_does_nothing_while_one_holds_the_pull_lock(world: World) -> None:
    church = world.church()
    church.processor.add_payout([], arrival=date(2026, 11, 16))
    with world.pool.connection() as other:
        got = other.execute(ADVISORY_TRY_LOCK, (lock_text(LockName.PAYOUT_PULL, church.tenant_id),))
        assert got.fetchone() == (True,)
        assert world.reconciler.pull_payouts(church.tenant_id, since=SINCE) == 0
        assert church.processor.payout_calls == 0
        other.execute("select pg_advisory_unlock_all()")
    assert world.reconciler.pull_payouts(church.tenant_id, since=SINCE) == 1
    # The lock was given back: another pull can run.
    assert world.reconciler.pull_payouts(church.tenant_id, since=SINCE) == 0
    assert church.processor.payout_calls == 2


def test_a_payout_in_a_signed_month_is_refused_and_alerted(world: World) -> None:
    church = world.church()
    officer = world.officer(church)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        world.reconciler.sign_off_month(conn, NOV, by=officer, at=world.clock.now())
    _, pay = world.gift(church, 1_000)
    summary = church.processor.add_payout(
        [pl(C.CHARGE, 1_000, 59, payment=pay)], arrival=date(2026, 11, 20)
    )
    assert world.reconciler.pull_payouts(church.tenant_id, since=SINCE) == 0
    with tenant_tx(world.pool, church.tenant_id) as conn:
        assert repository.payout_by_ref(conn, summary.payout_ref) is None
    assert world.outbox.alerts() == [("deposit_mismatch", str(church.tenant_id))]


def test_a_month_signed_while_the_pull_runs_loses_only_that_payout(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    church = world.church()
    officer = world.officer(church)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        world.reconciler.sign_off_month(conn, NOV, by=officer, at=world.clock.now())
    church.processor.add_payout([], arrival=date(2026, 11, 21))
    later = church.processor.add_payout([], arrival=date(2026, 12, 1))
    # The sign-off lands between the check and the insert: the database refuses.
    monkeypatch.setattr(repository, "month_is_signed", lambda conn, month: False)
    assert world.reconciler.pull_payouts(church.tenant_id, since=SINCE) == 1
    assert stored(world, church, later.payout_ref).reconcile_status.value == "matched"
    assert ("deposit_mismatch", str(church.tenant_id)) in world.outbox.alerts()


def test_a_signed_months_payouts_are_left_alone(world: World) -> None:
    church = world.church()
    _, pay = world.gift(church, 1_000)
    lines = [pl(C.CHARGE, 1_000, 59, payment=pay)]
    summary = church.processor.add_payout(lines, arrival=date(2026, 11, 22))
    world.reconciler.pull_payouts(church.tenant_id, since=SINCE)
    officer = world.officer(church)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        world.reconciler.sign_off_month(conn, NOV, by=officer, at=world.clock.now())
    church.processor.add_payout(
        lines, arrival=date(2026, 11, 22), ref=summary.payout_ref, status=PayoutStatus.FAILED
    )
    assert world.reconciler.pull_payouts(church.tenant_id, since=SINCE) == 0
    payout = stored(world, church, summary.payout_ref)
    assert payout.processor_status is PayoutStatus.PAID
    assert payout.reconcile_status.value == "matched"
    assert world.outbox.sent == []  # not even tried: the database would have refused


def test_the_database_keeps_a_signed_months_lines_frozen(world: World) -> None:
    # What P08 relies on (D37): even P08's own writer cannot relink a signed month's line.
    church = world.church()
    _, pay = world.gift(church, 1_000)
    line = pl(C.CHARGE, 1_000, 59, payment=pay)
    church.processor.add_payout([line], arrival=date(2026, 11, 23))
    world.reconciler.pull_payouts(church.tenant_id, since=SINCE)
    officer = world.officer(church)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        world.reconciler.sign_off_month(conn, NOV, by=officer, at=world.clock.now())
    with pytest.raises(psycopg.errors.RaiseException), tenant_tx(world.pool, church.tenant_id) as c:
        repository.link_line(c, line.line_ref, gift_id=None, adjustment_id=None)


def test_pull_since_respects_the_date_asked(world: World) -> None:
    church = world.church()
    church.processor.add_payout([], arrival=date(2026, 9, 1))
    assert world.reconciler.pull_payouts(church.tenant_id, since=SINCE) == 0
    world.clock.advance(timedelta(days=1))
    assert world.reconciler.pull_payouts(church.tenant_id, since=date(2026, 8, 1)) == 1
