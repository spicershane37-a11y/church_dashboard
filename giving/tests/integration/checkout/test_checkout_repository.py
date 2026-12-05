# SPDX-License-Identifier: AGPL-3.0-or-later
"""Checkout's SQL reads against the real schema, as ``giving_app`` in a ``tenant_tx``: each
query finds exactly the rows it should, never another church's, set-aside items are left out,
and the completion and customer locks hold off a second transaction."""

from __future__ import annotations

from datetime import timedelta

import psycopg
import pytest

from giving.checkout.repository import AuthorizationRow, PgCheckoutReads, ReadySchedule
from giving.contracts.ledger import Cadence, ScheduleStatus
from giving.contracts.provider import MethodKind
from giving.contracts.scheduler import LockName, lock_text_for_ref
from giving.contracts.stuck import SET_ASIDE_AFTER_TRIES, StuckKind
from giving.core.clock import FakeClock
from giving.core.ids import AttemptId, GiftId, GiverId, ScheduleId, TenantId, new_uuid
from giving.db.pool import Conn, Pool
from giving.db.stuck import stuck_items
from giving.db.tx import tenant_tx
from tests.conftest import TestDatabase
from tests.fixtures.factories import (
    START_DATE,
    fake_ref,
    insert_attempt,
    insert_authorization,
    insert_fund,
    insert_gift,
    insert_giver,
    insert_payment_method,
    insert_schedule,
    make_church,
    move_gift,
)

pytestmark = pytest.mark.db

READS = PgCheckoutReads()


def open_checkout_gift(conn: Conn, tenant_id: TenantId, clock: FakeClock) -> GiftId:
    """A one-time gift sent to a hosted page: pending, with its page and started attempt."""
    fund = insert_fund(conn, tenant_id, clock)
    giver = insert_giver(conn, tenant_id, clock)
    gift = insert_gift(conn, tenant_id, giver, fund, clock)
    attempt = insert_attempt(conn, tenant_id, gift, clock, kind="checkout")
    conn.execute("update gifts set checkout_ref = %s where id = %s", (fake_ref("cs"), gift))
    move_gift(conn, gift, "pending", clock, reason="checkout_opened", attempt_id=attempt)
    return gift


def finish(conn: Conn, attempt: AttemptId, status: str, clock: FakeClock) -> None:
    conn.execute(
        "update gift_attempts set status = %s, finished_at = %s where id = %s",
        (status, clock.now(), attempt),
    )


def set_aside(conn: Conn, subject: object, clock: FakeClock) -> None:
    for _ in range(SET_ASIDE_AFTER_TRIES):
        stuck_items.record_failure(
            conn, kind=StuckKind.CHECKOUT_EXPIRY, subject_id=str(subject), error_code="conflict",
            at=clock.now(),
        )  # fmt: skip


def test_a_schedule_and_its_first_gift(app_pool: Pool, clock: FakeClock) -> None:
    church = make_church(app_pool, clock)
    tid = church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        fund = insert_fund(conn, tid, clock)
        giver = insert_giver(conn, tid, clock)
        schedule = insert_schedule(conn, tid, giver, fund, clock)
        row = READS.schedule(conn, schedule)
        assert row is not None
        assert (row.id, row.giver_id, row.fund_id) == (schedule, giver, fund)
        assert (row.status, row.method_kind) == (ScheduleStatus.PENDING_SETUP, None)
        assert (row.amount_cents, row.fee_cover_cents) == (5000, 0)
        assert (row.cadence, row.start_date, row.next_due_date) == (
            Cadence.MONTHLY, START_DATE, None,
        )  # fmt: skip
        assert (row.anchor_weekday, row.anchor_day_1, row.anchor_day_2) == (None, 1, None)
        assert (row.setup_checkout_ref, row.setup_provider_account_id) == (None, None)
        assert row.created_at == clock.now()
        assert READS.schedule(conn, ScheduleId(new_uuid())) is None
        assert READS.first_gift(conn, schedule) is None
        gift = insert_gift(conn, tid, giver, fund, clock, schedule_id=schedule, due_date=START_DATE)
        assert READS.first_gift(conn, schedule) == gift
        conn.execute("update schedules set method_kind = 'bank' where id = %s", (schedule,))
        again = READS.schedule(conn, schedule)
        assert again is not None
        assert again.method_kind is MethodKind.BANK


def test_the_schedules_live_authorization(app_pool: Pool, clock: FakeClock) -> None:
    church = make_church(app_pool, clock)
    tid = church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        fund = insert_fund(conn, tid, clock)
        giver = insert_giver(conn, tid, clock)
        schedule = insert_schedule(conn, tid, giver, fund, clock)
        assert READS.live_authorization(conn, schedule) is None
        auth = insert_authorization(conn, tid, giver, None, clock, schedule_id=schedule)
        assert READS.live_authorization(conn, schedule) == AuthorizationRow(auth, None)
        method = insert_payment_method(conn, tid, giver, clock)
        conn.execute(
            "update authorizations set payment_method_id = %s where id = %s", (method, auth)
        )
        assert READS.live_authorization(conn, schedule) == AuthorizationRow(auth, method)
        conn.execute(
            "update authorizations set revoked_at = %s, revoked_reason_code = 'giver_stopped'"
            " where id = %s",
            (clock.now(), auth),
        )
        assert READS.live_authorization(conn, schedule) is None


def test_open_checkouts_are_found_only_once_their_hour_is_up(
    app_pool: Pool, clock: FakeClock
) -> None:
    church = make_church(app_pool, clock)
    tid = church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        gift = open_checkout_gift(conn, tid, clock)
        before = clock.now() - timedelta(seconds=1)
        assert READS.open_checkouts(conn, started_before=before) == []
        assert READS.open_checkouts(conn, started_before=clock.now()) == [gift]
        # A gift whose page has been answered is no longer open.
        row = conn.execute("select id from gift_attempts where gift_id = %s", (gift,)).fetchone()
        assert row is not None
        finish(conn, AttemptId(row[0]), "expired", clock)
        assert READS.open_checkouts(conn, started_before=clock.now()) == []


def test_a_start_stopped_before_its_page_was_named_is_found(
    app_pool: Pool, clock: FakeClock
) -> None:
    """Review F4: a created gift with a started checkout attempt (the crash between)."""
    church = make_church(app_pool, clock)
    tid = church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        fund = insert_fund(conn, tid, clock)
        giver = insert_giver(conn, tid, clock)
        gift = insert_gift(conn, tid, giver, fund, clock)
        insert_attempt(conn, tid, gift, clock, kind="checkout")
        saved_charge = insert_gift(conn, tid, giver, fund, clock)
        insert_attempt(conn, tid, saved_charge, clock, kind="saved_charge")
        assert READS.open_checkouts(conn, started_before=clock.now()) == [gift]


def test_only_gifts_waiting_on_a_page_are_open_checkouts(app_pool: Pool, clock: FakeClock) -> None:
    """Review R11: a gift that is no longer created or pending is never swept."""
    church = make_church(app_pool, clock)
    tid = church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        fund = insert_fund(conn, tid, clock)
        giver = insert_giver(conn, tid, clock)
        gift = insert_gift(conn, tid, giver, fund, clock)
        insert_attempt(conn, tid, gift, clock, kind="checkout")
        move_gift(conn, gift, "failed", clock, reason="payment_failed")
        assert READS.open_checkouts(conn, started_before=clock.now()) == []


def test_set_aside_items_are_left_out_of_every_sweep(app_pool: Pool, clock: FakeClock) -> None:
    church = make_church(app_pool, clock)
    tid = church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        gift = open_checkout_gift(conn, tid, clock)
        fund = insert_fund(conn, tid, clock)
        giver = insert_giver(conn, tid, clock)
        setup = insert_schedule(conn, tid, giver, fund, clock)
        ready = ready_schedule(conn, tid, giver, fund, clock)
        assert READS.open_checkouts(conn, started_before=clock.now()) == [gift]
        assert READS.pending_setups(conn, created_before=clock.now()) == [setup]
        assert [r.schedule_id for r in READS.ready_schedules(conn)] == [ready]
        for subject in (gift, setup, ready):
            set_aside(conn, subject, clock)
        assert READS.open_checkouts(conn, started_before=clock.now()) == []
        assert READS.pending_setups(conn, created_before=clock.now()) == []
        assert READS.ready_schedules(conn) == []


def test_pending_set_ups(app_pool: Pool, clock: FakeClock) -> None:
    church = make_church(app_pool, clock)
    tid = church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        fund = insert_fund(conn, tid, clock)
        giver = insert_giver(conn, tid, clock)
        lonely = insert_schedule(conn, tid, giver, fund, clock)
        with_gift = insert_schedule(conn, tid, giver, fund, clock)
        insert_gift(conn, tid, giver, fund, clock, schedule_id=with_gift, due_date=START_DATE)
        with_method = insert_schedule(conn, tid, giver, fund, clock)
        method = insert_payment_method(conn, tid, giver, clock)
        insert_authorization(conn, tid, giver, method, clock, schedule_id=with_method)
        without_method = insert_schedule(conn, tid, giver, fund, clock)
        insert_authorization(conn, tid, giver, None, clock, schedule_id=without_method)
        cancelled = insert_schedule(conn, tid, giver, fund, clock)
        conn.execute(
            "update schedules set status = 'cancelled', cancelled_at = %s where id = %s",
            (clock.now(), cancelled),
        )
        early = clock.now() - timedelta(seconds=1)
        assert READS.pending_setups(conn, created_before=early) == []
        found = READS.pending_setups(conn, created_before=clock.now())
        assert set(found) == {lonely, without_method}


def ready_schedule(
    conn: Conn, tid: TenantId, giver: GiverId, fund: object, clock: FakeClock, kind: str = "bank"
) -> ScheduleId:
    schedule = insert_schedule(conn, tid, giver, fund, clock)  # type: ignore[arg-type]
    conn.execute("update schedules set method_kind = %s where id = %s", (kind, schedule))
    method = insert_payment_method(conn, tid, giver, clock, kind=kind)
    insert_authorization(
        conn, tid, giver, method, clock, schedule_id=schedule, kind=f"recurring_{kind}"
    )
    return schedule


def test_schedules_ready_once_their_method_is_usable(app_pool: Pool, clock: FakeClock) -> None:
    church = make_church(app_pool, clock)
    tid = church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        fund = insert_fund(conn, tid, clock)
        giver = insert_giver(conn, tid, clock)
        schedule = insert_schedule(conn, tid, giver, fund, clock)
        conn.execute("update schedules set method_kind = 'bank' where id = %s", (schedule,))
        method = insert_payment_method(conn, tid, giver, clock, kind="bank")
        conn.execute(
            "update payment_methods set status = 'pending_verification' where id = %s", (method,)
        )
        auth = insert_authorization(
            conn, tid, giver, method, clock, schedule_id=schedule, kind="recurring_bank"
        )
        no_method = insert_schedule(conn, tid, giver, fund, clock)
        insert_authorization(conn, tid, giver, None, clock, schedule_id=no_method)
        assert READS.ready_schedules(conn) == []
        conn.execute("update payment_methods set status = 'active' where id = %s", (method,))
        assert READS.ready_schedules(conn) == [ReadySchedule(schedule, auth, method)]
        conn.execute(
            "update authorizations set revoked_at = %s, revoked_reason_code = 'giver_stopped'"
            " where id = %s",
            (clock.now(), auth),
        )
        assert READS.ready_schedules(conn) == []


def test_a_schedule_whose_method_is_of_another_kind_is_never_ready(
    app_pool: Pool, clock: FakeClock
) -> None:
    """Review F12: it could never be activated, so it is never listed (and never starves)."""
    church = make_church(app_pool, clock)
    tid = church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        fund = insert_fund(conn, tid, clock)
        giver = insert_giver(conn, tid, clock)
        schedule = ready_schedule(conn, tid, giver, fund, clock, kind="card")
        assert [r.schedule_id for r in READS.ready_schedules(conn)] == [schedule]
        conn.execute("update schedules set method_kind = 'bank' where id = %s", (schedule,))
        assert READS.ready_schedules(conn) == []


def test_another_churchs_checkouts_are_never_seen(app_pool: Pool, clock: FakeClock) -> None:
    a = make_church(app_pool, clock)
    b = make_church(app_pool, clock)
    with tenant_tx(app_pool, a.tenant_id) as conn:
        open_checkout_gift(conn, a.tenant_id, clock)
        fund = insert_fund(conn, a.tenant_id, clock)
        giver = insert_giver(conn, a.tenant_id, clock)
        schedule = ready_schedule(conn, a.tenant_id, giver, fund, clock)
        gift = insert_gift(conn, a.tenant_id, giver, fund, clock)
    with tenant_tx(app_pool, b.tenant_id) as conn:
        assert READS.open_checkouts(conn, started_before=clock.now()) == []
        assert READS.pending_setups(conn, created_before=clock.now()) == []
        assert READS.ready_schedules(conn) == []
        assert READS.schedule(conn, schedule) is None
        assert READS.live_authorization(conn, schedule) is None
        assert READS.first_gift(conn, schedule) is None
        del gift
    with tenant_tx(app_pool, a.tenant_id) as conn:
        assert len(READS.open_checkouts(conn, started_before=clock.now())) == 1
        assert len(READS.ready_schedules(conn)) == 1


PROBE = "select pg_try_advisory_xact_lock(hashtextextended(%s, 0))"


def test_one_checkout_is_completed_by_one_transaction_at_a_time(
    app_pool: Pool, test_db: TestDatabase, clock: FakeClock
) -> None:
    church = make_church(app_pool, clock)
    tid = church.tenant_id
    reference, other = str(new_uuid()), str(new_uuid())
    held = lock_text_for_ref(LockName.CHECKOUT, tid, reference)
    with (
        tenant_tx(app_pool, tid) as conn,
        psycopg.Connection.connect(test_db.app_url, autocommit=True) as second,
    ):
        READS.lock_reference(conn, tid, reference)
        with second.transaction():
            assert second.execute(PROBE, (held,)).fetchone() == (False,)
            free = lock_text_for_ref(LockName.CHECKOUT, tid, other)
            assert second.execute(PROBE, (free,)).fetchone() == (True,)
            another_church = lock_text_for_ref(LockName.CHECKOUT, TenantId(new_uuid()), reference)
            assert second.execute(PROBE, (another_church,)).fetchone() == (True,)
    # The lock ends with the transaction.
    with (
        psycopg.Connection.connect(test_db.app_url, autocommit=True) as third,
        third.transaction(),
    ):
        assert third.execute(PROBE, (held,)).fetchone() == (True,)


def test_one_start_per_giver_at_a_time(
    app_pool: Pool, test_db: TestDatabase, clock: FakeClock
) -> None:
    church = make_church(app_pool, clock)
    tid = church.tenant_id
    giver = GiverId(new_uuid())
    with (
        tenant_tx(app_pool, tid) as conn,
        psycopg.Connection.connect(test_db.app_url, autocommit=True) as second,
    ):
        READS.lock_customer(conn, tid, giver)
        with second.transaction():
            held = lock_text_for_ref(LockName.CUSTOMER, tid, str(giver))
            assert second.execute(PROBE, (held,)).fetchone() == (False,)
