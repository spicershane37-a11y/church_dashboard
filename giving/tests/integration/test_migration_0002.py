# SPDX-License-Identifier: AGPL-3.0-or-later
"""Migration 0002 (DECISIONS-AFTER-REVIEW; fix-foundations.md): every rule the database now
enforces, each refused the wrong way and allowed the right way. Each test fails if the rule
it names is removed from the migration (the removals are listed in fix-foundations.md)."""

from __future__ import annotations

import json
from datetime import date, timedelta

import psycopg
import pytest
from psycopg import errors

from giving.contracts.stuck import SET_ASIDE_AFTER_TRIES, StuckKind
from giving.core.clock import FakeClock
from giving.core.errors import Conflict, InvalidInput
from giving.core.ids import ProviderAccountId, ScheduleId, TenantId
from giving.db import service_tx, tenant_tx
from giving.db.pool import Conn, Pool
from giving.db.stuck import stuck_items
from tests.fixtures.factories import (
    account_for,
    append_audit_row,
    fake_sealed,
    grant_role_row,
    insert_fund,
    insert_gift,
    insert_giver,
    insert_payout,
    insert_schedule,
    insert_user,
    make_church,
    owner_tx,
    prepare_for_activation,
)

P0001 = errors.RaiseException


def seq_and_action(conn: Conn) -> list[tuple[int, str, str]]:
    rows = conn.execute("select seq, action, data from audit_log order by seq").fetchall()
    return [(int(r[0]), str(r[1]), str(r[2])) for r in rows]


# --- Decision 17: the audit log is appended only through append_audit -----------------------


def test_the_program_appends_audit_entries_only_through_the_function(
    app_pool: Pool, clock: FakeClock
) -> None:
    church = make_church(app_pool, clock)
    tid = church.tenant_id
    with pytest.raises(errors.InsufficientPrivilege), tenant_tx(app_pool, tid) as conn:
        conn.execute(
            "insert into audit_log (tenant_id, occurred_at, recorded_at, actor_kind, actor_id,"
            " action, subject_kind, subject_id, data)"
            " values (%s, %s, %s, 'system', 'tests', 'test.x', 'church', 'c', '{}')",
            (tid, clock.now(), clock.now()),
        )
    with tenant_tx(app_pool, tid) as conn:
        seq, _ = append_audit_row(conn, tid, clock)
        recorded = conn.execute("select recorded_at from audit_log where seq = %s", (seq,))
        assert recorded.fetchone() is not None
    assert seq == 1


def test_an_audit_entry_goes_only_in_its_own_churchs_log(app_pool: Pool, clock: FakeClock) -> None:
    a, b = make_church(app_pool, clock), make_church(app_pool, clock)
    with (
        pytest.raises(errors.InsufficientPrivilege, match="own transaction"),
        tenant_tx(app_pool, a.tenant_id) as conn,
    ):
        append_audit_row(conn, b.tenant_id, clock)


def test_an_audit_entry_cannot_be_backdated(app_pool: Pool, clock: FakeClock) -> None:
    church = make_church(app_pool, clock)
    tid = church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        append_audit_row(conn, tid, clock)
    slow = FakeClock(clock.now() - timedelta(minutes=4))  # within the allowance
    with tenant_tx(app_pool, tid) as conn:
        append_audit_row(conn, tid, slow)
    backdated = FakeClock(clock.now() - timedelta(minutes=6))
    with pytest.raises(P0001, match="cannot be dated before"), tenant_tx(app_pool, tid) as conn:
        append_audit_row(conn, tid, backdated)


# --- Decision 16: roles only through role_grant / role_remove, logged in the same statement ---


def test_the_program_cannot_write_roles_itself(app_pool: Pool, clock: FakeClock) -> None:
    church = make_church(app_pool, clock)
    tid = church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        user = insert_user(conn, tid, clock)
    for statement, args in (
        (
            "insert into user_roles (tenant_id, user_id, role, granted_at, effective_at)"
            " values (%s, %s, 'officer', %s, %s)",
            (tid, user, clock.now(), clock.now()),
        ),
        ("delete from user_roles", ()),
    ):
        with pytest.raises(errors.InsufficientPrivilege), tenant_tx(app_pool, tid) as conn:
            conn.execute(statement, args)


def test_every_role_change_is_logged_in_the_same_statement(
    app_pool: Pool, clock: FakeClock
) -> None:
    church = make_church(app_pool, clock)
    tid = church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        alice, bob = insert_user(conn, tid, clock), insert_user(conn, tid, clock)
        carol = insert_user(conn, tid, clock)
        grant_role_row(conn, alice, "officer", clock)
        # Since migration 0009 a second officer comes from an officer, a day later; a
        # steward from an officer of a week who did not bring them in.
        now = clock.now()
        conn.execute(
            "select role_grant(%s, 'officer', %s, 'user', %s, %s, %s)",
            (bob, alice, str(alice), now + timedelta(days=1), now),
        )
        week = now + timedelta(days=8)
        clock.set(week)  # by the database's clock too (migration 0012)
        conn.execute(
            "select role_grant(%s, 'steward', %s, 'user', %s, %s, %s)",
            (carol, alice, str(alice), week + timedelta(days=1), week),
        )
        conn.execute("select role_remove(%s, 'steward', 'user', %s, %s)", (carol, str(alice), week))
        # Since migration 0012 an officer in effect leaves only by a change (here: their own).
        conn.execute(
            "select officer_self_removal(%s, 'remove_role', 'user', %s, %s)", (bob, str(bob), week)
        )
        log = seq_and_action(conn)
    assert [action for _, action, _ in log] == [
        "role.granted",
        "role.granted",
        "role.granted",
        "role.grant_cancelled",  # removed before it took effect
        "role.removed",
        "change.applied",
    ]
    assert '"effective_at"' in log[2][2]


def test_a_steward_waits_a_day_and_comes_from_another_active_officer(
    app_pool: Pool, clock: FakeClock
) -> None:
    church = make_church(app_pool, clock)
    tid = church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        alice, bob = insert_user(conn, tid, clock), insert_user(conn, tid, clock)
        grant_role_row(conn, alice, "officer", clock)
    now = clock.now() + timedelta(days=8)  # migration 0009: the granter an officer of a week
    clock.set(now)  # by the database's clock too (migration 0012)
    for by, effective, error in (
        (alice, now, errors.CheckViolation),  # not a day later
        (bob, now + timedelta(days=1), errors.InsufficientPrivilege),  # not an officer
    ):
        with pytest.raises(error), tenant_tx(app_pool, tid) as conn:
            conn.execute(
                "select role_grant(%s, 'steward', %s, 'user', 'x', %s, %s)",
                (bob, by, effective, now),
            )
    with owner_tx(tid) as owner:  # alice leaves (only by a change since 0012: the owner here)
        owner.execute("update users set status = 'disabled' where id = %s", (alice,))
    with pytest.raises(errors.InsufficientPrivilege), tenant_tx(app_pool, tid) as conn:
        conn.execute(
            "select role_grant(%s, 'steward', %s, 'user', 'x', %s, %s)",
            (bob, alice, now + timedelta(days=1), now),
        )


def test_the_last_active_officer_stays(app_pool: Pool, clock: FakeClock) -> None:
    church = make_church(app_pool, clock)
    tid = church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        alice, bob = insert_user(conn, tid, clock), insert_user(conn, tid, clock)
        grant_role_row(conn, alice, "officer", clock)
        conn.execute(  # migration 0009: a second officer comes from an officer, a day later
            "select role_grant(%s, 'officer', %s, 'user', %s, %s, %s)",
            (bob, alice, str(alice), clock.now() + timedelta(days=1), clock.now()),
        )
    with owner_tx(tid) as owner:
        owner.execute("update users set status = 'disabled' where id = %s", (bob,))
    later = clock.now() + timedelta(days=2)
    clock.set(later)
    # Since migration 0012 an officer in effect leaves only by a change: never the last one.
    with pytest.raises(P0001, match="one active officer"), tenant_tx(app_pool, tid) as conn:
        conn.execute(
            "select officer_self_removal(%s, 'remove_role', 'user', %s, %s)",
            (alice, str(alice), later),
        )
    with pytest.raises(errors.InsufficientPrivilege), tenant_tx(app_pool, tid) as conn:
        conn.execute("select role_remove(%s, 'officer', 'system', 'x', %s)", (alice, later))
    with pytest.raises(errors.NoDataFound), tenant_tx(app_pool, tid) as conn:
        conn.execute("select role_remove(%s, 'leader', 'system', 'x', %s)", (alice, later))


def test_roles_are_changed_only_in_a_churchs_transaction(app_pool: Pool, clock: FakeClock) -> None:
    church = make_church(app_pool, clock)
    with tenant_tx(app_pool, church.tenant_id) as conn:
        user = insert_user(conn, church.tenant_id, clock)
    for call in (
        "select role_grant(%s, 'officer', null, 'system', 'x', %s, %s)",
        "select role_remove(%s, 'officer', 'system', 'x', %s)",
    ):
        args = (user, clock.now(), clock.now()) if "grant" in call else (user, clock.now())
        with pytest.raises(errors.InsufficientPrivilege), service_tx(app_pool) as conn:
            conn.execute(call, args)
    with pytest.raises(errors.InsufficientPrivilege), service_tx(app_pool) as conn:
        conn.execute(
            "select append_audit(null, %s, 'system', 'x', 'test.x', 'church', 'c', null, null,"
            " '{}')",
            (clock.now(),),
        )


# --- Decisions 26, 27 and review T6: activation and the church's own status moves -----------


def test_a_church_needs_its_keys_and_an_active_officer_to_be_active(
    app_pool: Pool, clock: FakeClock
) -> None:
    church = make_church(app_pool, clock)
    tid = church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        account_for(conn, tid, clock)
    with pytest.raises(P0001, match="active officer"), tenant_tx(app_pool, tid) as conn:
        conn.execute("select set_tenant_status(%s, 'active', %s)", (tid, clock.now()))
    with tenant_tx(app_pool, tid) as conn:  # an officer, but no keys yet
        grant_role_row(conn, insert_user(conn, tid, clock), "officer", clock)
    with pytest.raises(P0001, match="data keys"), tenant_tx(app_pool, tid) as conn:
        conn.execute("select set_tenant_status(%s, 'active', %s)", (tid, clock.now()))
    with tenant_tx(app_pool, tid) as conn:
        conn.execute(
            "insert into tenant_keys (tenant_id, kind, version, kek_id, kek_version,"
            " wrapped_key, created_at) values (%s, 'seal', 1, 'k', 1, %s, %s)",
            (tid, b"FAKE", clock.now()),
        )
    with pytest.raises(P0001, match="data keys"), tenant_tx(app_pool, tid) as conn:
        conn.execute("select set_tenant_status(%s, 'active', %s)", (tid, clock.now()))
    with tenant_tx(app_pool, tid) as conn:
        conn.execute(
            "insert into tenant_keys (tenant_id, kind, version, kek_id, kek_version,"
            " wrapped_key, created_at) values (%s, 'index', 1, 'k', 1, %s, %s)",
            (tid, b"FAKE", clock.now()),
        )
    with owner_tx(tid) as owner:  # every officer disabled (the owner, past the 0012 guard)
        owner.execute("update users set status = 'disabled'")
    with pytest.raises(P0001, match="active officer"), tenant_tx(app_pool, tid) as conn:
        conn.execute("select set_tenant_status(%s, 'active', %s)", (tid, clock.now()))
    # A new officer: with none active, only the operator adds one, 72 hours later (0009).
    with tenant_tx(app_pool, tid) as conn:
        later = clock.now() + timedelta(hours=72)
        conn.execute(
            "select role_grant(%s, 'officer', null, 'operator', 'ops-cli', %s, %s)",
            (insert_user(conn, tid, clock), later, clock.now()),
        )
    with tenant_tx(app_pool, tid) as conn:
        prepare_for_activation(conn, tid, clock, officer=False)
        conn.execute("select set_tenant_status(%s, 'active', %s)", (tid, later))


def test_a_church_moves_itself_only_between_pending_and_active(
    app_pool: Pool, clock: FakeClock
) -> None:
    church = make_church(app_pool, clock)
    tid = church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        account_for(conn, tid, clock)
        prepare_for_activation(conn, tid, clock)
        conn.execute("select set_tenant_status(%s, 'active', %s)", (tid, clock.now()))
    for status in ("suspended", "closed"):
        with pytest.raises(errors.InsufficientPrivilege), tenant_tx(app_pool, tid) as conn:
            conn.execute("select set_tenant_status(%s, %s, %s)", (tid, status, clock.now()))
    with service_tx(app_pool) as conn:
        conn.execute("select set_tenant_status(%s, 'suspended', %s)", (tid, clock.now()))
    with pytest.raises(errors.InsufficientPrivilege), tenant_tx(app_pool, tid) as conn:
        conn.execute("select set_tenant_status(%s, 'active', %s)", (tid, clock.now()))
    with tenant_tx(app_pool, tid) as conn:
        assert conn.execute("select status from tenants").fetchone() == ("suspended",)


def test_first_keys_are_made_with_the_church_in_service_scope_once(
    app_pool: Pool, clock: FakeClock
) -> None:
    church = make_church(app_pool, clock)
    tid = church.tenant_id
    call = "select add_first_church_keys(%s, 'local', 1, %s, %s, %s)"
    with pytest.raises(errors.InsufficientPrivilege), tenant_tx(app_pool, tid) as conn:
        conn.execute(call, (tid, b"S", b"I", clock.now()))
    with pytest.raises(errors.NoDataFound), service_tx(app_pool) as conn:
        conn.execute(call, (TenantId(tid.__class__(int=1)), b"S", b"I", clock.now()))
    for _ in range(2):
        with service_tx(app_pool) as conn:
            conn.execute(call, (tid, b"S", b"I", clock.now()))
    with tenant_tx(app_pool, tid) as conn:
        keys = conn.execute("select kind, version, wrapped_key from tenant_keys order by kind")
        assert [(k, v, bytes(w)) for k, v, w in keys] == [("index", 1, b"I"), ("seal", 1, b"S")]


# --- Data keys (contract-gaps 61, 62) ----------------------------------------------------------


def test_data_keys_are_added_in_order_and_retired_for_good(
    app_pool: Pool, clock: FakeClock
) -> None:
    church = make_church(app_pool, clock)
    tid = church.tenant_id
    insert = (
        "insert into tenant_keys (tenant_id, kind, version, kek_id, kek_version, wrapped_key,"
        " created_at, retired_at) values (%s, 'seal', %s, 'k', 1, 'FAKE', %s, %s)"
    )
    with tenant_tx(app_pool, tid) as conn:
        conn.execute(insert, (tid, 1, clock.now(), None))
    for version, retired, message in (
        (3, None, "next number"),
        (2, clock.now(), "not retired"),
    ):
        with pytest.raises(P0001, match=message), tenant_tx(app_pool, tid) as conn:
            conn.execute(insert, (tid, version, clock.now(), retired))
    with tenant_tx(app_pool, tid) as conn:
        conn.execute(insert, (tid, 2, clock.now(), None))
        conn.execute("update tenant_keys set retired_at = %s where version = 1", (clock.now(),))
    with pytest.raises(P0001, match="stays retired"), tenant_tx(app_pool, tid) as conn:
        conn.execute("update tenant_keys set retired_at = null where version = 1")
    with pytest.raises(P0001, match="newest"), tenant_tx(app_pool, tid) as conn:
        conn.execute("update tenant_keys set retired_at = %s where version = 2", (clock.now(),))
    with tenant_tx(app_pool, tid) as conn:  # a re-wrap is allowed
        conn.execute("update tenant_keys set kek_version = 2, wrapped_key = 'FAKE2'")


# --- Processor accounts, schedules ---------------------------------------------------------------


def test_a_schedule_names_its_set_up_page_once_while_it_is_set_up(
    app_pool: Pool, clock: FakeClock
) -> None:
    from giving.scheduler.service import Scheduler

    church = make_church(app_pool, clock)
    tid = church.tenant_id
    scheduler = Scheduler(None)  # type: ignore[arg-type] - set_setup_checkout needs no deps
    with tenant_tx(app_pool, tid) as conn:
        account = ProviderAccountId(account_for(conn, tid, clock))
        giver, fund = insert_giver(conn, tid, clock), insert_fund(conn, tid, clock)
        schedule = ScheduleId(insert_schedule(conn, tid, giver, fund, clock))
        scheduler.set_setup_checkout(
            conn, schedule, checkout_ref="cs_FAKE1", account_id=account, at=clock.now()
        )
        with pytest.raises(Conflict):
            scheduler.set_setup_checkout(
                conn, schedule, checkout_ref="cs_FAKE2", account_id=account, at=clock.now()
            )
    for change in ("setup_checkout_ref = 'cs_FAKE3'", "setup_provider_account_id = null"):
        with pytest.raises((P0001, errors.CheckViolation)), tenant_tx(app_pool, tid) as conn:
            conn.execute(f"update schedules set {change}")  # noqa: S608 - fixed text


# --- Decided once: unmatched payments, acknowledgements --------------------------------------


def test_an_unmatched_payment_is_decided_once(app_pool: Pool, clock: FakeClock) -> None:
    church = make_church(app_pool, clock)
    tid = church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        account = account_for(conn, tid, clock)
        user = insert_user(conn, tid, clock)
        conn.execute(
            "insert into unmatched_payments (tenant_id, provider_account_id, payment_ref,"
            " amount_cents, reason_code, seen_at) values (%s, %s, 'pi_FAKE1', 100,"
            " 'gift_cancelled', %s)",
            (tid, account, clock.now()),
        )
    with pytest.raises(errors.InsufficientPrivilege), tenant_tx(app_pool, tid) as conn:
        conn.execute("update unmatched_payments set amount_cents = 200")
    with pytest.raises(errors.CheckViolation), tenant_tx(app_pool, tid) as conn:
        conn.execute(
            "update unmatched_payments set status = 'resolved', resolution_code ="
            " 'kept_as_new_gift', resolved_at = %s, resolved_by = %s",
            (clock.now(), user),
        )
    resolve = (
        "update unmatched_payments set status = 'resolved', resolution_code = 'not_a_gift',"
        " resolved_at = %s, resolved_by = %s"
    )
    with tenant_tx(app_pool, tid) as conn:
        conn.execute(resolve, (clock.now(), user))
    with pytest.raises(P0001, match="decided once"), tenant_tx(app_pool, tid) as conn:
        conn.execute(resolve, (clock.now(), user))


def test_a_deposit_line_and_a_payout_change_are_acknowledged_once(
    app_pool: Pool, clock: FakeClock
) -> None:
    church = make_church(app_pool, clock)
    tid = church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        payout = insert_payout(
            conn, tid, clock, arrival=date(2026, 11, 3), reconcile_status="mismatch"
        )
        user = insert_user(conn, tid, clock)
        conn.execute(
            "insert into payout_lines (tenant_id, payout_id, processor_ref, category,"
            " gross_cents, fee_cents, net_cents, created_at)"
            " values (%s, %s, 'txn_FAKE1', 'reserve', -500, 0, -500, %s)",
            (tid, payout, clock.now()),
        )
        conn.execute(
            "insert into payout_status_changes (tenant_id, payout_id, from_status, to_status,"
            " seen_at) values (%s, %s, 'paid', 'failed', %s)",
            (tid, payout, clock.now()),
        )
    ack = "update {} set ack_code = %s, ack_note_sealed = %s, ack_by = %s, ack_at = %s"
    for table in ("payout_lines", "payout_status_changes"):
        with pytest.raises(errors.CheckViolation), tenant_tx(app_pool, tid) as conn:
            conn.execute(f"update {table} set ack_code = 'other'")  # noqa: S608 - fixed names
        with tenant_tx(app_pool, tid) as conn:
            conn.execute(ack.format(table), ("processor_reserve", fake_sealed(), user, clock.now()))
        with pytest.raises(P0001, match="once"), tenant_tx(app_pool, tid) as conn:
            conn.execute(ack.format(table), ("other", fake_sealed(), user, clock.now()))
    with pytest.raises(errors.InsufficientPrivilege), tenant_tx(app_pool, tid) as conn:
        conn.execute("delete from payout_status_changes")


# --- Append-only additions, settings limits, sessions --------------------------------------------


def test_the_new_append_only_tables_refuse_change(app_pool: Pool, clock: FakeClock) -> None:
    church = make_church(app_pool, clock)
    tid = church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        fund = insert_fund(conn, tid, clock)
        conn.execute(
            "insert into rate_check_payments (tenant_id, payment_ref, counted_at)"
            " values (%s, 'pi_FAKE1', %s)",
            (tid, clock.now()),
        )
        snapshot = conn.execute(
            "insert into totals_snapshots (tenant_id, year, seq, watermark_at, published_at)"
            " values (%s, 2026, 1, %s, %s) returning id",
            (tid, clock.now(), clock.now()),
        ).fetchone()
        assert snapshot is not None
    later = FakeClock(clock.now() + timedelta(hours=1))  # counted again later: still once
    with pytest.raises(errors.UniqueViolation), tenant_tx(app_pool, tid) as conn:
        conn.execute(
            "insert into rate_check_payments (tenant_id, payment_ref, counted_at)"
            " values (%s, 'pi_FAKE1', %s)",
            (tid, later.now()),
        )
    with pytest.raises(errors.CheckViolation), tenant_tx(app_pool, tid) as conn:
        conn.execute(
            "insert into totals_snapshot_cells (tenant_id, snapshot_id, fund_id, hidden,"
            " net_cents) values (%s, %s, %s, true, 100)",
            (tid, snapshot[0], fund),
        )
    with pytest.raises(errors.CheckViolation), tenant_tx(app_pool, tid) as conn:
        conn.execute(
            "insert into totals_snapshot_cells (tenant_id, snapshot_id, quarter, month, hidden,"
            " net_cents) values (%s, %s, 1, 4, false, 100)",
            (tid, snapshot[0]),
        )
    for table in ("rate_check_payments", "totals_snapshots"):
        with pytest.raises(errors.InsufficientPrivilege), tenant_tx(app_pool, tid) as conn:
            conn.execute(f"delete from {table}")  # noqa: S608 - fixed names


def test_fee_rates_and_the_entered_rate_stay_within_the_limits(
    app_pool: Pool, clock: FakeClock
) -> None:
    church = make_church(app_pool, clock)
    tid = church.tenant_id
    too_high = {
        "version": 1,
        "card": {"pct_bp": 501, "fixed_cents": 30, "cap_cents": None},
        "bank": {"pct_bp": 80, "fixed_cents": 0, "cap_cents": 500},
    }
    with pytest.raises(errors.CheckViolation), tenant_tx(app_pool, tid) as conn:
        conn.execute("update tenant_settings set fee_rates = %s", (json.dumps(too_high),))
    with pytest.raises(errors.CheckViolation), tenant_tx(app_pool, tid) as conn:
        conn.execute(
            "update rate_check set state = 'church_says_approved', expected_card_pct_bp = 220,"
            " expected_card_fixed_cents = 101"
        )


def test_a_stepped_up_session_has_confirmed_a_code(app_pool: Pool, clock: FakeClock) -> None:
    church = make_church(app_pool, clock)
    tid = church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        user = insert_user(conn, tid, clock)
    insert = (
        "insert into sessions (tenant_id, token_hash, subject_kind, user_id, created_at,"
        " expires_at, last_seen_at, stepped_up_at, code_confirmed_at)"
        " values (%s, %s, 'user', %s, %s, %s, %s, %s, %s)"
    )
    now = clock.now()
    with pytest.raises(errors.CheckViolation), tenant_tx(app_pool, tid) as conn:
        conn.execute(insert, (tid, b"a" * 32, user, now, now + timedelta(hours=1), now, now, None))
    with tenant_tx(app_pool, tid) as conn:
        conn.execute(insert, (tid, b"b" * 32, user, now, now + timedelta(hours=1), now, None, now))


# --- R1, R2: items set aside (giving.db.stuck) ------------------------------------------------


def test_an_item_that_keeps_failing_is_set_aside_once_and_counted(
    app_pool: Pool, clock: FakeClock
) -> None:
    church = make_church(app_pool, clock)
    tid = church.tenant_id
    kind = StuckKind.PROVIDER_EVENT
    states = []
    with tenant_tx(app_pool, tid) as conn:
        for _ in range(SET_ASIDE_AFTER_TRIES + 1):
            states.append(
                stuck_items.record_failure(
                    conn, kind=kind, subject_id="evt_FAKE1", error_code="objectgone", at=clock.now()
                )
            )
        assert stuck_items.is_set_aside(conn, kind=kind, subject_id="evt_FAKE1")
        [item] = stuck_items.set_aside_items(conn)
        assert (item.kind, item.subject_id, item.tries) == (kind, "evt_FAKE1", 6)
        stuck_items.resolve(conn, kind=kind, subject_id="evt_FAKE1", at=clock.now())
        assert not stuck_items.is_set_aside(conn, kind=kind, subject_id="evt_FAKE1")
        again = stuck_items.record_failure(
            conn, kind=kind, subject_id="evt_FAKE1", error_code="objectgone", at=clock.now()
        )
        with pytest.raises(InvalidInput):
            stuck_items.record_failure(
                conn, kind=kind, subject_id="x", error_code="A message", at=clock.now()
            )
    assert [s.newly_set_aside for s in states] == [False] * 4 + [True, False]
    assert [s.set_aside for s in states] == [False] * 4 + [True, True]
    assert (again.tries, again.set_aside) == (1, False)


def test_rows_of_the_new_tables_never_cross_churches(app_pool: Pool, clock: FakeClock) -> None:
    a, b = make_church(app_pool, clock), make_church(app_pool, clock)
    with tenant_tx(app_pool, a.tenant_id) as conn:
        stuck_items.record_failure(
            conn, kind=StuckKind.PAYOUT, subject_id="po_FAKE1", error_code="x", at=clock.now()
        )
        giver, fund = insert_giver(conn, a.tenant_id, clock), insert_fund(conn, a.tenant_id, clock)
        insert_gift(conn, a.tenant_id, giver, fund, clock)
    with tenant_tx(app_pool, b.tenant_id) as conn:
        assert conn.execute("select count(*) from stuck_items").fetchone() == (0,)
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(
                "insert into stuck_items (tenant_id, kind, subject_id, tries, last_error_code,"
                " first_failed_at, last_failed_at) values (%s, 'payout', 'p', 1, 'x', %s, %s)",
                (a.tenant_id, clock.now(), clock.now()),
            )
