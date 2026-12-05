# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pulling payouts and matching them to the ledger, to the cent, in the database
(PLAN 6.5; ENGINEERING-STANDARDS M7; BUILD P08)."""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import psycopg
import pytest

from giving.contracts.provider import PayoutLineCategory as C
from giving.contracts.provider import PayoutStatus, PayoutSummary
from giving.contracts.reasons import LineAcknowledgement, UnmatchedReason, UnmatchedResolution
from giving.contracts.scheduler import ADVISORY_TRY_LOCK, LockName, lock_text
from giving.contracts.stuck import SET_ASIDE_AFTER_TRIES, StuckKind
from giving.core.ids import PayoutId
from giving.core.money import Cents, SignedCents
from giving.db.stuck import stuck_items
from giving.db.tx import tenant_tx
from giving.ledger import Ledger
from giving.reconcile import repository
from giving.reconcile.matching import LineProblem, PayoutProblem
from giving.reconcile.selfcheck import Finding, FindingCode
from giving.reconcile.service import PULL_LOOKBACK_LIMIT
from giving.vault import open_sealed, seal
from tests.conftest import TestDatabase
from tests.integration.reconcile.conftest import Church, World, pl
from tests.integration.reconcile.test_reconcile_selfcheck import open_transactions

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
    own_line = replace(pl(C.PAYOUT, -total), payout_ref=summary.payout_ref)
    church.processor.lines[summary.payout_ref].append(own_line)

    assert world.reconciler.pull_payouts(church.tenant_id, since=SINCE) == 1

    payout = stored(world, church, summary.payout_ref)
    # The two fee lines are not billed separately: an officer must accept them (review F8).
    assert payout.reconcile_status.value == "mismatch"
    assert payout.amount_cents == total
    with tenant_tx(world.pool, church.tenant_id) as conn:
        verdict = world.reconciler.payout_verdict(conn, payout.id)
        fees = [
            repository.line_by_ref(conn, m.line_ref)
            for m in verdict.problem_lines
            if m.problem is LineProblem.FEE_NOT_EXPLAINED
        ]
    assert len(fees) == 2
    officer = world.officer(church)
    for fee in fees:
        assert fee is not None
        with tenant_tx(world.pool, church.tenant_id) as conn:
            world.reconciler.acknowledge_line(
                conn,
                fee.id,
                code=LineAcknowledgement.PROCESSOR_ADJUSTMENT,
                note_sealed=b"sealed-note",
                by=world.acting(church, officer),
                at=world.clock.now(),
            )
    payout = stored(world, church, summary.payout_ref)
    assert payout.reconcile_status.value == "matched"
    linked = links(world, church, payout.id)
    assert len(linked) == 13
    assert {g for g, _ in linked.values() if g} == set(gifts)
    assert {a for _, a in linked.values() if a} == set(adjustments)
    assert world.outbox.alerts() == [("deposit_mismatch", str(payout.id))]
    # Pulling again finds nothing new and writes nothing twice.
    assert world.reconciler.pull_payouts(church.tenant_id, since=SINCE) == 0
    assert len(links(world, church, payout.id)) == 13
    assert stored(world, church, summary.payout_ref).reconcile_status.value == "matched"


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


def signed_november(world: World, church: Church) -> None:
    world.settle(church)
    officer = world.officer(church)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        world.reconciler.sign_off_month(conn, NOV, by=officer, at=world.clock.now())


def test_a_payout_in_a_signed_month_is_refused_and_alerted(world: World) -> None:
    church = world.church()
    signed_november(world, church)
    _, pay = world.gift(church, 1_000)
    summary = church.processor.add_payout(
        [pl(C.CHARGE, 1_000, 59, payment=pay)], arrival=date(2026, 11, 20)
    )
    assert world.reconciler.pull_payouts(church.tenant_id, since=SINCE) == 0
    with tenant_tx(world.pool, church.tenant_id) as conn:
        assert repository.payout_by_ref(conn, summary.payout_ref) is None
        assert not stuck_items.is_set_aside(
            conn, kind=StuckKind.PAYOUT, subject_id=summary.payout_ref
        )
    assert world.outbox.alerts() == [("deposit_mismatch", summary.payout_ref)]


def test_a_payout_refused_again_and_again_is_set_aside_once_and_skipped(world: World) -> None:
    # R2: counted each day, alerted the first time and once when set aside, then skipped
    # (and reported by the self-check every day: test_reconcile_selfcheck).
    church = world.church()
    signed_november(world, church)
    summary = church.processor.add_payout([], arrival=date(2026, 11, 20))
    for _ in range(SET_ASIDE_AFTER_TRIES + 2):
        world.clock.advance(timedelta(days=1))
        world.reconciler.pull_payouts(church.tenant_id, since=SINCE)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        assert stuck_items.is_set_aside(conn, kind=StuckKind.PAYOUT, subject_id=summary.payout_ref)
        row = conn.execute(
            "select tries from stuck_items where subject_id = %s", (summary.payout_ref,)
        )
        assert row.fetchone() == (SET_ASIDE_AFTER_TRIES,)
    assert world.outbox.alerts() == [
        ("deposit_mismatch", summary.payout_ref),
        ("item_set_aside", summary.payout_ref),
    ]


def test_a_month_signed_while_the_pull_runs_loses_only_that_payout(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    church = world.church()
    signed_november(world, church)
    lost = church.processor.add_payout([], arrival=date(2026, 11, 21))
    later = church.processor.add_payout([], arrival=date(2026, 12, 1))
    # The sign-off lands between the check and the insert: the database refuses.
    monkeypatch.setattr(repository, "signed_months", lambda conn: frozenset())
    monkeypatch.setattr(repository, "month_is_signed", lambda conn, month: False)
    assert world.reconciler.pull_payouts(church.tenant_id, since=SINCE) == 1
    assert stored(world, church, later.payout_ref).reconcile_status.value == "matched"
    assert world.outbox.alerts() == [("deposit_mismatch", lost.payout_ref)]
    with tenant_tx(world.pool, church.tenant_id) as conn:
        row = conn.execute(
            "select last_error_code from stuck_items where subject_id = %s", (lost.payout_ref,)
        )
        assert row.fetchone() == ("signed_month",)


def test_a_payout_that_fails_after_its_month_is_signed_is_flagged(world: World) -> None:
    # Review F1, decision 8: the signed month never changes, but the change is recorded,
    # alerted and audited once, and the self-check reports it until an officer answers.
    church = world.church()
    _, pay = world.gift(church, 1_000)
    lines = [pl(C.CHARGE, 1_000, 59, payment=pay)]
    summary = church.processor.add_payout(lines, arrival=date(2026, 11, 22))
    world.reconciler.pull_payouts(church.tenant_id, since=SINCE)
    signed_november(world, church)
    church.processor.add_payout(
        lines, arrival=date(2026, 11, 22), ref=summary.payout_ref, status=PayoutStatus.FAILED
    )
    assert world.reconciler.pull_payouts(church.tenant_id, since=SINCE) == 1
    payout = stored(world, church, summary.payout_ref)
    assert payout.processor_status is PayoutStatus.PAID  # the signed month is frozen
    assert payout.reconcile_status.value == "matched"
    assert world.outbox.alerts() == [("payout_reopened", str(payout.id))]
    with tenant_tx(world.pool, church.tenant_id) as conn:
        changes = conn.execute(
            "select from_status, to_status, ack_code from payout_status_changes"
        ).fetchall()
        audit = conn.execute(
            "select action, actor_id, data::text from audit_log where action = 'payout.reopened'"
        ).fetchall()
    assert changes == [("paid", "failed", None)]
    assert [(a, b, json.loads(c)) for a, b, c in audit] == [
        (
            "payout.reopened",
            "reconcile",
            {
                "payout_id": str(payout.id),
                "month": "2026-11-01",
                "from_status": "paid",
                "to_status": "failed",
            },
        )
    ]
    # Once only: the next pull records, alerts and audits nothing more.
    assert world.reconciler.pull_payouts(church.tenant_id, since=SINCE) == 0
    assert len(world.outbox.sent) == 1
    report = world.reconciler.run_self_check(church.tenant_id)
    assert report.findings == (Finding(FindingCode.PAYOUT_REOPENED, changes_id(world, church)),)
    # And back to paid: a second change, from the latest known status.
    church.processor.add_payout(lines, arrival=date(2026, 11, 22), ref=summary.payout_ref)
    assert world.reconciler.pull_payouts(church.tenant_id, since=SINCE) == 1
    with tenant_tx(world.pool, church.tenant_id) as conn:
        rows = conn.execute(
            "select from_status, to_status from payout_status_changes order by seen_at"
        ).fetchall()
    assert rows == [("paid", "failed"), ("failed", "paid")]
    # Failed once more: that change is already on record, so nothing new is written, alerted
    # or audited, on any day (the self-check still sees the status differ).
    world.clock.advance(timedelta(days=1))
    church.processor.add_payout(
        lines, arrival=date(2026, 11, 22), ref=summary.payout_ref, status=PayoutStatus.FAILED
    )
    assert world.reconciler.pull_payouts(church.tenant_id, since=SINCE) == 0
    with tenant_tx(world.pool, church.tenant_id) as conn:
        entries = conn.execute(
            "select count(*) from audit_log where action = 'payout.reopened'"
        ).fetchone()
    assert entries == (2,)
    assert Finding(FindingCode.PAYOUT_DIFFERS, str(payout.id)) in (
        world.reconciler.run_self_check(church.tenant_id).findings
    )


def changes_id(world: World, church: Church) -> str:
    with tenant_tx(world.pool, church.tenant_id) as conn:
        row = conn.execute("select id from payout_status_changes").fetchone()
    assert row is not None
    return str(row[0])


def test_the_database_keeps_a_signed_months_lines_frozen(world: World) -> None:
    # What P08 relies on (D37): even P08's own writer cannot relink a signed month's line.
    church = world.church()
    _, pay = world.gift(church, 1_000)
    line = pl(C.CHARGE, 1_000, 59, payment=pay)
    church.processor.add_payout([line], arrival=date(2026, 11, 23))
    world.reconciler.pull_payouts(church.tenant_id, since=SINCE)
    signed_november(world, church)
    with pytest.raises(psycopg.errors.RaiseException), tenant_tx(world.pool, church.tenant_id) as c:
        repository.link_line(c, line.line_ref, gift_id=None, adjustment_id=None)


def test_pull_since_respects_the_date_asked(world: World) -> None:
    church = world.church()
    church.processor.add_payout([], arrival=date(2026, 9, 1))
    assert world.reconciler.pull_payouts(church.tenant_id, since=SINCE) == 0
    world.clock.advance(timedelta(days=1))
    assert world.reconciler.pull_payouts(church.tenant_id, since=date(2026, 8, 1)) == 1


# --- After the review --------------------------------------------------------------------------


def test_a_matched_payout_that_later_fails_is_checked_again(world: World) -> None:
    # Review F11 (removal 15): the same amount, date and lines, but no longer paid.
    church = world.church()
    _, pay = world.gift(church, 1_000)
    lines = [pl(C.CHARGE, 1_000, 59, payment=pay)]
    summary = church.processor.add_payout(lines, arrival=date(2026, 11, 9))
    world.reconciler.pull_payouts(church.tenant_id, since=SINCE)
    assert stored(world, church, summary.payout_ref).reconcile_status.value == "matched"
    church.processor.add_payout(
        lines, arrival=date(2026, 11, 9), ref=summary.payout_ref, status=PayoutStatus.FAILED
    )
    assert world.reconciler.pull_payouts(church.tenant_id, since=SINCE) == 1
    payout = stored(world, church, summary.payout_ref)
    assert (payout.processor_status, payout.reconcile_status.value) == (
        PayoutStatus.FAILED,
        "mismatch",
    )


def test_a_matched_payout_whose_lines_the_processor_now_reports_differently_is_rechecked(
    world: World,
) -> None:
    # Review F14: same amount, date and status, but another set of lines.
    church = world.church()
    _, pay = world.gift(church, 1_000)
    charge = pl(C.CHARGE, 1_000, 59, payment=pay)
    summary = church.processor.add_payout([charge], arrival=date(2026, 11, 9))
    world.reconciler.pull_payouts(church.tenant_id, since=SINCE)
    fee, extra = pl(C.FEE, -5, billed_separately=True), pl(C.FEE, 5, billed_separately=True)
    church.processor.add_payout(
        [charge, fee, extra], arrival=date(2026, 11, 9), ref=summary.payout_ref
    )
    assert world.reconciler.pull_payouts(church.tenant_id, since=SINCE) == 1
    payout = stored(world, church, summary.payout_ref)
    assert payout.reconcile_status.value == "matched"  # the new lines are explained
    assert len(links(world, church, payout.id)) == 3
    # A line dropped by the processor afterwards is seen at once.
    church.processor.add_payout(
        [charge, fee], arrival=date(2026, 11, 9), ref=summary.payout_ref, amount=941
    )
    assert world.reconciler.pull_payouts(church.tenant_id, since=SINCE) == 1
    assert stored(world, church, summary.payout_ref).reconcile_status.value == "mismatch"


def test_a_mismatch_is_alerted_when_it_changes_not_every_day(world: World) -> None:
    # Review F7.
    church = world.church()
    _, pay = world.gift(church, 1_000)
    summary = church.processor.add_payout(
        [pl(C.CHARGE, 1_000, 59, payment=pay)], arrival=date(2026, 11, 4), amount=940
    )
    for _ in range(3):
        world.reconciler.pull_payouts(church.tenant_id, since=SINCE)
        world.clock.advance(timedelta(days=1))
    payout = stored(world, church, summary.payout_ref)
    assert world.outbox.alerts() == [("deposit_mismatch", str(payout.id))]
    # Off by another amount now: a new verdict, a new alert.
    church.processor.add_payout(
        [pl(C.CHARGE, 1_000, 59, payment=pay), pl(C.FEE, -2, billed_separately=True)],
        arrival=date(2026, 11, 4),
        ref=summary.payout_ref,
        amount=940,
    )
    world.reconciler.pull_payouts(church.tenant_id, since=SINCE)
    assert len(world.outbox.alerts()) == 2


def test_the_look_back_to_open_payouts_is_capped(world: World) -> None:
    # Review F7: an old open payout no longer drags every pull back to it.
    church = world.church()
    church.processor.add_payout([], arrival=date(2026, 9, 1), amount=5)  # never adds up
    world.reconciler.pull_payouts(church.tenant_id, since=date(2026, 8, 1))
    asked: list[date] = []
    listing = church.processor.list_payouts

    def spy(since: date) -> Iterable[PayoutSummary]:
        asked.append(since)
        return listing(since)

    church.processor.list_payouts = spy  # type: ignore[method-assign]
    world.reconciler.pull_payouts(church.tenant_id, since=date(2026, 11, 1))
    world.clock.set(datetime(2026, 9, 1, 12, tzinfo=UTC) + PULL_LOOKBACK_LIMIT + timedelta(days=2))
    world.reconciler.pull_payouts(church.tenant_id, since=date(2026, 11, 1))
    assert asked == [date(2026, 9, 1), date(2026, 11, 1)]


def test_no_transaction_is_open_while_payouts_are_fetched(
    world: World, test_db: TestDatabase
) -> None:
    # R5, review F7.
    church = world.church()
    church.processor.add_payout([], arrival=date(2026, 11, 20))
    seen: list[int] = []
    church.processor.on_call.append(lambda: seen.append(open_transactions(test_db)))
    world.reconciler.pull_payouts(church.tenant_id, since=SINCE)
    assert seen == [0, 0]  # list_payouts and list_payout_lines


def test_one_payout_that_cannot_be_listed_does_not_stop_the_others(world: World) -> None:
    # R2: counted and alerted; the rest recorded; resolved when it works again.
    church = world.church()
    bad = church.processor.add_payout([], arrival=date(2026, 11, 20))
    good = church.processor.add_payout([], arrival=date(2026, 11, 21))
    church.processor.unlistable.add(bad.payout_ref)
    assert world.reconciler.pull_payouts(church.tenant_id, since=SINCE) == 1
    assert stored(world, church, good.payout_ref).reconcile_status.value == "matched"
    assert world.outbox.alerts() == [("deposit_mismatch", bad.payout_ref)]
    with tenant_tx(world.pool, church.tenant_id) as conn:
        row = conn.execute(
            "select status, last_error_code from stuck_items where subject_id = %s",
            (bad.payout_ref,),
        ).fetchone()
    assert row == ("failing", "provider_error")
    church.processor.unlistable.clear()
    assert world.reconciler.pull_payouts(church.tenant_id, since=SINCE) == 1
    with tenant_tx(world.pool, church.tenant_id) as conn:
        row = conn.execute(
            "select status from stuck_items where subject_id = %s", (bad.payout_ref,)
        ).fetchone()
    assert row == ("resolved",)


def test_a_replaced_account_is_still_pulled(world: World, test_db: TestDatabase) -> None:
    # Contract-gaps 37: every non-pending account, not only the active one.
    church = world.church()
    old = church.processor.add_payout([], arrival=date(2026, 11, 2))
    with psycopg.connect(test_db.admin_url) as admin:
        admin.execute("set local session_replication_role = replica")
        admin.execute(
            "update provider_accounts set status = 'disabled' where id = %s", (church.account_id,)
        )
    assert world.reconciler.pull_payouts(church.tenant_id, since=SINCE) == 1
    assert stored(world, church, old.payout_ref).reconcile_status.value == "matched"
    with psycopg.connect(test_db.admin_url) as admin:
        admin.execute("set local session_replication_role = replica")
        admin.execute(
            "update provider_accounts set status = 'pending' where id = %s", (church.account_id,)
        )
    church.processor.add_payout([], arrival=date(2026, 11, 3))
    assert world.reconciler.pull_payouts(church.tenant_id, since=SINCE) == 0  # not visited


def test_an_account_that_cannot_be_read_is_counted_and_set_aside(world: World) -> None:
    # R2: an account the processor will not answer for, or the factory cannot open.
    church = world.church()
    church.processor.unreachable = True
    assert world.reconciler.pull_payouts(church.tenant_id, since=SINCE) == 0
    subject = f"account:{church.account_id}"
    assert world.outbox.alerts() == [("deposit_mismatch", str(church.account_id))]
    church.processor.unreachable = False
    world.factory.unopenable.add(church.account_id)
    for _ in range(SET_ASIDE_AFTER_TRIES):
        world.clock.advance(timedelta(days=1))
        assert world.reconciler.pull_payouts(church.tenant_id, since=SINCE) == 0
    account = str(church.account_id)
    assert world.outbox.alerts() == [("deposit_mismatch", account), ("item_set_aside", account)]
    with tenant_tx(world.pool, church.tenant_id) as conn:
        assert stuck_items.is_set_aside(conn, kind=StuckKind.PAYOUT, subject_id=subject)
        tries = conn.execute("select tries from stuck_items where subject_id = %s", (subject,))
        assert tries.fetchone() == (SET_ASIDE_AFTER_TRIES,)  # skipped once set aside


def test_a_resolved_duplicate_payment_explains_one_charge_of_its_amount_in_the_database(
    world: World,
) -> None:
    # Review F2 against the real ledger's unmatched payments.
    church = world.church()
    officer = world.officer(church)
    ledger = Ledger(seal=seal, open_sealed=open_sealed)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        ledger.record_unmatched_payment(
            conn,
            provider_account_id=church.account_id,
            payment_ref="pi_FAKE_tab2",
            amount_cents=Cents(5_000),
            claimed_gift_id=None,
            reason=UnmatchedReason.UNKNOWN_REFERENCE,
            at=world.clock.now(),
        )
        ledger.resolve_unmatched_payment(
            conn,
            "pi_FAKE_tab2",
            resolution=UnmatchedResolution.REFUNDED_BY_CHURCH,
            by=officer,
            at=world.clock.now(),
        )
    first = church.processor.add_payout(
        [pl(C.CHARGE, 5_000, 175, payment="pi_FAKE_tab2")], arrival=date(2026, 11, 5)
    )
    twice = church.processor.add_payout(
        [pl(C.CHARGE, 5_000, 175, payment="pi_FAKE_tab2")], arrival=date(2026, 11, 6)
    )
    big = church.processor.add_payout(
        [pl(C.CHARGE, 99_999, 175, payment="pi_FAKE_tab2")], arrival=date(2026, 11, 7)
    )
    world.reconciler.pull_payouts(church.tenant_id, since=SINCE)
    assert stored(world, church, first.payout_ref).reconcile_status.value == "matched"
    assert stored(world, church, twice.payout_ref).reconcile_status.value == "mismatch"
    assert stored(world, church, big.payout_ref).reconcile_status.value == "mismatch"
    with tenant_tx(world.pool, church.tenant_id) as conn:
        again = world.reconciler.payout_verdict(conn, stored(world, church, first.payout_ref).id)
    assert again.status.value == "matched"  # worked out again from the rows: still the first


def test_a_failed_payout_resent_in_a_later_one_matches_both_once_acknowledged(
    world: World,
) -> None:
    # Review F4: the failed payout is acknowledged by its own line; the payout carrying the
    # money again is explained by the recorded failed payout.
    church = world.church()
    officer = world.officer(church)
    _, pay = world.gift(church, 1_000)
    failed = church.processor.add_payout(
        [pl(C.CHARGE, 1_000, 59, payment=pay)],
        arrival=date(2026, 11, 3),
        status=PayoutStatus.FAILED,
    )
    own_line = replace(pl(C.PAYOUT, -941), payout_ref=failed.payout_ref)
    church.processor.lines[failed.payout_ref].append(own_line)
    resent = church.processor.add_payout(
        [pl(C.PAYOUT_REVERSAL, 941, source=failed.payout_ref)], arrival=date(2026, 11, 6)
    )
    world.reconciler.pull_payouts(church.tenant_id, since=SINCE)
    assert stored(world, church, failed.payout_ref).reconcile_status.value == "mismatch"
    assert stored(world, church, resent.payout_ref).reconcile_status.value == "matched"
    with tenant_tx(world.pool, church.tenant_id) as conn:
        line = repository.line_by_ref(conn, own_line.line_ref)
        assert line is not None
        world.reconciler.acknowledge_line(
            conn,
            line.id,
            code=LineAcknowledgement.PAYOUT_FAILED,
            note_sealed=b"sealed-note",
            by=world.acting(church, officer),
            at=world.clock.now(),
        )
    assert stored(world, church, failed.payout_ref).reconcile_status.value == "matched"
    # The same money re-sent again in a third payout is counted once only.
    third = church.processor.add_payout(
        [pl(C.PAYOUT_REVERSAL, 941, source=failed.payout_ref)], arrival=date(2026, 11, 8)
    )
    world.reconciler.pull_payouts(church.tenant_id, since=SINCE)
    assert stored(world, church, third.payout_ref).reconcile_status.value == "mismatch"


def test_a_reversal_naming_no_payout_of_ours_is_a_mismatch(world: World) -> None:
    church = world.church()
    summary = church.processor.add_payout(
        [pl(C.PAYOUT_REVERSAL, 941, source="po_FAKE_never_ours")], arrival=date(2026, 11, 6)
    )
    world.reconciler.pull_payouts(church.tenant_id, since=SINCE)
    payout = stored(world, church, summary.payout_ref)
    assert payout.reconcile_status.value == "mismatch"
    with tenant_tx(world.pool, church.tenant_id) as conn:
        verdict = world.reconciler.payout_verdict(conn, payout.id)
    assert [m.problem for m in verdict.lines] == [LineProblem.NO_FAILED_PAYOUT]


def test_a_payout_the_processor_moves_into_a_signed_month_is_a_mismatch(world: World) -> None:
    # Recorded in December; the processor now dates it in November, already signed. The
    # record never changes; it is judged with its recorded lines and the facts changed.
    church = world.church()
    summary = church.processor.add_payout([], arrival=date(2026, 12, 2))
    signed_november(world, church)
    church.processor.add_payout([], arrival=date(2026, 11, 30), ref=summary.payout_ref)
    assert world.reconciler.pull_payouts(church.tenant_id, since=SINCE) == 1
    payout = stored(world, church, summary.payout_ref)
    assert (payout.arrival_date, payout.reconcile_status.value) == (date(2026, 12, 2), "mismatch")
