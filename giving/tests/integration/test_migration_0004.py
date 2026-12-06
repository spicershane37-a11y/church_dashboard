# SPDX-License-Identifier: AGPL-3.0-or-later
"""Migration 0004 (``i1-ops.md``): each rule the database now enforces, refused the wrong way
and allowed the right way, and the program's use of it. Each test fails if the rule it names
is removed (the removals are listed in ``i1-ops.md``)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from psycopg import errors

from giving.contracts.reasons import SwitchReason
from giving.contracts.states import GlobalSwitch, TenantStatus
from giving.core.clock import FakeClock
from giving.core.ids import TenantId
from giving.db import service_tx, tenant_tx
from giving.db.pool import Conn, Pool
from giving.reconcile.selfcheck import Finding, FindingCode
from giving.tenancy import Tenancy
from tests.fixtures.factories import (
    insert_attempt,
    insert_fund,
    insert_gift,
    insert_giver,
    make_church,
    move_gift,
)
from tests.fixtures.real_stack import RealStack, ready_church

P0001 = errors.RaiseException
T = Tenancy()


def _attempt(conn: Conn, tid: TenantId, clock: FakeClock, *, payment: str | None) -> object:
    gift = insert_gift(conn, tid, insert_giver(conn, tid, clock), insert_fund(conn, tid, clock),
                       clock)  # fmt: skip
    attempt = insert_attempt(conn, tid, gift, clock)
    conn.execute(
        "update gift_attempts set status = 'requires_action', finished_at = %s,"
        " failure_code = 'authentication_required', payment_ref = %s where id = %s",
        (clock.now(), payment, attempt),
    )
    return attempt


# --- 1. requires_action moves once more, through its own payment -----------------------------


@pytest.mark.parametrize(("to", "code"), [("succeeded", None), ("failed", "generic_decline")])
def test_an_attempt_that_needed_the_giver_follows_its_payment_once(
    app_pool: Pool, clock: FakeClock, to: str, code: str | None
) -> None:
    tid = make_church(app_pool, clock).tenant_id
    with tenant_tx(app_pool, tid) as conn:
        attempt = _attempt(conn, tid, clock, payment="pi_FAKE_needs")
        conn.execute(
            "update gift_attempts set status = %s, failure_code = %s where id = %s",
            (to, code, attempt),
        )
    with pytest.raises(P0001, match="never changes"), tenant_tx(app_pool, tid) as conn:
        conn.execute("update gift_attempts set processor_code = 'x' where id = %s", (attempt,))


def test_an_attempt_that_needed_the_giver_moves_only_to_succeeded_or_failed(
    app_pool: Pool, clock: FakeClock
) -> None:
    tid = make_church(app_pool, clock).tenant_id
    with tenant_tx(app_pool, tid) as conn:
        attempt = _attempt(conn, tid, clock, payment="pi_FAKE_needs")
    for to in ("processing", "not_sent", "expired", "unknown"):
        with pytest.raises(P0001, match="cannot move"), tenant_tx(app_pool, tid) as conn:
            conn.execute(
                "update gift_attempts set status = %s, failure_code = null, finished_at = null"
                " where id = %s",
                (to, attempt),
            )


def test_an_attempt_that_needed_the_giver_with_no_payment_stays_final(
    app_pool: Pool, clock: FakeClock
) -> None:
    tid = make_church(app_pool, clock).tenant_id
    with tenant_tx(app_pool, tid) as conn:
        attempt = _attempt(conn, tid, clock, payment=None)
    with pytest.raises(P0001, match="never changes"), tenant_tx(app_pool, tid) as conn:
        conn.execute(
            "update gift_attempts set status = 'succeeded', failure_code = null,"
            " payment_ref = 'pi_FAKE_new' where id = %s",
            (attempt,),
        )


def test_the_self_check_finds_a_gift_and_attempt_that_disagree(real_stack: RealStack) -> None:
    """Integration-seams 6.2: a succeeded gift whose attempt never took the money (what a late
    success left behind before 0004), and an attempt that took money whose gift did not."""
    stack, clock = real_stack, real_stack.clock
    church = ready_church(stack)
    tid = church.tenant_id
    with tenant_tx(stack.pool, tid) as conn:
        left = _attempt(conn, tid, clock, payment="pi_FAKE_left")
        row = conn.execute("select gift_id from gift_attempts where id = %s", (left,)).fetchone()
        assert row is not None
        stale = row[0]
        move_gift(conn, stale, "failed", clock, reason="payment_failed", attempt_id=left)
        move_gift(conn, stale, "succeeded", clock, attempt_id=left)
        giver, fund = insert_giver(conn, tid, clock), insert_fund(conn, tid, clock)
        unrecorded = insert_gift(conn, tid, giver, fund, clock)
        took = insert_attempt(conn, tid, unrecorded, clock)
        conn.execute(
            "update gift_attempts set status = 'succeeded', finished_at = %s,"
            " payment_ref = 'pi_FAKE_took' where id = %s",
            (clock.now(), took),
        )
    before = _alerts(stack, tid)
    report = stack.reconciler.run_self_check(tid)
    found = {f for f in report.findings if f.code is FindingCode.GIFT_DISAGREES_WITH_ATTEMPT}
    assert found == {
        Finding(FindingCode.GIFT_DISAGREES_WITH_ATTEMPT, str(stale)),
        Finding(FindingCode.GIFT_DISAGREES_WITH_ATTEMPT, str(unrecorded)),
    }
    assert report.alarming
    assert _alerts(stack, tid) == before + 1  # self_check_failed, once


def _alerts(stack: RealStack, tid: TenantId) -> int:
    with tenant_tx(stack.pool, tid) as conn:
        row = conn.execute("select count(*) from outbox_emails where kind = 'officer_alert'")
        return int(row.fetchall()[0][0])


# --- 2. activated_at -------------------------------------------------------------------------


def _activated_at(pool: Pool, tid: TenantId) -> object:
    with service_tx(pool) as conn:
        row = conn.execute("select activated_at from tenants where id = %s", (tid,)).fetchone()
    assert row is not None
    return row[0]


def test_a_church_is_stamped_the_first_time_it_becomes_active(real_stack: RealStack) -> None:
    stack, clock = real_stack, real_stack.clock
    church = ready_church(stack)
    first = _activated_at(stack.pool, church.tenant_id)
    assert first == clock.now()
    clock.advance(timedelta(days=1))
    with service_tx(stack.pool) as conn:
        T.set_status(conn, church.tenant_id, TenantStatus.SUSPENDED, at=clock.now())
    clock.advance(timedelta(days=1))
    with service_tx(stack.pool) as conn:
        T.set_status(conn, church.tenant_id, TenantStatus.ACTIVE, at=clock.now())
    assert _activated_at(stack.pool, church.tenant_id) == first  # never moved again


def test_when_a_church_first_became_active_never_changes(
    real_stack: RealStack, owner_conn: Conn
) -> None:
    church = ready_church(real_stack)
    for value in ("null", "now()"):
        with pytest.raises(P0001, match="never changes"), owner_conn.transaction():
            owner_conn.execute(
                f"update tenants set activated_at = {value} where id = %s",  # noqa: S608
                (church.tenant_id,),
            )


def test_the_jobs_skip_a_church_never_active_even_after_a_rename(
    real_stack: RealStack, app_pool: Pool
) -> None:
    """The old guess (``updated_at <> created_at``) took a renamed pending church for one
    that had been active, and missed a church activated and stepped back within the same
    instant it was made. ``activated_at`` knows both."""
    stack, clock = real_stack, real_stack.clock
    renamed = make_church(app_pool, clock).tenant_id
    clock.advance(timedelta(minutes=1))
    with service_tx(app_pool) as conn:
        conn.execute(
            "update tenants set display_name = 'Test Renamed', updated_at = %s where id = %s",
            (clock.now(), renamed),
        )
    quick = ready_church(stack, established=False)  # made and activated at the same instant
    with tenant_tx(stack.pool, quick.tenant_id) as conn:
        stack.church_admin.set_church_status(
            conn, quick.officer_principal(), TenantStatus.PENDING, at=clock.now()
        )
    with service_tx(app_pool) as conn:
        visiting = T.churches_for_jobs(conn, charging=False)
        status = conn.execute("select status, created_at = updated_at from tenants where id = %s",
                              (quick.tenant_id,)).fetchone()  # fmt: skip
    assert status == ("pending", True)
    assert quick.tenant_id in visiting
    assert renamed not in visiting


# --- 3. the mail switches ---------------------------------------------------------------------


def test_the_church_mail_switch_is_stored_and_audited(real_stack: RealStack) -> None:
    stack, clock = real_stack, real_stack.clock
    church = ready_church(stack)
    with tenant_tx(stack.pool, church.tenant_id) as conn:
        assert stack.tenancy.get_settings(conn).mail_paused is False
        settings = stack.church_admin.set_church_switches(
            conn, church.officer_principal(), at=clock.now(), mail_paused=True
        )
        assert settings.mail_paused is True
        assert stack.tenancy.get_settings(conn).mail_paused is True
        entry = conn.execute(
            "select action, data from audit_log order by seq desc limit 1"
        ).fetchone()
    assert entry == ("switch.church", '{"mail_paused":true}')


def test_the_global_mail_switch_exists_and_changes_only_in_service_scope(
    app_pool: Pool, clock: FakeClock
) -> None:
    church = make_church(app_pool, clock)
    with service_tx(app_pool) as conn:
        assert T.switches(conn).outgoing_mail_off is False
        T.set_global_switch(
            conn, GlobalSwitch.OUTGOING_MAIL, off=True, reason=SwitchReason.INCIDENT,
            changed_by="operator", at=clock.now(),
        )  # fmt: skip
    with tenant_tx(app_pool, church.tenant_id) as conn:
        assert T.switches(conn).is_off(GlobalSwitch.OUTGOING_MAIL)
        assert conn.execute("update service_switches set is_off = false").rowcount == 0
    with service_tx(app_pool) as conn:
        T.set_global_switch(
            conn, GlobalSwitch.OUTGOING_MAIL, off=False, reason=SwitchReason.RESOLVED,
            changed_by="operator", at=clock.now(),
        )  # fmt: skip
        assert T.switches(conn).outgoing_mail_off is False


def test_job_state_is_service_scope_only(app_pool: Pool, clock: FakeClock) -> None:
    church = make_church(app_pool, clock)
    with service_tx(app_pool) as conn:
        conn.execute(
            "insert into job_state (job, last_started_at) values ('test_job', %s)", (clock.now(),)
        )
    with tenant_tx(app_pool, church.tenant_id) as conn:
        assert conn.execute("select count(*) from job_state").fetchone() == (0,)
        with pytest.raises(errors.InsufficientPrivilege):
            conn.execute(
                "insert into job_state (job, last_started_at) values ('test_other', %s)",
                (clock.now(),),
            )
