# SPDX-License-Identifier: AGPL-3.0-or-later
"""Checkout's SQL reads against the real schema, as ``giving_app`` in a ``tenant_tx``: each
query finds exactly the rows it should, never another church's, and the completion lock
holds off a second completion of the same checkout."""

from __future__ import annotations

from datetime import timedelta

import psycopg
import pytest

from giving.checkout.repository import (
    LOCK_PREFIX,
    AttemptRow,
    AuthorizationRow,
    OpenCheckout,
    PgCheckoutReads,
    ReadySchedule,
    ScheduleRow,
)
from giving.contracts.ledger import AttemptStatus, ScheduleStatus
from giving.core.clock import FakeClock
from giving.core.ids import AttemptId, GiftId, ScheduleId, new_uuid
from giving.db.pool import Conn, Pool
from giving.db.tx import tenant_tx
from tests.conftest import TestDatabase
from tests.fixtures.factories import (
    START_DATE,
    account_for,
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


def open_checkout_gift(conn: Conn, tenant_id: object, clock: FakeClock) -> tuple[GiftId, str]:
    """A one-time gift sent to a hosted page: pending, with its page and started attempt."""
    fund = insert_fund(conn, tenant_id, clock)  # type: ignore[arg-type]
    giver = insert_giver(conn, tenant_id, clock)  # type: ignore[arg-type]
    gift = insert_gift(conn, tenant_id, giver, fund, clock)  # type: ignore[arg-type]
    attempt = insert_attempt(conn, tenant_id, gift, clock, kind="checkout")  # type: ignore[arg-type]
    checkout_ref = fake_ref("cs")
    conn.execute("update gifts set checkout_ref = %s where id = %s", (checkout_ref, gift))
    move_gift(conn, gift, "pending", clock, reason="checkout_opened", attempt_id=attempt)
    return gift, checkout_ref


def finish(conn: Conn, attempt: AttemptId, status: str, clock: FakeClock) -> None:
    conn.execute(
        "update gift_attempts set status = %s, finished_at = %s where id = %s",
        (status, clock.now(), attempt),
    )


def test_the_latest_checkout_attempt_of_a_gift(app_pool: Pool, clock: FakeClock) -> None:
    church = make_church(app_pool, clock)
    tid = church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        fund = insert_fund(conn, tid, clock)
        giver = insert_giver(conn, tid, clock)
        gift = insert_gift(conn, tid, giver, fund, clock)
        assert READS.latest_checkout_attempt(conn, gift) is None
        first = insert_attempt(conn, tid, gift, clock, kind="checkout")
        finish(conn, first, "expired", clock)
        second = insert_attempt(conn, tid, gift, clock, kind="checkout")
        conn.execute(
            "update gift_attempts set status = 'processing', payment_ref = %s where id = %s",
            ("pi_FAKE777777", second),
        )
        assert READS.latest_checkout_attempt(conn, gift) == AttemptRow(
            id=second, status=AttemptStatus.PROCESSING, payment_ref="pi_FAKE777777"
        )


def test_a_schedule_and_its_first_gift(app_pool: Pool, clock: FakeClock) -> None:
    church = make_church(app_pool, clock)
    tid = church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        fund = insert_fund(conn, tid, clock)
        giver = insert_giver(conn, tid, clock)
        schedule = insert_schedule(conn, tid, giver, fund, clock)
        assert READS.schedule(conn, schedule) == ScheduleRow(
            id=schedule,
            giver_id=giver,
            fund_id=fund,
            status=ScheduleStatus.PENDING_SETUP,
            method_kind=None,
        )
        assert READS.schedule(conn, ScheduleId(new_uuid())) is None
        assert READS.first_gift(conn, schedule) is None
        gift = insert_gift(conn, tid, giver, fund, clock, schedule_id=schedule, due_date=START_DATE)
        assert READS.first_gift(conn, schedule) == gift
        conn.execute("update schedules set method_kind = 'bank' where id = %s", (schedule,))
        row = READS.schedule(conn, schedule)
        assert row is not None
        assert row.method_kind == "bank"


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
        gift, checkout_ref = open_checkout_gift(conn, tid, clock)
        account = account_for(conn, tid, clock)
        before = clock.now() - timedelta(seconds=1)
        assert READS.open_checkouts(conn, started_before=before) == []
        assert READS.open_checkouts(conn, started_before=clock.now()) == [
            OpenCheckout(gift_id=gift, checkout_ref=checkout_ref, provider_account_id=account)
        ]
        # A gift whose page has been answered is no longer open.
        row = conn.execute("select id from gift_attempts where gift_id = %s", (gift,)).fetchone()
        assert row is not None
        finish(conn, AttemptId(row[0]), "expired", clock)
        assert READS.open_checkouts(conn, started_before=clock.now()) == []


def test_a_pending_gift_without_a_page_is_not_an_open_checkout(
    app_pool: Pool, clock: FakeClock
) -> None:
    church = make_church(app_pool, clock)
    tid = church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        fund = insert_fund(conn, tid, clock)
        giver = insert_giver(conn, tid, clock)
        gift = insert_gift(conn, tid, giver, fund, clock)
        insert_attempt(conn, tid, gift, clock, kind="checkout")
        move_gift(conn, gift, "pending", clock, reason="checkout_opened")
        assert READS.open_checkouts(conn, started_before=clock.now()) == []


def test_abandoned_set_ups(app_pool: Pool, clock: FakeClock) -> None:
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
        assert READS.abandoned_setups(conn, created_before=early) == []
        found = READS.abandoned_setups(conn, created_before=clock.now())
        assert set(found) == {lonely, without_method}


def test_schedules_ready_once_their_method_is_usable(app_pool: Pool, clock: FakeClock) -> None:
    church = make_church(app_pool, clock)
    tid = church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        fund = insert_fund(conn, tid, clock)
        giver = insert_giver(conn, tid, clock)
        schedule = insert_schedule(conn, tid, giver, fund, clock)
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


def test_another_churchs_checkouts_are_never_seen(app_pool: Pool, clock: FakeClock) -> None:
    a = make_church(app_pool, clock)
    b = make_church(app_pool, clock)
    with tenant_tx(app_pool, a.tenant_id) as conn:
        gift, _ = open_checkout_gift(conn, a.tenant_id, clock)
        fund = insert_fund(conn, a.tenant_id, clock)
        giver = insert_giver(conn, a.tenant_id, clock)
        schedule = insert_schedule(conn, a.tenant_id, giver, fund, clock)
        method = insert_payment_method(conn, a.tenant_id, giver, clock)
        insert_authorization(conn, a.tenant_id, giver, method, clock, schedule_id=schedule)
    with tenant_tx(app_pool, b.tenant_id) as conn:
        assert READS.open_checkouts(conn, started_before=clock.now()) == []
        assert READS.abandoned_setups(conn, created_before=clock.now()) == []
        assert READS.ready_schedules(conn) == []
        assert READS.latest_checkout_attempt(conn, gift) is None
        assert READS.schedule(conn, schedule) is None
        assert READS.live_authorization(conn, schedule) is None
    with tenant_tx(app_pool, a.tenant_id) as conn:
        assert len(READS.open_checkouts(conn, started_before=clock.now())) == 1
        assert len(READS.ready_schedules(conn)) == 1


def test_one_checkout_is_completed_by_one_transaction_at_a_time(
    app_pool: Pool, test_db: TestDatabase, clock: FakeClock
) -> None:
    church = make_church(app_pool, clock)
    reference = str(new_uuid())
    other = str(new_uuid())
    probe = "select pg_try_advisory_xact_lock(hashtextextended(%s, 0))"
    with (
        tenant_tx(app_pool, church.tenant_id) as conn,
        psycopg.Connection.connect(test_db.app_url, autocommit=True) as second,
    ):
        READS.lock_reference(conn, reference)
        with second.transaction():
            assert second.execute(probe, (LOCK_PREFIX + reference,)).fetchone() == (False,)
            assert second.execute(probe, (LOCK_PREFIX + other,)).fetchone() == (True,)
    # The lock ends with the transaction.
    with (
        psycopg.Connection.connect(test_db.app_url, autocommit=True) as third,
        third.transaction(),
    ):
        assert third.execute(probe, (LOCK_PREFIX + reference,)).fetchone() == (True,)
