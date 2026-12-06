# SPDX-License-Identifier: AGPL-3.0-or-later
"""The rules the database itself enforces (ENGINEERING-STANDARDS M2, M3, M7, D12, D18;
BUILD.md Phase 0 "Trigger tests")."""

from __future__ import annotations

import hashlib
import json
from datetime import date, timedelta

import psycopg
import pytest
from psycopg import errors, sql

from giving.contracts.ledger import GIFT_TRANSITIONS, GiftStatus
from giving.contracts.provider import ALL_MONEY_ROUTES, Capabilities, KeyKind
from giving.core.clock import FakeClock
from giving.core.ids import TenantId
from giving.db import tenant_tx
from giving.db.pool import Conn, Pool
from tests.conftest import TestDatabase
from tests.fixtures.factories import (
    SAFE_CAPABILITIES,
    PopulatedChurch,
    fake_sealed,
    insert_fund,
    insert_gift,
    insert_giver,
    insert_payment_method,
    insert_payout,
    insert_schedule,
    insert_user,
    make_church,
    move_gift,
    owner_tx,
    populate_church,
    succeed_gift,
)

P0001 = errors.RaiseException


@pytest.fixture
def church(app_pool: Pool, clock: FakeClock) -> PopulatedChurch:
    return populate_church(app_pool, clock)


APPEND_ONLY = ["adjustments", "audit_log", "gift_events", "month_signoffs"]


@pytest.mark.parametrize("table", APPEND_ONLY)
def test_append_only_tables_refuse_update_and_delete_even_for_the_owner(
    owner_conn: Conn, church: PopulatedChurch, table: str
) -> None:
    tid = str(church.church.tenant_id)
    for statement in (
        sql.SQL("update {} set tenant_id = tenant_id").format(sql.Identifier(table)),
        sql.SQL("delete from {}").format(sql.Identifier(table)),
        sql.SQL("truncate {} cascade").format(sql.Identifier(table)),
    ):
        with pytest.raises(P0001, match="append-only"), owner_conn.transaction():
            owner_conn.execute("select set_config('app.tenant_id', %s, true)", (tid,))
            owner_conn.execute(statement)


@pytest.mark.parametrize("table", [*APPEND_ONLY, "authorizations"])
def test_append_only_tables_refuse_update_and_delete_for_the_program(
    app_pool: Pool, church: PopulatedChurch, table: str
) -> None:
    for statement in (
        sql.SQL("update {} set tenant_id = tenant_id").format(sql.Identifier(table)),
        sql.SQL("delete from {}").format(sql.Identifier(table)),
    ):
        with (
            pytest.raises(errors.InsufficientPrivilege),
            tenant_tx(app_pool, church.church.tenant_id) as conn,
        ):
            conn.execute(statement)


def test_an_authorization_can_be_revoked_once_and_otherwise_never_changes(
    app_pool: Pool, owner_conn: Conn, church: PopulatedChurch, clock: FakeClock
) -> None:
    tid = church.church.tenant_id
    with owner_conn.transaction(force_rollback=True):
        owner_conn.execute("select set_config('app.tenant_id', %s, true)", (str(tid),))
        # Review H9 (M4): revoking cannot carry any other change with it.
        with pytest.raises(P0001, match="append-only"), owner_conn.transaction():
            owner_conn.execute(
                "update authorizations set revoked_at = accepted_at,"
                " revoked_reason_code = 'giver_stopped', wording_version = 'draft-2'"
            )
    with tenant_tx(app_pool, tid) as conn:
        later = clock.now() + timedelta(days=3)
        changed = conn.execute(
            "update authorizations set revoked_at = %s, revoked_reason_code = 'giver_stopped'"
            " where giver_id = %s",
            (later, church.giver_id),
        ).rowcount
        assert changed == 1
    with pytest.raises(P0001, match="append-only"), tenant_tx(app_pool, tid) as conn:
        conn.execute(
            "update authorizations set revoked_at = %s where giver_id = %s",
            (later + timedelta(days=1), church.giver_id),
        )
    with owner_conn.transaction(force_rollback=True):
        owner_conn.execute("select set_config('app.tenant_id', %s, true)", (str(tid),))
        with pytest.raises(P0001, match="append-only"), owner_conn.transaction():
            owner_conn.execute("update authorizations set wording_version = 'draft-2'")
        with pytest.raises(P0001, match="append-only"), owner_conn.transaction():
            owner_conn.execute("delete from authorizations")


def test_an_authorization_records_the_key_version_inside_its_sealed_text(
    app_pool: Pool, church: PopulatedChurch, clock: FakeClock
) -> None:
    with pytest.raises(errors.CheckViolation), tenant_tx(app_pool, church.church.tenant_id) as conn:
        conn.execute(
            "insert into authorizations (tenant_id, giver_id, kind, wording_version,"
            " text_sealed, text_key_version, text_sha256, accepted_at)"
            " values (%s, %s, 'one_time_bank', 'draft-1', %s, 2, %s, %s)",
            (
                church.church.tenant_id,
                church.giver_id,
                fake_sealed(),  # sealed under key version 1
                hashlib.sha256(b"DRAFT. The text shown.").digest(),
                clock.now(),
            ),
        )


def _new_gift(app_pool: Pool, church: PopulatedChurch, clock: FakeClock) -> object:
    with tenant_tx(app_pool, church.church.tenant_id) as conn:
        return insert_gift(conn, church.church.tenant_id, church.giver_id, church.fund_id, clock)


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("amount_cents", sql.SQL("amount_cents + 1")),
        ("fee_cover_cents", sql.SQL("fee_cover_cents + 1")),
        ("fund_id", sql.Placeholder("other_fund")),
        ("giver_id", sql.Placeholder("other_giver")),
        ("succeeded_at", sql.NULL),
        ("effective_date", sql.SQL("effective_date + 1")),
        ("payment_ref", sql.Literal("pi_FAKE_changed")),
    ],
)
def test_a_succeeded_gift_never_changes_its_money_facts(
    app_pool: Pool, church: PopulatedChurch, clock: FakeClock, column: str, value: sql.Composable
) -> None:
    tid = church.church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        other_fund = insert_fund(conn, tid, clock)
        other_giver = insert_giver(conn, tid, clock)
        gift = insert_gift(conn, tid, church.giver_id, church.fund_id, clock)
        succeed_gift(conn, gift, clock)
    statement = sql.SQL("update gifts set {} = {} where id = %(gift)s").format(
        sql.Identifier(column), value
    )
    params = {"gift": gift, "other_fund": other_fund, "other_giver": other_giver}
    with pytest.raises(P0001), tenant_tx(app_pool, tid) as conn:
        conn.execute(statement, params)


def test_an_unsucceeded_gift_can_be_corrected(
    app_pool: Pool, church: PopulatedChurch, clock: FakeClock
) -> None:
    gift = _new_gift(app_pool, church, clock)
    with tenant_tx(app_pool, church.church.tenant_id) as conn:
        assert (
            conn.execute("update gifts set amount_cents = 7500 where id = %s", (gift,)).rowcount
            == 1
        )


def test_a_gift_cannot_be_created_succeeded_or_deleted(
    app_pool: Pool, owner_conn: Conn, church: PopulatedChurch, clock: FakeClock
) -> None:
    tid = church.church.tenant_id
    with pytest.raises((P0001, errors.CheckViolation)), tenant_tx(app_pool, tid) as conn:
        insert_gift(conn, tid, church.giver_id, church.fund_id, clock, status="succeeded")
    with pytest.raises(errors.InsufficientPrivilege), tenant_tx(app_pool, tid) as conn:
        conn.execute("delete from gifts")
    with owner_conn.transaction(force_rollback=True):
        owner_conn.execute("select set_config('app.tenant_id', %s, true)", (str(tid),))
        with pytest.raises(P0001, match="never deleted"), owner_conn.transaction():
            owner_conn.execute("delete from gifts")
        with pytest.raises(P0001, match="append-only"), owner_conn.transaction():
            owner_conn.execute("truncate gifts cascade")
        with pytest.raises(P0001, match="never change"), owner_conn.transaction():
            owner_conn.execute("update gifts set due_date = due_date + 1")


def test_the_database_status_machine_is_exactly_the_contract(owner_conn: Conn) -> None:
    allowed = set()
    for current in GiftStatus:
        for new in GiftStatus:
            row = owner_conn.execute(
                "select gift_transition_allowed(%s, %s)", (current.value, new.value)
            ).fetchone()
            assert row is not None
            if row[0]:
                allowed.add((current, new))
    assert allowed == set(GIFT_TRANSITIONS)


@pytest.mark.parametrize(
    ("path", "refused"),
    [
        (["pending", "processing", "succeeded"], None),
        (["unknown", "failed", "succeeded"], None),
        (["pending", "processing", "pending"], "processing to pending"),
        (["cancelled", "pending"], "cancelled to pending"),
        (["pending", "created"], "pending to created"),
    ],
)
def test_the_database_refuses_illegal_status_moves(
    app_pool: Pool, church: PopulatedChurch, clock: FakeClock, path: list[str], refused: str | None
) -> None:
    gift = _new_gift(app_pool, church, clock)
    tid = church.church.tenant_id
    if refused is None:
        with tenant_tx(app_pool, tid) as conn:
            for status in path:
                move_gift(conn, gift, status, clock)  # type: ignore[arg-type]
        return
    with pytest.raises(P0001, match=refused), tenant_tx(app_pool, tid) as conn:
        for status in path:
            move_gift(conn, gift, status, clock)  # type: ignore[arg-type]


def test_a_status_change_to_the_same_status_is_not_a_move(
    app_pool: Pool, church: PopulatedChurch, clock: FakeClock
) -> None:
    gift = _new_gift(app_pool, church, clock)
    with tenant_tx(app_pool, church.church.tenant_id) as conn:
        conn.execute("update gifts set updated_at = updated_at where id = %s", (gift,))


def test_the_second_gift_for_the_same_schedule_and_date_is_refused(
    app_pool: Pool, church: PopulatedChurch, clock: FakeClock
) -> None:
    tid = church.church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        schedule_id = conn.execute("select id from schedules").fetchone()
    assert schedule_id is not None
    with (
        pytest.raises(errors.UniqueViolation, match="gifts_one_per_schedule_and_date"),
        tenant_tx(app_pool, tid) as conn,
    ):
        insert_gift(
            conn,
            tid,
            church.giver_id,
            church.fund_id,
            clock,
            schedule_id=schedule_id[0],
            due_date=date(2027, 1, 1),
        )
    with tenant_tx(app_pool, tid) as conn:
        insert_gift(
            conn,
            tid,
            church.giver_id,
            church.fund_id,
            clock,
            schedule_id=schedule_id[0],
            due_date=date(2027, 2, 1),
        )


def test_the_idempotency_key_must_be_derived_from_the_attempt(
    app_pool: Pool, church: PopulatedChurch, clock: FakeClock
) -> None:
    gift = _new_gift(app_pool, church, clock)
    with pytest.raises(errors.CheckViolation), tenant_tx(app_pool, church.church.tenant_id) as conn:
        conn.execute(
            "insert into gift_attempts (tenant_id, gift_id, attempt_no, kind,"
            " provider_account_id, amount_cents, idempotency_key, started_at)"
            " select tenant_id, id, 1, 'saved_charge', provider_account_id, total_cents,"
            " 'my-own-label', %s from gifts where id = %s",
            (clock.now(), gift),
        )


def test_a_row_cannot_point_at_another_churchs_row(app_pool: Pool, clock: FakeClock) -> None:
    a, b = populate_church(app_pool, clock), populate_church(app_pool, clock)
    tid = a.church.tenant_id
    with pytest.raises(errors.ForeignKeyViolation), tenant_tx(app_pool, tid) as conn:
        insert_gift(conn, tid, b.giver_id, a.fund_id, clock)
    with pytest.raises(errors.ForeignKeyViolation), tenant_tx(app_pool, tid) as conn:
        insert_gift(conn, tid, a.giver_id, b.fund_id, clock)


@pytest.mark.parametrize("status", ["mismatch", "pending"])
def test_a_month_cannot_be_signed_while_a_payout_is_unmatched(
    app_pool: Pool, clock: FakeClock, status: str
) -> None:
    church = make_church(app_pool, clock)
    tid = church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        user = insert_user(conn, tid, clock)
        insert_payout(conn, tid, clock, arrival=date(2026, 10, 1), reconcile_status="matched")
        insert_payout(conn, tid, clock, arrival=date(2026, 10, 31), reconcile_status=status)
        insert_payout(conn, tid, clock, arrival=date(2026, 11, 1), reconcile_status=status)
    sign = (
        "insert into month_signoffs (tenant_id, month, signed_by, signed_at, totals)"
        " values (%s, %s, %s, %s, '{}')"
    )
    with (
        pytest.raises(P0001, match="2026-10 cannot be signed off"),
        tenant_tx(app_pool, tid) as conn,
    ):
        conn.execute(sign, (tid, date(2026, 10, 1), user, clock.now()))
    with tenant_tx(app_pool, tid) as conn:
        conn.execute(sign, (tid, date(2026, 9, 1), user, clock.now()))
        conn.execute(
            "update payouts set reconcile_status = 'matched', mismatch_cents = 0,"
            " reconciled_at = %s where arrival_date = '2026-10-31'",
            (clock.now(),),
        )
        conn.execute(sign, (tid, date(2026, 10, 1), user, clock.now()))


def test_another_churchs_mismatch_does_not_block_this_church(
    app_pool: Pool, clock: FakeClock
) -> None:
    a, b = make_church(app_pool, clock), make_church(app_pool, clock)
    with tenant_tx(app_pool, b.tenant_id) as conn:
        insert_payout(
            conn, b.tenant_id, clock, arrival=date(2026, 10, 5), reconcile_status="mismatch"
        )
    with tenant_tx(app_pool, a.tenant_id) as conn:
        user = insert_user(conn, a.tenant_id, clock)
        conn.execute(
            "insert into month_signoffs (tenant_id, month, signed_by, signed_at, totals)"
            " values (%s, '2026-10-01', %s, %s, '{}')",
            (a.tenant_id, user, clock.now()),
        )


def _account(
    conn: Conn,
    tid: object,
    clock: FakeClock,
    caps: dict[str, object],
    mode: str,
    *,
    with_secret: bool = True,
) -> None:
    """An active account written straight in, to prove the CHECKs. Since migration 0009 only
    the owner (through ``church_change_apply``) may make an account active, so the CHECKs
    are proved as the owner; ``conn`` (the program's own transaction) is not used."""
    del conn
    now = clock.now()
    with owner_tx(TenantId(tid)) as owner:  # type: ignore[arg-type]
        owner.execute(
            "insert into provider_accounts (tenant_id, processor, mode, key_sealed,"
            " webhook_secret_sealed, capabilities, capabilities_probed_at, status, created_at,"
            " updated_at) values (%s, 'stripe', %s, %s, %s, %s, %s, 'active', %s, %s)",
            (tid, mode, fake_sealed(), fake_sealed() if with_secret else None, json.dumps(caps),
             now, now, now),
        )  # fmt: skip


@pytest.mark.parametrize(
    "routes",
    [[], sorted(r.value for r in ALL_MONEY_ROUTES)[1:], None],
    ids=["none", "one-missing", "absent"],
)
def test_an_account_is_active_only_when_every_money_route_was_refused(
    app_pool: Pool, clock: FakeClock, routes: list[str] | None
) -> None:
    """Decision 29: the probe must have seen the processor refuse every money route."""
    church = make_church(app_pool, clock)
    caps: dict[str, object] = {**SAFE_CAPABILITIES.to_json(), "livemode": True}
    if routes is None:
        del caps["refused_routes"]
    else:
        caps["refused_routes"] = routes
    with (
        pytest.raises(errors.CheckViolation, match="active_refused_every_route"),
        tenant_tx(app_pool, church.tenant_id) as conn,
    ):
        _account(conn, church.tenant_id, clock, caps, "live")


def test_an_active_account_has_its_webhook_secret(app_pool: Pool, clock: FakeClock) -> None:
    """Contract-gaps 14: the secret may come after the account, but before it is active."""
    church = make_church(app_pool, clock)
    caps = {**SAFE_CAPABILITIES.to_json(), "livemode": True}
    with (
        pytest.raises(errors.CheckViolation, match="active_has_webhook_secret"),
        tenant_tx(app_pool, church.tenant_id) as conn,
    ):
        _account(conn, church.tenant_id, clock, caps, "live", with_secret=False)


@pytest.mark.parametrize(
    "unsafe",
    [
        {"can_refund": True},
        {"can_payout": True},
        {"can_transfer": True},
        {"can_edit_bank": True},
        {"key_kind": KeyKind.UNRESTRICTED.value},
        {"can_refund": None},
    ],
)
def test_an_account_cannot_be_active_with_a_key_that_can_move_money(
    app_pool: Pool, clock: FakeClock, unsafe: dict[str, object]
) -> None:
    church = make_church(app_pool, clock)
    caps = {**SAFE_CAPABILITIES.to_json(), "livemode": True, **unsafe}
    caps = {k: v for k, v in caps.items() if v is not None}
    with (
        pytest.raises(errors.CheckViolation, match="active_key_is_safe"),
        tenant_tx(app_pool, church.tenant_id) as conn,
    ):
        _account(conn, church.tenant_id, clock, caps, "live")


def test_a_safe_live_account_can_be_active_but_only_one_at_a_time(
    app_pool: Pool, clock: FakeClock
) -> None:
    church = make_church(app_pool, clock)
    live = Capabilities(
        can_refund=False,
        can_payout=False,
        can_transfer=False,
        can_edit_bank=False,
        can_create_payments=True,
        key_kind=KeyKind.RESTRICTED,
        livemode=True,
        refused_routes=ALL_MONEY_ROUTES,
    )
    with tenant_tx(app_pool, church.tenant_id) as conn:
        _account(conn, church.tenant_id, clock, dict(live.to_json()), "live")
    with pytest.raises(errors.UniqueViolation), tenant_tx(app_pool, church.tenant_id) as conn:
        _account(conn, church.tenant_id, clock, dict(live.to_json()), "live")


def test_a_test_mode_probe_cannot_activate_a_live_account(app_pool: Pool, clock: FakeClock) -> None:
    church = make_church(app_pool, clock)
    with (
        pytest.raises(errors.CheckViolation, match="mode_matches_probe"),
        tenant_tx(app_pool, church.tenant_id) as conn,
    ):
        _account(conn, church.tenant_id, clock, dict(SAFE_CAPABILITIES.to_json()), "live")


def test_a_statement_is_kept_as_sent(
    app_pool: Pool, owner_conn: Conn, church: PopulatedChurch, clock: FakeClock
) -> None:
    tid = church.church.tenant_id
    with owner_conn.transaction(force_rollback=True):
        owner_conn.execute("select set_config('app.tenant_id', %s, true)", (str(tid),))
        # Review H9 (M12): recording the sending cannot carry any other change with it.
        with pytest.raises(P0001, match="kept as sent"), owner_conn.transaction():
            owner_conn.execute(
                "update statements set sent_at = created_at, delivery = 'print', total_cents = 1"
            )
    with pytest.raises(errors.CheckViolation), tenant_tx(app_pool, tid) as conn:
        conn.execute("update statements set sent_at = %s, delivery = 'email'", (clock.now(),))
    with tenant_tx(app_pool, tid) as conn:
        outbox = conn.execute("select id from outbox_emails limit 1").fetchone()
        assert outbox is not None
        conn.execute(
            "update statements set sent_at = %s, delivery = 'email', outbox_email_id = %s",
            (clock.now(), outbox[0]),
        )
    with pytest.raises(P0001, match="kept as sent"), tenant_tx(app_pool, tid) as conn:
        conn.execute("update statements set sent_at = %s", (clock.now() + timedelta(days=1),))
    with owner_conn.transaction(force_rollback=True):
        owner_conn.execute("select set_config('app.tenant_id', %s, true)", (str(tid),))
        with pytest.raises(P0001, match="kept as sent"), owner_conn.transaction():
            owner_conn.execute("update statements set total_cents = 1")
        with pytest.raises(P0001, match="kept as sent"), owner_conn.transaction():
            owner_conn.execute("delete from statements")


def test_a_bank_payment_method_cannot_claim_card_funding(
    app_pool: Pool, church: PopulatedChurch, clock: FakeClock
) -> None:
    tid = church.church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        pm = insert_payment_method(conn, tid, church.giver_id, clock, kind="bank")
    with pytest.raises(errors.CheckViolation), tenant_tx(app_pool, tid) as conn:
        conn.execute("update payment_methods set funding = 'debit' where id = %s", (pm,))


def test_a_refund_adjustment_must_be_negative(
    app_pool: Pool, church: PopulatedChurch, clock: FakeClock
) -> None:
    tid = church.church.tenant_id
    with pytest.raises(errors.CheckViolation), tenant_tx(app_pool, tid) as conn:
        conn.execute(
            "insert into adjustments (tenant_id, gift_id, kind, amount_cents, processor_ref,"
            " occurred_at, recorded_at, effective_date)"
            " values (%s, %s, 'refund', 100, 're_FAKE_positive', %s, %s, %s)",
            (tid, church.gift_id, clock.now(), clock.now(), clock.now().date()),
        )


def test_schedules_need_the_anchors_their_cadence_uses(
    app_pool: Pool, church: PopulatedChurch, clock: FakeClock
) -> None:
    tid = church.church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        schedule = insert_schedule(conn, tid, church.giver_id, church.fund_id, clock)
    with pytest.raises(errors.CheckViolation), tenant_tx(app_pool, tid) as conn:
        conn.execute("update schedules set cadence = 'weekly' where id = %s", (schedule,))
    with pytest.raises(errors.CheckViolation), tenant_tx(app_pool, tid) as conn:
        conn.execute(
            "update schedules set cadence = 'semimonthly', anchor_day_2 = 1 where id = %s",
            (schedule,),
        )


def test_the_owner_has_no_view_of_church_rows_without_a_church_set(
    test_db: TestDatabase, church: PopulatedChurch
) -> None:
    with psycopg.Connection.connect(test_db.owner_url) as conn:
        row = conn.execute("select count(*) from gifts").fetchone()
        assert row == (0,)
