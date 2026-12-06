# SPDX-License-Identifier: AGPL-3.0-or-later
"""Rules that only show under concurrency, and the sign-in rules the database keeps
(review findings H1, H4, H9 (M2), M6; decision D34)."""

from __future__ import annotations

import itertools
import threading
from datetime import date, timedelta

import pytest
from psycopg import errors

from giving.contracts.audit import ZERO_HASH
from giving.core.clock import FakeClock
from giving.core.ids import TenantId, UserId
from giving.db import make_pool, tenant_tx
from giving.db.pool import Conn, Pool
from tests.conftest import TestDatabase
from tests.fixtures.factories import append_audit_row, insert_payout, insert_user, make_church

P0001 = errors.RaiseException

SIGN = (
    "insert into month_signoffs (tenant_id, month, signed_by, signed_at, totals)"
    " values (%s, %s, %s, %s, '{}')"
)


def church_with_user(pool: Pool, clock: FakeClock) -> tuple[TenantId, UserId]:
    church = make_church(pool, clock)
    with tenant_tx(pool, church.tenant_id) as conn:
        return church.tenant_id, insert_user(conn, church.tenant_id, clock)


# --- H4: payouts and month sign-off --------------------------------------------------------


def test_a_payout_being_written_holds_off_the_sign_off_of_its_month(
    app_pool: Pool, clock: FakeClock
) -> None:
    """Review H4 (race.py): a pending payout in another open transaction was invisible to the
    sign-off check, and both committed. Now the sign-off waits for the payout's lock."""
    tid, user = church_with_user(app_pool, clock)
    with tenant_tx(app_pool, tid) as writer:
        insert_payout(writer, tid, clock, arrival=date(2026, 10, 9), reconcile_status="pending")
        with (
            pytest.raises(errors.LockNotAvailable),
            tenant_tx(app_pool, tid) as signer,
        ):
            signer.execute("set local lock_timeout = '300ms'")
            signer.execute(SIGN, (tid, date(2026, 10, 1), user, clock.now()))
    with pytest.raises(P0001, match="2026-10 cannot be signed off"), tenant_tx(app_pool, tid) as c:
        c.execute(SIGN, (tid, date(2026, 10, 1), user, clock.now()))


def test_nothing_about_a_signed_months_payouts_changes(app_pool: Pool, clock: FakeClock) -> None:
    tid, user = church_with_user(app_pool, clock)
    with tenant_tx(app_pool, tid) as conn:
        payout = insert_payout(conn, tid, clock, arrival=date(2026, 9, 30))
        conn.execute(
            "insert into payout_lines (tenant_id, payout_id, processor_ref, category,"
            " gross_cents, fee_cents, net_cents, created_at)"
            " values (%s, %s, 'txn_FAKE_line', 'fee', 0, 10, -10, %s)",
            (tid, payout, clock.now()),
        )
        conn.execute(SIGN, (tid, date(2026, 9, 1), user, clock.now()))
    refused = [
        ("update payouts set reconcile_status = 'mismatch', mismatch_cents = 1", ()),
        ("update payouts set processor_status = 'failed'", ()),
        ("update payout_lines set gift_id = null", ()),
    ]
    for statement, params in refused:
        with pytest.raises(P0001, match="signed off"), tenant_tx(app_pool, tid) as conn:
            conn.execute(statement, params)  # type: ignore[arg-type]
    with pytest.raises(P0001, match="2026-09 is signed off"), tenant_tx(app_pool, tid) as conn:
        insert_payout(conn, tid, clock, arrival=date(2026, 9, 2), reconcile_status="pending")
    with tenant_tx(app_pool, tid) as conn:  # another month is still open
        insert_payout(conn, tid, clock, arrival=date(2026, 10, 2), reconcile_status="pending")


@pytest.mark.parametrize(
    "change",
    [
        "amount_cents = amount_cents + 1",
        "arrival_date = arrival_date + 1",
        "processor_payout_ref = 'po_FAKE_other'",
    ],
)
def test_a_payouts_reference_amount_and_date_never_change(
    app_pool: Pool, clock: FakeClock, change: str
) -> None:
    church = make_church(app_pool, clock)
    with tenant_tx(app_pool, church.tenant_id) as conn:
        insert_payout(conn, church.tenant_id, clock, arrival=date(2026, 8, 3))
    with pytest.raises(P0001, match="never change"), tenant_tx(app_pool, church.tenant_id) as c:
        c.execute("update payouts set " + change)  # type: ignore[arg-type]  # noqa: S608


# --- H9 (M2): the audit chain under concurrent writers ---------------------------------------


def test_concurrent_audit_writers_never_fork_or_gap_the_chain(
    test_db: TestDatabase, clock: FakeClock
) -> None:
    """Review H9 (M2): removing the chain's per-church lock left every test passing, because
    nothing wrote concurrently. Eight writers at once must give one unbroken chain."""
    pool = make_pool(test_db.app_url, min_size=8, max_size=8)
    try:
        church = make_church(pool, clock)
        tid = church.tenant_id
        failures: list[str] = []
        start = threading.Barrier(8)

        def writer() -> None:
            start.wait()
            for _ in range(25):
                try:
                    with tenant_tx(pool, tid) as conn:
                        append_audit_row(conn, tid, clock, action="test.concurrent")
                except errors.Error as exc:  # collected, then asserted below
                    failures.append(type(exc).__name__)

        threads = [threading.Thread(target=writer) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert failures == []
        with tenant_tx(pool, tid) as conn:
            rows = conn.execute(
                "select seq, prev_hash, hash from audit_log order by seq"
            ).fetchall()
        assert [r[0] for r in rows] == list(range(1, 201))
        assert bytes(rows[0][1]) == ZERO_HASH
        for before, after in itertools.pairwise(rows):
            assert bytes(after[1]) == bytes(before[2])
    finally:
        pool.close()


# --- M6: one scheduler run at a time --------------------------------------------------------


def test_a_church_has_one_running_scheduler_at_a_time(app_pool: Pool, clock: FakeClock) -> None:
    church = make_church(app_pool, clock)
    start = "insert into scheduler_runs (tenant_id, run_date, started_at) values (%s, %s, %s)"
    with tenant_tx(app_pool, church.tenant_id) as conn:
        conn.execute(start, (church.tenant_id, date(2027, 1, 1), clock.now()))
    with (
        pytest.raises(errors.UniqueViolation, match="scheduler_runs_one_running"),
        tenant_tx(app_pool, church.tenant_id) as conn,
    ):
        conn.execute(start, (church.tenant_id, date(2027, 1, 2), clock.now()))


# --- H1: TOTP codes are single use ----------------------------------------------------------


def test_the_last_accepted_authenticator_step_only_goes_up(
    app_pool: Pool, clock: FakeClock
) -> None:
    tid, user = church_with_user(app_pool, clock)
    with tenant_tx(app_pool, tid) as conn:
        conn.execute("update users set totp_last_step = 1000 where id = %s", (user,))
        conn.execute("update users set totp_last_step = 1001 where id = %s", (user,))
    for value in (1000, None):
        with pytest.raises(P0001, match="only goes up"), tenant_tx(app_pool, tid) as conn:
            conn.execute("update users set totp_last_step = %s where id = %s", (value, user))


# --- D34: nobody makes themselves a steward ---------------------------------------------------


def grant(
    conn: Conn, tid: TenantId, user: UserId, role: str, by: UserId | None, clock: FakeClock
) -> None:
    """Through ``role_grant`` (migration 0002): the program cannot insert roles itself. A
    steward, and an officer after the church's first, wait a day (0009)."""
    effective = clock.now() + (
        timedelta(days=1) if role == "steward" or (role == "officer" and by) else timedelta(0)
    )
    conn.execute(
        "select role_grant(%s, %s, %s, 'system', 'tests', %s, %s)",
        (user, role, by, effective, clock.now()),
    )


def test_an_officer_cannot_make_themselves_a_steward(app_pool: Pool, clock: FakeClock) -> None:
    tid, officer = church_with_user(app_pool, clock)
    with tenant_tx(app_pool, tid) as conn:
        other = insert_user(conn, tid, clock)
        grant(conn, tid, officer, "officer", None, clock)
        grant(conn, tid, officer, "bookkeeper", officer, clock)
    # Decision 16: a steward is made only by another active officer, and the program cannot
    # write user_roles itself to go round that.
    for by in (officer, None, other):
        with (
            pytest.raises(errors.InsufficientPrivilege, match="another active officer"),
            tenant_tx(app_pool, tid) as conn,
        ):
            grant(conn, tid, officer, "steward", by, clock)
    with (
        pytest.raises(errors.InsufficientPrivilege),
        tenant_tx(app_pool, tid) as conn,
    ):
        conn.execute(
            "insert into user_roles (tenant_id, user_id, role, granted_at, granted_by,"
            " effective_at) values (%s, %s, 'steward', %s, %s, %s)",
            (tid, officer, clock.now(), other, clock.now() + timedelta(days=1)),
        )
    with tenant_tx(app_pool, tid) as conn:
        grant(conn, tid, other, "officer", officer, clock)
    # Migration 0009: the granter must be an officer of a week, and not brought in by the
    # grantee within 30 days.
    clock.advance(timedelta(days=31))
    with tenant_tx(app_pool, tid) as conn:
        grant(conn, tid, officer, "steward", other, clock)
        held = conn.execute(
            "select effective_at - granted_at from user_roles where user_id = %s"
            " and role = 'steward'",
            (officer,),
        ).fetchone()
    assert held == (timedelta(days=1),)
