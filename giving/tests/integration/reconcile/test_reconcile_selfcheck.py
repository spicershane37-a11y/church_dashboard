# SPDX-License-Identifier: AGPL-3.0-or-later
"""The continuous self-check (ENGINEERING-STANDARDS M7): the ledger against itself and
against the processor, with an officer alert on failure.

Rows the program could never write (the database refuses them) are made here through a
superuser connection with the triggers switched off, to prove the self-check still finds a
row changed behind the program's back."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta

import psycopg
import pytest

from giving.contracts.provider import PaymentStatus
from giving.contracts.provider import PayoutLineCategory as C
from giving.core.ids import GiftId
from giving.core.money import Cents
from giving.db.tx import tenant_tx
from giving.reconcile import repository
from giving.reconcile.selfcheck import ADJUSTMENT_SETTLE, Finding, FindingCode
from tests.conftest import TestDatabase
from tests.fixtures.factories import insert_gift
from tests.integration.reconcile.conftest import Church, World, card_payment, pl

pytestmark = pytest.mark.db

SETTLED = ADJUSTMENT_SETTLE + timedelta(minutes=1)


def codes(world: World, church: Church) -> set[FindingCode]:
    return {f.code for f in world.reconciler.run_self_check(church.tenant_id).findings}


def test_a_healthy_church_passes_without_an_alert(world: World) -> None:
    church = world.church()
    gift, pay = world.gift(church, 1_000)
    world.adjust(church, gift, "refund", -1_000, "re_FAKE_whole")
    church.processor.add_payout(
        [
            pl(C.CHARGE, 1_000, 59, payment=pay),
            pl(C.REFUND, -1_000, payment=pay, source="re_FAKE_whole"),
        ],
        arrival=date(2026, 11, 3),
    )
    world.reconciler.pull_payouts(church.tenant_id, since=date(2026, 11, 1))
    world.clock.advance(SETTLED)
    assert world.reconciler.self_check(church.tenant_id) is True
    assert world.outbox.sent == []


def test_corrections_adding_up_to_more_than_the_gift_are_found_once_settled(
    world: World,
) -> None:
    # Review H3/L11: the database checks each adjustment alone; the sum is the self-check's.
    church = world.church()
    gift, _ = world.gift(church, 1_000)
    world.adjust(church, gift, "refund", -1_000, "re_FAKE_one")
    world.adjust(church, gift, "dispute", -1_000, "du_FAKE_two")
    # Corrections can arrive in any order: nothing is said while they may still be arriving.
    assert world.reconciler.self_check(church.tenant_id) is True
    world.clock.advance(SETTLED)
    report = world.reconciler.run_self_check(church.tenant_id)
    assert report.findings == (Finding(FindingCode.ADJUSTMENTS_EXCEED_GIFT, str(gift)),)
    assert world.outbox.alerts() == [("self_check_failed", str(church.tenant_id))]
    # One alert a day, however often it runs.
    world.reconciler.self_check(church.tenant_id)
    assert len(world.outbox.sent) == 1


def test_a_whole_refund_and_a_won_dispute_add_up_exactly(world: World) -> None:
    church = world.church()
    gift, _ = world.gift(church, 1_000)
    world.adjust(church, gift, "dispute", -1_000, "du_FAKE_won")
    world.adjust(church, gift, "dispute_reversal", 1_000, "du_FAKE_won")
    world.adjust(church, gift, "refund", -1_000, "re_FAKE_after")
    world.clock.advance(SETTLED)
    assert codes(world, church) == set()


def test_a_reversal_without_its_original_is_found_once_settled(world: World) -> None:
    church = world.church()
    gift, _ = world.gift(church, 1_000)
    world.adjust(church, gift, "refund_reversal", 400, "re_FAKE_orphan")
    assert codes(world, church) == set()
    world.clock.advance(SETTLED)
    assert codes(world, church) == {
        FindingCode.REVERSAL_EXCEEDS_ORIGINAL,
        FindingCode.ADJUSTMENTS_EXCEED_GIFT,
    }
    world.adjust(church, gift, "refund", -400, "re_FAKE_orphan")
    world.clock.advance(SETTLED)
    assert codes(world, church) == set()


@pytest.mark.parametrize(
    "change",
    [
        {"status": PaymentStatus.FAILED},
        {"status": PaymentStatus.PROCESSING},
        {"amount_cents": Cents(999)},
    ],
    ids=["failed", "processing", "amount"],
)
def test_a_gift_the_processor_disagrees_with_is_found(
    world: World, change: dict[str, object]
) -> None:
    church = world.church()
    gift, pay = world.gift(church, 1_000)
    church.processor.payments[pay] = card_payment(pay, 1_000, world.clock, **change)
    report = world.reconciler.run_self_check(church.tenant_id)
    assert report.findings == (Finding(FindingCode.PROCESSOR_DISAGREES, str(gift)),)


def test_a_bank_return_the_ledger_has_not_recorded_is_found(world: World) -> None:
    church = world.church()
    gift, pay = world.gift(church, 1_000)
    church.processor.payments[pay] = card_payment(
        pay, 1_000, world.clock, returned_after_success=True
    )
    assert codes(world, church) == {FindingCode.RETURN_NOT_RECORDED}
    world.adjust(church, gift, "return", -1_000, pay)
    assert codes(world, church) == set()


def test_an_unreachable_processor_fails_the_check_without_alarming(world: World) -> None:
    church = world.church()
    world.gift(church, 1_000)
    world.gift(church, 2_000)
    church.processor.unreachable = True
    report = world.reconciler.run_self_check(church.tenant_id)
    assert not report.ok
    assert not report.alarming
    assert report.findings == (Finding(FindingCode.PROCESSOR_UNREACHABLE, str(church.account_id)),)
    assert world.outbox.sent == []


def test_an_account_the_factory_cannot_open_is_reported(world: World) -> None:
    church = world.church()
    world.gift(church, 1_000)
    world.gift(church, 2_000)
    del world.factory.processors[church.account_id]
    assert codes(world, church) == {FindingCode.PROCESSOR_UNREACHABLE}


def test_a_payout_never_pulled_is_found_once_it_is_a_day_old(world: World) -> None:
    church = world.church()
    summary = church.processor.add_payout(
        [], arrival=date(2026, 12, 1), created_at=world.clock.now() - timedelta(hours=1)
    )
    assert codes(world, church) == set()
    world.clock.advance(timedelta(hours=24))
    report = world.reconciler.run_self_check(church.tenant_id)
    assert report.findings == (Finding(FindingCode.PAYOUT_NOT_RECORDED, summary.payout_ref),)


def test_a_payout_the_processor_now_reports_differently_is_found(world: World) -> None:
    church = world.church()
    summary = church.processor.add_payout([], arrival=date(2026, 11, 20))
    world.reconciler.pull_payouts(church.tenant_id, since=date(2026, 11, 1))
    church.processor.add_payout([], arrival=date(2026, 11, 21), ref=summary.payout_ref)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        stored = repository.payout_by_ref(conn, summary.payout_ref)
    assert stored is not None
    report = world.reconciler.run_self_check(church.tenant_id)
    assert report.findings == (Finding(FindingCode.PAYOUT_DIFFERS, str(stored.id)),)


def test_without_an_active_account_payouts_are_not_compared(world: World) -> None:
    church = world.church()
    church.processor.add_payout(
        [], arrival=date(2026, 11, 2), created_at=datetime(2026, 11, 1, tzinfo=UTC)
    )
    assert codes(world, church) == {FindingCode.PAYOUT_NOT_RECORDED}
    world.factory.no_active.add(church.tenant_id)
    assert codes(world, church) == set()


# --- Rows changed behind the program's back -------------------------------------------------


def _tamper(test_db: TestDatabase, sql: str, params: tuple[object, ...]) -> None:
    with psycopg.connect(test_db.admin_url) as admin:
        admin.execute("set local session_replication_role = replica")
        admin.execute(sql, params)


def _status_without_event(world: World, church: Church, db: TestDatabase) -> str:
    with tenant_tx(world.pool, church.tenant_id) as conn:
        gift = insert_gift(conn, church.tenant_id, church.giver_id, church.fund_id, world.clock)
    _tamper(db, "update gifts set status = 'cancelled' where id = %s", (gift,))
    return str(gift)


def _event_renumbered(world: World, church: Church, db: TestDatabase) -> str:
    gift, _ = world.gift(church, 1_000)
    _tamper(db, "update gift_events set seq = seq + 10 where gift_id = %s and seq = 2", (gift,))
    return str(gift)


def _adjustment_on_a_created_gift(world: World, church: Church, db: TestDatabase) -> str:
    now = world.clock.now()
    with tenant_tx(world.pool, church.tenant_id) as conn:
        gift = insert_gift(conn, church.tenant_id, church.giver_id, church.fund_id, world.clock)
    with psycopg.connect(db.admin_url) as admin:
        admin.execute("set local session_replication_role = replica")
        row = admin.execute(
            "insert into adjustments (tenant_id, gift_id, kind, amount_cents, processor_ref,"
            " occurred_at, recorded_at, effective_date)"
            " values (%s, %s, 'refund', -1, 're_FAKE_bad', %s, %s, %s) returning id",
            (church.tenant_id, gift, now, now, now.date()),
        ).fetchone()
    assert row is not None
    return str(row[0])


def _matched_payout(world: World, church: Church) -> tuple[GiftId, str, str]:
    gift, pay = world.gift(church, 1_000)
    charge, fee = pl(C.CHARGE, 1_000, 59, payment=pay), pl(C.FEE, -5)
    summary = church.processor.add_payout([charge, fee], arrival=date(2026, 11, 25))
    world.reconciler.pull_payouts(church.tenant_id, since=date(2026, 11, 1))
    return gift, summary.payout_ref, fee.line_ref


def _payout_amount_changed(world: World, church: Church, db: TestDatabase) -> str:
    _, ref, _ = _matched_payout(world, church)
    _tamper(
        db,
        "update payouts set amount_cents = amount_cents + 1 where processor_payout_ref = %s",
        (ref,),
    )
    with tenant_tx(world.pool, church.tenant_id) as conn:
        stored = repository.payout_by_ref(conn, ref)
    assert stored is not None
    church.processor.add_payout(
        [], arrival=stored.arrival_date, ref=ref, amount=stored.amount_cents
    )
    return str(stored.id)


def _gift_linked_twice(world: World, church: Church, db: TestDatabase) -> str:
    gift, _, fee_ref = _matched_payout(world, church)
    _tamper(db, "update payout_lines set gift_id = %s where processor_ref = %s", (gift, fee_ref))
    return str(gift)


def _line_linked_to_another_gift(world: World, church: Church, db: TestDatabase) -> str:
    _, ref, _ = _matched_payout(world, church)
    other, _ = world.gift(church, 1_000)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        row = conn.execute(
            "select l.id from payout_lines l join payouts p on p.id = l.payout_id"
            " where p.processor_payout_ref = %s and l.category = 'charge'",
            (ref,),
        ).fetchone()
    assert row is not None
    _tamper(db, "update payout_lines set gift_id = %s where id = %s", (other, row[0]))
    return str(row[0])


@pytest.mark.parametrize(
    ("tamper", "code"),
    [
        (_status_without_event, FindingCode.GIFT_STATUS_NOT_LATEST_EVENT),
        (_event_renumbered, FindingCode.GIFT_EVENTS_BROKEN),
        (_adjustment_on_a_created_gift, FindingCode.ADJUSTMENT_ON_UNSUCCEEDED_GIFT),
        (_payout_amount_changed, FindingCode.MATCHED_PAYOUT_DOES_NOT_ADD_UP),
        (_gift_linked_twice, FindingCode.COUNTED_TWICE),
        (_line_linked_to_another_gift, FindingCode.LINE_LINK_WRONG),
    ],
    ids=lambda v: getattr(v, "value", getattr(v, "__name__", "")),
)
def test_a_row_changed_behind_the_programs_back_is_found(
    world: World,
    test_db: TestDatabase,
    tamper: Callable[[World, Church, TestDatabase], str],
    code: FindingCode,
) -> None:
    church = world.church()
    subject = tamper(world, church, test_db)
    report = world.reconciler.run_self_check(church.tenant_id)
    assert Finding(code, subject) in report.findings
    assert ("self_check_failed", str(church.tenant_id)) in world.outbox.alerts()
