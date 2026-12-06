# SPDX-License-Identifier: AGPL-3.0-or-later
"""The rules that keep gifts, attempts, events and schedules consistent, enforced by the
database (decisions D28 to D30; review findings B5, B6, B7, M2, M3, M13, L1, H3, L11)."""

from __future__ import annotations

from datetime import date, timedelta

import psycopg
import pytest
from psycopg import errors, sql

from giving.contracts.ledger import (
    ATTEMPT_TRANSITIONS,
    SCHEDULE_TRANSITIONS,
    AttemptStatus,
    ScheduleStatus,
)
from giving.core.clock import FakeClock
from giving.core.ids import GiftId, TenantId
from giving.db import tenant_tx
from giving.db.pool import Conn, Pool
from tests.conftest import TestDatabase
from tests.fixtures.factories import (
    START_DATE,
    PopulatedChurch,
    activate_schedule,
    fake_ref,
    insert_active_schedule,
    insert_attempt,
    insert_authorization,
    insert_event,
    insert_fund,
    insert_gift,
    insert_giver,
    insert_payment_method,
    insert_schedule,
    move_gift,
    populate_church,
)

P0001 = errors.RaiseException


@pytest.fixture
def church(app_pool: Pool, clock: FakeClock) -> PopulatedChurch:
    return populate_church(app_pool, clock)


def new_gift(pool: Pool, church: PopulatedChurch, clock: FakeClock, **kw: object) -> GiftId:
    with tenant_tx(pool, church.church.tenant_id) as conn:
        return insert_gift(
            conn,
            church.church.tenant_id,
            church.giver_id,
            church.fund_id,
            clock,
            **kw,  # type: ignore[arg-type]
        )


# --- B5: the recurring set-up order -----------------------------------------------------------


def test_a_recurring_gift_is_recorded_in_the_order_the_flow_happens(
    app_pool: Pool, church: PopulatedChurch, clock: FakeClock
) -> None:
    tid, giver, fund = church.church.tenant_id, church.giver_id, church.fund_id
    with tenant_tx(app_pool, tid) as conn:
        # Before the hosted page: the schedule, pending, and the first gift on its start date.
        schedule = insert_schedule(conn, tid, giver, fund, clock)
        insert_gift(conn, tid, giver, fund, clock, schedule_id=schedule, due_date=START_DATE)
    # The scheduler can never charge that date again.
    with (
        pytest.raises(errors.UniqueViolation, match="gifts_one_per_schedule_and_date"),
        tenant_tx(app_pool, tid) as conn,
    ):
        insert_gift(conn, tid, giver, fund, clock, schedule_id=schedule, due_date=START_DATE)
    # A schedule still being set up takes no other gift.
    with (
        pytest.raises(P0001, match="pending_setup schedule takes no gift"),
        tenant_tx(app_pool, tid) as conn,
    ):
        insert_gift(conn, tid, giver, fund, clock, schedule_id=schedule, due_date=date(2027, 2, 1))
    # On return: the method, then the authorization (method named once), then active.
    with tenant_tx(app_pool, tid) as conn:
        auth = insert_authorization(conn, tid, giver, None, clock, schedule_id=schedule)
        pm = insert_payment_method(conn, tid, giver, clock)
        conn.execute("update authorizations set payment_method_id = %s where id = %s", (pm, auth))
        activate_schedule(conn, schedule, pm, auth, next_due=date(2027, 2, 1))
        insert_gift(conn, tid, giver, fund, clock, schedule_id=schedule, due_date=date(2027, 2, 1))
    other_pm = None
    with tenant_tx(app_pool, tid) as conn:
        other_pm = insert_payment_method(conn, tid, giver, clock)
    with pytest.raises(P0001, match="append-only"), tenant_tx(app_pool, tid) as conn:
        conn.execute(
            "update authorizations set payment_method_id = %s where id = %s", (other_pm, auth)
        )


def test_a_schedule_cannot_be_active_without_its_method_and_authorization(
    app_pool: Pool, church: PopulatedChurch, clock: FakeClock
) -> None:
    tid = church.church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        schedule = insert_schedule(conn, tid, church.giver_id, church.fund_id, clock)
    with (
        pytest.raises(P0001, match="needs an active payment method"),
        tenant_tx(app_pool, tid) as conn,
    ):
        conn.execute("update schedules set status = 'active' where id = %s", (schedule,))
    with pytest.raises(P0001, match="starts as pending_setup"), tenant_tx(app_pool, tid) as conn:
        active = insert_active_schedule(conn, tid, church.giver_id, church.fund_id, clock)
        conn.execute(
            "insert into schedules (tenant_id, giver_id, fund_id, payment_method_id,"
            " authorization_id, amount_cents, cadence, anchor_day_1, start_date, status,"
            " created_at, updated_at) values (%s, %s, %s, %s, %s, 100, 'monthly', 1, %s,"
            " 'active', %s, %s)",
            (tid, church.giver_id, church.fund_id, active.pm_id, active.auth_id, START_DATE,
             clock.now(), clock.now()),
        )  # fmt: skip


@pytest.mark.parametrize(
    "spoil",
    [
        "update authorizations set revoked_at = accepted_at,"
        " revoked_reason_code = 'giver_stopped' where id = %(auth)s",
        "update payment_methods set status = 'blocked' where id = %(pm)s",
    ],
)
def test_a_schedule_is_active_only_with_a_live_authorization_and_method(
    app_pool: Pool, church: PopulatedChurch, clock: FakeClock, spoil: str
) -> None:
    tid = church.church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        active = insert_active_schedule(conn, tid, church.giver_id, church.fund_id, clock)
        conn.execute("update schedules set status = 'paused' where id = %s", (active.schedule_id,))
        conn.execute(spoil, {"auth": active.auth_id, "pm": active.pm_id})  # type: ignore[arg-type]
    with pytest.raises(P0001, match="unrevoked authorization"), tenant_tx(app_pool, tid) as conn:
        conn.execute("update schedules set status = 'active' where id = %s", (active.schedule_id,))


def test_another_schedules_authorization_cannot_be_borrowed(
    app_pool: Pool, church: PopulatedChurch, clock: FakeClock
) -> None:
    tid = church.church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        first = insert_active_schedule(conn, tid, church.giver_id, church.fund_id, clock)
        second = insert_schedule(conn, tid, church.giver_id, church.fund_id, clock)
    with pytest.raises(P0001, match="unrevoked authorization"), tenant_tx(app_pool, tid) as conn:
        activate_schedule(conn, second, first.pm_id, first.auth_id)


def test_cancelled_is_final_and_takes_no_gift(
    app_pool: Pool, church: PopulatedChurch, clock: FakeClock
) -> None:
    tid = church.church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        schedule = insert_schedule(conn, tid, church.giver_id, church.fund_id, clock)
        conn.execute(
            "update schedules set status = 'cancelled', cancelled_at = %s where id = %s",
            (clock.now(), schedule),
        )
    with (
        pytest.raises(P0001, match="cancelled schedule takes no gift"),
        tenant_tx(app_pool, tid) as conn,
    ):
        insert_gift(
            conn, tid, church.giver_id, church.fund_id, clock, schedule_id=schedule,
            due_date=START_DATE,
        )  # fmt: skip
    with pytest.raises(P0001, match="from cancelled to active"), tenant_tx(app_pool, tid) as conn:
        conn.execute(
            "update schedules set status = 'active', cancelled_at = null where id = %s",
            (schedule,),
        )


@pytest.mark.parametrize(
    ("function", "contract", "states"),
    [
        ("schedule_transition_allowed", SCHEDULE_TRANSITIONS, ScheduleStatus),
        ("attempt_transition_allowed", ATTEMPT_TRANSITIONS, AttemptStatus),
    ],
)
def test_the_database_status_machines_are_exactly_the_contract(
    owner_conn: Conn, function: str, contract: frozenset[tuple[str, str]], states: type
) -> None:
    allowed = set()
    for current in states:
        for new in states:
            row = owner_conn.execute(
                sql.SQL("select {}(%s, %s)").format(sql.Identifier(function)),
                (current.value, new.value),
            ).fetchone()
            assert row is not None
            if row[0]:
                allowed.add((current, new))
    assert allowed == set(contract)


# --- B6: attempts -------------------------------------------------------------------------


def test_a_gift_has_at_most_one_open_attempt(
    app_pool: Pool, church: PopulatedChurch, clock: FakeClock
) -> None:
    tid = church.church.tenant_id
    gift = new_gift(app_pool, church, clock)
    for open_status in ("started", "unknown", "processing"):
        with tenant_tx(app_pool, tid) as conn:
            attempt = insert_attempt(conn, tid, gift, clock)
            if open_status != "started":
                conn.execute(
                    "update gift_attempts set status = %s where id = %s", (open_status, attempt)
                )
        with (
            pytest.raises(errors.UniqueViolation, match="gift_attempts_one_open"),
            tenant_tx(app_pool, tid) as conn,
        ):
            insert_attempt(conn, tid, gift, clock)
        with tenant_tx(app_pool, tid) as conn:
            conn.execute(
                "update gift_attempts set status = 'failed', failure_code = 'generic_decline',"
                " finished_at = started_at where id = %s",
                (attempt,),
            )


def test_an_attempt_asks_for_exactly_the_gifts_total(
    app_pool: Pool, church: PopulatedChurch, clock: FakeClock
) -> None:
    tid = church.church.tenant_id
    gift = new_gift(app_pool, church, clock)
    with pytest.raises(P0001, match="exactly the gift's total"), tenant_tx(app_pool, tid) as conn:
        conn.execute(
            "insert into gift_attempts (tenant_id, gift_id, attempt_no, kind,"
            " provider_account_id, amount_cents, idempotency_key, started_at)"
            " select tenant_id, id, 1, 'saved_charge', provider_account_id, total_cents + 1,"
            " 'gift-' || id || '-attempt-1', %s from gifts where id = %s",
            (clock.now(), gift),
        )
    with tenant_tx(app_pool, tid) as conn:
        attempt = insert_attempt(conn, tid, gift, clock)
    with pytest.raises(P0001, match="never changes"), tenant_tx(app_pool, tid) as conn:
        conn.execute("update gift_attempts set amount_cents = 1 where id = %s", (attempt,))


def test_attempt_numbers_run_in_order_and_final_gifts_take_none(
    app_pool: Pool, church: PopulatedChurch, clock: FakeClock
) -> None:
    tid = church.church.tenant_id
    gift = new_gift(app_pool, church, clock)
    with pytest.raises(P0001, match="must be 1"), tenant_tx(app_pool, tid) as conn:
        conn.execute(
            "insert into gift_attempts (tenant_id, gift_id, attempt_no, kind,"
            " provider_account_id, amount_cents, idempotency_key, started_at)"
            " select tenant_id, id, 2, 'saved_charge', provider_account_id, total_cents,"
            " 'gift-' || id || '-attempt-2', %s from gifts where id = %s",
            (clock.now(), gift),
        )
    with (
        pytest.raises(P0001, match="succeeded gift takes no new attempt"),
        tenant_tx(app_pool, tid) as conn,
    ):
        insert_attempt(conn, tid, church.gift_id, clock)


def test_a_finished_attempt_never_changes(
    app_pool: Pool, church: PopulatedChurch, clock: FakeClock
) -> None:
    tid = church.church.tenant_id
    with pytest.raises(P0001, match="from succeeded to not_sent"), tenant_tx(app_pool, tid) as c:
        c.execute(
            "update gift_attempts set status = 'not_sent' where gift_id = %s",
            (church.gift_id,),
        )
    with (
        pytest.raises(P0001, match="finished attempt never changes"),
        tenant_tx(app_pool, tid) as conn,
    ):
        conn.execute(
            "update gift_attempts set check_count = 5 where gift_id = %s", (church.gift_id,)
        )


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("amount_cents", sql.SQL("amount_cents + 1")),
        ("fee_cover_cents", sql.SQL("1")),
        ("fund_id", sql.Placeholder("other_fund")),
        ("giver_id", sql.Placeholder("other_giver")),
    ],
)
@pytest.mark.parametrize("status", ["pending", "unknown", "failed", "processing"])
def test_a_gifts_money_fund_and_giver_are_frozen_once_it_leaves_created(
    app_pool: Pool,
    church: PopulatedChurch,
    clock: FakeClock,
    column: str,
    value: sql.Composable,
    status: str,
) -> None:
    tid = church.church.tenant_id
    gift = new_gift(app_pool, church, clock)
    with tenant_tx(app_pool, tid) as conn:
        other_fund = insert_fund(conn, tid, clock)
        other_giver = insert_giver(conn, tid, clock)
        move_gift(conn, gift, status, clock, reason="checkout_opened")
    statement = sql.SQL("update gifts set {} = {} where id = %(gift)s").format(
        sql.Identifier(column), value
    )
    params = {"gift": gift, "other_fund": other_fund, "other_giver": other_giver}
    with pytest.raises(P0001, match="has left created"), tenant_tx(app_pool, tid) as conn:
        conn.execute(statement, params)


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("method_kind", sql.Literal("bank")),
        ("payment_method_id", sql.Placeholder("pm")),
        ("checkout_ref", sql.Literal("cs_FAKE_changed")),
        ("funding", sql.Literal("credit")),
        ("card_brand", sql.Literal("amex")),
    ],
)
def test_how_a_succeeded_gift_was_paid_never_changes(
    app_pool: Pool, church: PopulatedChurch, clock: FakeClock, column: str, value: sql.Composable
) -> None:
    tid = church.church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        pm = insert_payment_method(conn, tid, church.giver_id, clock)
    statement = sql.SQL("update gifts set {} = {} where id = %(gift)s").format(
        sql.Identifier(column), value
    )
    with pytest.raises(P0001, match="how it was paid"), tenant_tx(app_pool, tid) as conn:
        conn.execute(statement, {"gift": church.gift_id, "pm": pm})


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("tenant_id", sql.SQL("tenant_id")),
        ("schedule_id", sql.NULL),
        ("due_date", sql.SQL("due_date + 1")),
        ("provider_account_id", sql.Placeholder("account")),
        ("created_at", sql.SQL("created_at + interval '1 day'")),
    ],
)
def test_a_gifts_church_schedule_date_and_account_never_change_even_for_the_owner(
    app_pool: Pool,
    owner_conn: Conn,
    church: PopulatedChurch,
    clock: FakeClock,
    column: str,
    value: sql.Composable,
) -> None:
    tid = church.church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        active = insert_active_schedule(conn, tid, church.giver_id, church.fund_id, clock)
        gift = insert_gift(
            conn, tid, church.giver_id, church.fund_id, clock, schedule_id=active.schedule_id,
            due_date=START_DATE,
        )  # fmt: skip
        account = conn.execute(
            "insert into provider_accounts (tenant_id, processor, mode, key_sealed,"
            " created_at, updated_at) select tenant_id, 'fake', 'test', key_sealed, created_at,"
            " updated_at from provider_accounts limit 1 returning id"
        ).fetchone()
    assert account is not None
    if column == "tenant_id":
        other = populate_church(app_pool, clock).church.tenant_id
        value = sql.Literal(str(other))
    statement = sql.SQL("update gifts set {} = {} where id = %(gift)s").format(
        sql.Identifier(column), value
    )
    with owner_conn.transaction(force_rollback=True):
        owner_conn.execute("select set_config('app.tenant_id', %s, true)", (str(tid),))
        with pytest.raises(P0001, match="never change"), owner_conn.transaction():
            owner_conn.execute(statement, {"gift": gift, "account": account[0]})


# --- M2, M3: events --------------------------------------------------------------------------


def test_a_gift_without_its_creation_event_is_refused_at_commit(
    app_pool: Pool, church: PopulatedChurch, clock: FakeClock
) -> None:
    tid = church.church.tenant_id
    with pytest.raises(P0001, match="its last event says nothing"), tenant_tx(app_pool, tid) as c:
        c.execute(
            "insert into gifts (tenant_id, giver_id, fund_id, provider_account_id, amount_cents,"
            " created_at, updated_at) select tenant_id, giver_id, fund_id, provider_account_id,"
            " 100, created_at, updated_at from gifts limit 1"
        )


def test_a_status_change_without_its_event_is_refused_at_commit(
    app_pool: Pool, church: PopulatedChurch, clock: FakeClock
) -> None:
    gift = new_gift(app_pool, church, clock)
    with (
        pytest.raises(P0001, match="is cancelled but its last event says created"),
        tenant_tx(app_pool, church.church.tenant_id) as conn,
    ):
        conn.execute("update gifts set status = 'cancelled' where id = %s", (gift,))


def test_events_follow_one_another(
    app_pool: Pool, church: PopulatedChurch, clock: FakeClock
) -> None:
    tid = church.church.tenant_id
    gift = new_gift(app_pool, church, clock)
    with pytest.raises(P0001, match="does not follow"), tenant_tx(app_pool, tid) as conn:
        insert_event(conn, tid, gift, "cancelled", "failed", clock, reason="payment_failed")
    with pytest.raises(P0001, match="first event"), tenant_tx(app_pool, tid) as conn:
        raw = conn.execute(
            "insert into gifts (tenant_id, giver_id, fund_id, provider_account_id, amount_cents,"
            " created_at, updated_at) select tenant_id, giver_id, fund_id, provider_account_id,"
            " 100, created_at, updated_at from gifts limit 1 returning id"
        ).fetchone()
        assert raw is not None
        insert_event(conn, tid, raw[0], None, "pending", clock, reason="checkout_opened")
    with tenant_tx(app_pool, tid) as conn:
        move_gift(conn, gift, "pending", clock, reason="checkout_opened")
        move_gift(conn, gift, "cancelled", clock, reason="checkout_expired")
        seqs = [r[0] for r in conn.execute(
            "select seq from gift_events where gift_id = %s order by seq", (gift,)
        )]  # fmt: skip
    assert seqs == [1, 2, 3]


def test_an_event_names_only_an_attempt_of_its_own_gift(
    app_pool: Pool, church: PopulatedChurch, clock: FakeClock
) -> None:
    tid = church.church.tenant_id
    gift = new_gift(app_pool, church, clock)
    with tenant_tx(app_pool, tid) as conn:
        other_attempt = conn.execute(
            "select id from gift_attempts where gift_id = %s", (church.gift_id,)
        ).fetchone()
    assert other_attempt is not None
    with pytest.raises(errors.ForeignKeyViolation), tenant_tx(app_pool, tid) as conn:
        move_gift(conn, gift, "failed", clock, reason="payment_failed", attempt_id=other_attempt[0])


# --- B7: giver-scoped references ---------------------------------------------------------------


@pytest.fixture
def two_givers(app_pool: Pool, church: PopulatedChurch, clock: FakeClock) -> dict[str, object]:
    tid = church.church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        x = insert_giver(conn, tid, clock)
        x_schedule = insert_active_schedule(conn, tid, x, church.fund_id, clock)
        a_pm = insert_payment_method(conn, tid, church.giver_id, clock)
    return {"x": x, "x_schedule": x_schedule, "a_pm": a_pm}


def test_a_schedule_cannot_use_another_givers_card(
    app_pool: Pool, church: PopulatedChurch, clock: FakeClock, two_givers: dict[str, object]
) -> None:
    tid = church.church.tenant_id
    with pytest.raises(errors.ForeignKeyViolation), tenant_tx(app_pool, tid) as conn:
        schedule = insert_schedule(conn, tid, two_givers["x"], church.fund_id, clock)  # type: ignore[arg-type]
        conn.execute(
            "update schedules set payment_method_id = %s where id = %s",
            (two_givers["a_pm"], schedule),
        )


def test_a_gift_cannot_sit_on_another_givers_schedule(
    app_pool: Pool, church: PopulatedChurch, clock: FakeClock, two_givers: dict[str, object]
) -> None:
    tid = church.church.tenant_id
    schedule = two_givers["x_schedule"].schedule_id  # type: ignore[attr-defined]
    with pytest.raises(errors.ForeignKeyViolation), tenant_tx(app_pool, tid) as conn:
        insert_gift(
            conn, tid, church.giver_id, church.fund_id, clock, schedule_id=schedule,
            due_date=START_DATE,
        )  # fmt: skip


def test_an_authorization_cannot_name_another_givers_card(
    app_pool: Pool, church: PopulatedChurch, clock: FakeClock, two_givers: dict[str, object]
) -> None:
    tid = church.church.tenant_id
    with pytest.raises(errors.ForeignKeyViolation), tenant_tx(app_pool, tid) as conn:
        insert_authorization(
            conn, tid, two_givers["x"], two_givers["a_pm"], clock,  # type: ignore[arg-type]
            schedule_id=two_givers["x_schedule"].schedule_id,  # type: ignore[attr-defined]
        )  # fmt: skip


def test_a_gift_cannot_use_another_givers_card_or_contradict_its_kind(
    app_pool: Pool, church: PopulatedChurch, clock: FakeClock, two_givers: dict[str, object]
) -> None:
    tid = church.church.tenant_id
    gift = new_gift(app_pool, church, clock)
    x_pm = two_givers["x_schedule"].pm_id  # type: ignore[attr-defined]
    with pytest.raises(errors.ForeignKeyViolation), tenant_tx(app_pool, tid) as conn:
        conn.execute("update gifts set payment_method_id = %s where id = %s", (x_pm, gift))
    with (
        pytest.raises(P0001, match="paid by bank cannot use a card"),
        tenant_tx(app_pool, tid) as conn,
    ):
        conn.execute(
            "update gifts set payment_method_id = %s, method_kind = 'bank' where id = %s",
            (two_givers["a_pm"], gift),
        )


def test_a_scheduled_gift_goes_to_its_schedules_fund(
    app_pool: Pool, church: PopulatedChurch, clock: FakeClock
) -> None:
    tid = church.church.tenant_id
    with pytest.raises(P0001, match="schedule's fund"), tenant_tx(app_pool, tid) as conn:
        active = insert_active_schedule(conn, tid, church.giver_id, church.fund_id, clock)
        other_fund = insert_fund(conn, tid, clock)
        insert_gift(
            conn, tid, church.giver_id, other_fund, clock, schedule_id=active.schedule_id,
            due_date=START_DATE,
        )  # fmt: skip


CHURCH_TABLES_WITH_GIVER_KEYS = {
    ("authorizations", "payment_methods"),
    ("authorizations", "schedules"),
    ("schedules", "payment_methods"),
    ("schedules", "authorizations"),
    ("gifts", "schedules"),
    ("gifts", "payment_methods"),
    ("gift_claims", "schedules"),  # migration 0011 (R3 F6)
}


def test_every_reference_between_church_tables_carries_the_church(
    test_db: TestDatabase,
) -> None:
    """Review H9 (M3b): a non-composite foreign key was not caught. Every foreign key from a
    church table to a church table starts with tenant_id on both sides; references between
    giver-owned rows also carry giver_id."""
    with psycopg.Connection.connect(test_db.owner_url) as conn:
        keys = conn.execute(
            "select c.conrelid::regclass::text, c.confrelid::regclass::text,"
            " array(select a.attname from unnest(c.conkey) with ordinality k(n, i)"
            "       join pg_attribute a on a.attrelid = c.conrelid and a.attnum = k.n order by i),"
            " array(select a.attname from unnest(c.confkey) with ordinality k(n, i)"
            "       join pg_attribute a on a.attrelid = c.confrelid and a.attnum = k.n order by i)"
            " from pg_constraint c where c.contype = 'f'"
            " and c.connamespace = 'public'::regnamespace"
        ).fetchall()
    giver_keyed: set[tuple[str, str]] = set()
    for table, target, columns, target_columns in keys:
        if target == "tenants":
            assert columns == ["tenant_id"], (table, columns)
            continue
        assert columns[0] == "tenant_id", (table, target)
        assert target_columns[0] == "tenant_id", (table, target)
        if target_columns[:2] == ["tenant_id", "giver_id"] and target != "givers":
            assert columns[1] == "giver_id", (table, target)
            giver_keyed.add((table, target))
    assert giver_keyed == CHURCH_TABLES_WITH_GIVER_KEYS


def test_another_churchs_ids_are_not_revealed_by_a_uniqueness_error(
    app_pool: Pool, clock: FakeClock
) -> None:
    """Review L1: the schedule-and-date rule is per church, so B's schedule id and date give
    A a foreign key error, not a 'duplicate' that proves B's gift exists."""
    a, b = populate_church(app_pool, clock), populate_church(app_pool, clock)
    tid = a.church.tenant_id
    with tenant_tx(app_pool, b.church.tenant_id) as conn:
        row = conn.execute("select schedule_id, due_date from gifts limit 1").fetchone()
    assert row is not None
    with pytest.raises(errors.ForeignKeyViolation), tenant_tx(app_pool, tid) as conn:
        insert_gift(conn, tid, a.giver_id, a.fund_id, clock, schedule_id=row[0], due_date=row[1])


# --- Adjustments ------------------------------------------------------------------------------


def adjust(
    conn: Conn, tid: TenantId, gift: object, kind: str, amount: int, ref: str, clock: FakeClock
) -> None:
    conn.execute(
        "insert into adjustments (tenant_id, gift_id, kind, amount_cents, processor_ref,"
        " occurred_at, recorded_at, effective_date) values (%s, %s, %s, %s, %s, %s, %s, %s)",
        (tid, gift, kind, amount, ref, clock.now(), clock.now(), clock.now().date()),
    )


def test_a_dispute_and_its_reversal_share_the_dispute_id_and_each_is_recorded_once(
    app_pool: Pool, church: PopulatedChurch, clock: FakeClock
) -> None:
    tid = church.church.tenant_id
    dispute, refund = fake_ref("du"), fake_ref("re")
    with tenant_tx(app_pool, tid) as conn:
        adjust(conn, tid, church.gift_id, "dispute", -5000, dispute, clock)
        adjust(conn, tid, church.gift_id, "dispute_reversal", 5000, dispute, clock)
        adjust(conn, tid, church.gift_id, "refund", -100, refund, clock)
        adjust(conn, tid, church.gift_id, "refund_reversal", 100, refund, clock)
    with pytest.raises(errors.UniqueViolation), tenant_tx(app_pool, tid) as conn:
        adjust(conn, tid, church.gift_id, "dispute", -5000, dispute, clock)
    with pytest.raises(errors.CheckViolation), tenant_tx(app_pool, tid) as conn:
        adjust(conn, tid, church.gift_id, "refund_reversal", -1, fake_ref("re"), clock)


def test_only_a_succeeded_gift_is_adjusted_and_never_by_more_than_its_total(
    app_pool: Pool, church: PopulatedChurch, clock: FakeClock
) -> None:
    tid = church.church.tenant_id
    gift = new_gift(app_pool, church, clock)
    with pytest.raises(P0001, match="only a succeeded gift"), tenant_tx(app_pool, tid) as conn:
        adjust(conn, tid, gift, "dispute", -100, fake_ref("du"), clock)
    with pytest.raises(P0001, match="larger than the gift"), tenant_tx(app_pool, tid) as conn:
        adjust(conn, tid, church.gift_id, "refund", -5001, fake_ref("re"), clock)


# --- Columns that only make sense together ------------------------------------------------------


@pytest.mark.parametrize(
    "update",
    [
        "fee_cover_cents = 100",  # a covered fee without the rate and method it used
        "fee_cover_cents = 100, fee_rate_pct_bp = 80, fee_rate_fixed_cents = 0",
        "method_kind = 'bank', funding = 'debit'",
        "next_attempt_on = '2027-01-02'",  # only a failed gift waits for a retry
        "fee_cover_cents = 6000, fee_rate_pct_bp = 80, fee_rate_fixed_cents = 0,"
        " method_kind = 'bank'",
    ],
)
def test_gift_columns_that_go_together(
    app_pool: Pool, church: PopulatedChurch, clock: FakeClock, update: str
) -> None:
    gift = new_gift(app_pool, church, clock)
    statement = sql.SQL("update gifts set " + update + " where id = %s")  # type: ignore[arg-type]  # noqa: S608
    with pytest.raises(errors.CheckViolation), tenant_tx(app_pool, church.church.tenant_id) as c:
        c.execute(statement, (gift,))


@pytest.mark.parametrize(
    "update",
    [
        "cover_fee = true, fee_cover_cents = 6000, fee_rate_pct_bp = 80,"
        " fee_rate_fixed_cents = 0, method_kind = 'bank'",  # more than the gift
        "cover_fee = true, fee_cover_cents = 10",  # no rate or method
        "cadence = 'weekly', anchor_day_1 = null, anchor_weekday = 1",  # 2027-01-01 is a Friday
    ],
)
def test_schedule_columns_that_go_together(
    app_pool: Pool, church: PopulatedChurch, clock: FakeClock, update: str
) -> None:
    tid = church.church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        schedule = insert_schedule(conn, tid, church.giver_id, church.fund_id, clock)
    statement = sql.SQL("update schedules set " + update + " where id = %s")  # type: ignore[arg-type]  # noqa: S608
    with pytest.raises(errors.CheckViolation), tenant_tx(app_pool, tid) as conn:
        conn.execute(statement, (schedule,))
    with tenant_tx(app_pool, tid) as conn:
        conn.execute(
            "update schedules set cadence = 'weekly', anchor_day_1 = null, anchor_weekday = 5"
            " where id = %s",
            (schedule,),
        )


def test_a_bank_account_awaiting_verification_needs_no_mandate_yet(
    app_pool: Pool, church: PopulatedChurch, clock: FakeClock
) -> None:
    tid = church.church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        pm = insert_payment_method(conn, tid, church.giver_id, clock, kind="bank")
        conn.execute(
            "update payment_methods set status = 'pending_verification', mandate_ref = null"
            " where id = %s",
            (pm,),
        )
    with pytest.raises(errors.CheckViolation), tenant_tx(app_pool, tid) as conn:
        conn.execute("update payment_methods set status = 'active' where id = %s", (pm,))
    with pytest.raises(P0001, match="removed is final"), tenant_tx(app_pool, tid) as conn:
        conn.execute("update payment_methods set status = 'removed' where id = %s", (pm,))
        conn.execute("update payment_methods set status = 'blocked' where id = %s", (pm,))


def test_an_unmatched_payment_is_resolved_completely(
    app_pool: Pool, church: PopulatedChurch, clock: FakeClock
) -> None:
    tid = church.church.tenant_id
    with pytest.raises(errors.CheckViolation), tenant_tx(app_pool, tid) as conn:
        conn.execute("update unmatched_payments set status = 'resolved', resolved_at = seen_at")
    with tenant_tx(app_pool, tid) as conn:
        conn.execute(
            "update unmatched_payments set status = 'resolved', resolved_at = %s,"
            " resolution_code = 'refunded_by_church', resolved_by = %s",
            (clock.now() + timedelta(days=1), church.user_id),
        )


@pytest.mark.parametrize("status", ["processing", "unknown"])
def test_the_method_of_a_charge_in_flight_never_changes(
    app_pool: Pool, church: PopulatedChurch, clock: FakeClock, status: str
) -> None:
    """Decision D32: the resolver rebuilds the identical request from the gift row."""
    tid = church.church.tenant_id
    gift = new_gift(app_pool, church, clock)
    with tenant_tx(app_pool, tid) as conn:
        first = insert_payment_method(conn, tid, church.giver_id, clock)
        second = insert_payment_method(conn, tid, church.giver_id, clock)
        conn.execute("update gifts set payment_method_id = %s where id = %s", (first, gift))
        move_gift(conn, gift, status, clock, reason="outcome_unknown")
    with pytest.raises(P0001, match="charge in flight"), tenant_tx(app_pool, tid) as conn:
        conn.execute("update gifts set payment_method_id = %s where id = %s", (second, gift))
