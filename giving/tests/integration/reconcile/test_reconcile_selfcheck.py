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

from giving.contracts.provider import PaymentStatus, PayoutStatus
from giving.contracts.provider import PayoutLineCategory as C
from giving.contracts.stuck import SET_ASIDE_AFTER_TRIES, StuckKind
from giving.core.ids import GiftId
from giving.core.money import Cents
from giving.db.stuck import stuck_items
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
    world.factory.unopenable.add(church.account_id)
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


def _account_status(db: TestDatabase, account: object, status: str) -> None:
    _tamper(db, "update provider_accounts set status = %s where id = %s", (status, account))


def test_a_replaced_accounts_payouts_are_still_compared_a_pending_ones_not(
    world: World, test_db: TestDatabase
) -> None:
    # Contract-gaps 37: every non-pending account, not only the active one.
    church = world.church()
    church.processor.add_payout(
        [], arrival=date(2026, 11, 2), created_at=datetime(2026, 11, 1, tzinfo=UTC)
    )
    assert codes(world, church) == {FindingCode.PAYOUT_NOT_RECORDED}
    _account_status(test_db, church.account_id, "disabled")
    assert codes(world, church) == {FindingCode.PAYOUT_NOT_RECORDED}
    _account_status(test_db, church.account_id, "pending")
    assert codes(world, church) == set()


def test_a_signed_months_payout_whose_status_differs_is_found(
    world: World, test_db: TestDatabase
) -> None:
    # Review F1: the self-check compares the status too. The pull records the change
    # (test_reconcile_payouts); here the processor changed after the last pull.
    church = world.church()
    summary = church.processor.add_payout([], arrival=date(2026, 11, 20))
    world.settle(church)
    officer = world.officer(church)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        world.reconciler.sign_off_month(conn, date(2026, 11, 1), by=officer, at=world.clock.now())
        stored = repository.payout_by_ref(conn, summary.payout_ref)
    assert stored is not None
    church.processor.add_payout(
        [], arrival=date(2026, 11, 20), ref=summary.payout_ref, status=PayoutStatus.FAILED
    )
    report = world.reconciler.run_self_check(church.tenant_id)
    assert Finding(FindingCode.PAYOUT_DIFFERS, str(stored.id)) in report.findings
    assert report.alarming


def test_an_unsigned_payout_the_processor_now_says_failed_is_found(world: World) -> None:
    church = world.church()
    summary = church.processor.add_payout([], arrival=date(2026, 11, 20))
    world.reconciler.pull_payouts(church.tenant_id, since=date(2026, 11, 1))
    # A payout paid on to in transit is the processor's normal course: not a finding.
    church.processor.add_payout(
        [], arrival=date(2026, 11, 20), ref=summary.payout_ref, status=PayoutStatus.IN_TRANSIT
    )
    assert codes(world, church) == set()
    church.processor.add_payout(
        [], arrival=date(2026, 11, 20), ref=summary.payout_ref, status=PayoutStatus.FAILED
    )
    assert codes(world, church) == {FindingCode.PAYOUT_DIFFERS}


def open_transactions(test_db: TestDatabase) -> int:
    """How many of the program's connections sit inside a transaction right now."""
    with psycopg.connect(test_db.admin_url, autocommit=True) as admin:
        row = admin.execute(
            "select count(*) from pg_stat_activity where datname = current_database()"
            " and usename = 'giving_app' and state like 'idle in transaction%'"
        ).fetchone()
    assert row is not None
    return int(row[0])


def test_no_transaction_is_open_while_the_processor_is_called(
    world: World, test_db: TestDatabase
) -> None:
    # R5: the self-check reads, calls with no transaction open, then compares.
    church = world.church()
    world.gift(church, 1_000)
    church.processor.add_payout([], arrival=date(2026, 11, 20))
    seen: list[int] = []
    church.processor.on_call.append(lambda: seen.append(open_transactions(test_db)))
    world.reconciler.run_self_check(church.tenant_id)
    assert seen == [0, 0]  # fetch_payment and list_payouts


def test_what_waits_for_a_person_is_counted_every_day(world: World, test_db: TestDatabase) -> None:
    # R1: failed processor events, items set aside and unanswered status changes alarm
    # every day; a mismatched payout counts quietly (it was alerted when it changed).
    church = world.church()
    with tenant_tx(world.pool, church.tenant_id) as conn:
        event = conn.execute(
            "insert into provider_events (tenant_id, provider_account_id, event_id, type,"
            " object_kind, object_ref, livemode, created_at, received_at, outcome, tries)"
            " values (%s, %s, 'evt_FAKE_bad', 'charge.updated', 'payment', 'pi_FAKE_bad',"
            " false, %s, %s, 'failed', 5) returning id",
            (church.tenant_id, church.account_id, world.clock.now(), world.clock.now()),
        ).fetchone()
        for _ in range(SET_ASIDE_AFTER_TRIES):
            stuck_items.record_failure(
                conn,
                kind=StuckKind.OUTBOX_EMAIL,
                subject_id="mail-1",
                error_code="send_failed",
                at=world.clock.now(),
            )
    assert event is not None
    report = world.reconciler.run_self_check(church.tenant_id)
    assert set(report.findings) == {
        Finding(FindingCode.EVENT_FAILED, str(event[0])),
        Finding(FindingCode.ITEM_SET_ASIDE, "outbox_email:mail-1"),
    }
    assert report.alarming

    quiet = world.church()
    _, pay = world.gift(quiet, 1_000)
    summary = quiet.processor.add_payout(
        [pl(C.CHARGE, 1_000, 59, payment=pay)], arrival=date(2026, 11, 3), amount=940
    )
    world.reconciler.pull_payouts(quiet.tenant_id, since=date(2026, 11, 1))
    with tenant_tx(world.pool, quiet.tenant_id) as conn:
        stored = repository.payout_by_ref(conn, summary.payout_ref)
    assert stored is not None
    report = world.reconciler.run_self_check(quiet.tenant_id)
    assert report.findings == (Finding(FindingCode.PAYOUT_MISMATCH, str(stored.id)),)
    assert not report.ok
    assert not report.alarming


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
    charge, fee = pl(C.CHARGE, 1_000, 59, payment=pay), pl(C.FEE, -5, billed_separately=True)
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


def _charge_line_of(world: World, church: Church, ref: str, category: str = "charge") -> object:
    with tenant_tx(world.pool, church.tenant_id) as conn:
        row = conn.execute(
            "select l.id from payout_lines l join payouts p on p.id = l.payout_id"
            " where p.processor_payout_ref = %s and l.category = %s",
            (ref, category),
        ).fetchone()
    assert row is not None
    return row[0]


def _charge_line_recategorised(world: World, church: Church, db: TestDatabase) -> str:
    # Review F12 (removal 24): a line linked to a gift, with the gift's payment and total,
    # that is no longer a charge.
    _, ref, _ = _matched_payout(world, church)
    line_id = _charge_line_of(world, church, ref)
    _tamper(db, "update payout_lines set category = 'other' where id = %s", (line_id,))
    return str(line_id)


def _gift_total_changed(world: World, church: Church, db: TestDatabase) -> str:
    # Review F12: the charge line's gift now has another total.
    gift, ref, _ = _matched_payout(world, church)
    _tamper(db, "update gifts set amount_cents = amount_cents + 1 where id = %s", (gift,))
    return str(_charge_line_of(world, church, ref))


def _adjustment_amount_changed(world: World, church: Church, db: TestDatabase) -> str:
    # Review F12: the refund line's adjustment now has another amount.
    gift, pay = world.gift(church, 1_000)
    world.adjust(church, gift, "refund", -400, "re_FAKE_tamper")
    summary = church.processor.add_payout(
        [
            pl(C.CHARGE, 1_000, 59, payment=pay),
            pl(C.REFUND, -400, payment=pay, source="re_FAKE_tamper"),
        ],
        arrival=date(2026, 11, 26),
    )
    world.reconciler.pull_payouts(church.tenant_id, since=date(2026, 11, 1))
    _tamper(
        db, "update adjustments set amount_cents = -401 where processor_ref = 're_FAKE_tamper'", ()
    )
    return str(_charge_line_of(world, church, summary.payout_ref, "refund"))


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
        (_charge_line_recategorised, FindingCode.LINE_LINK_WRONG),
        (_gift_total_changed, FindingCode.LINE_LINK_WRONG),
        (_adjustment_amount_changed, FindingCode.LINE_LINK_WRONG),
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


def test_a_processor_that_cannot_list_payouts_fails_the_check_quietly(world: World) -> None:
    church = world.church()  # no gifts: the payout list is the first call
    church.processor.unreachable = True
    report = world.reconciler.run_self_check(church.tenant_id)
    assert report.findings == (Finding(FindingCode.PROCESSOR_UNREACHABLE, str(church.account_id)),)
    assert not report.alarming
