# SPDX-License-Identifier: AGPL-3.0-or-later
"""Churches are kept apart by the database itself (D9; ENGINEERING-STANDARDS S1, S2;
BUILD.md Phase 0 "Schema tests")."""

from __future__ import annotations

import uuid

import psycopg
import pytest
from psycopg import errors, sql

from giving.core.clock import FakeClock
from giving.core.errors import UnsafeDatabaseRole
from giving.core.ids import TenantId
from giving.db import make_pool, service_tx, tenant_tx
from giving.db.pool import Pool
from tests.conftest import TestDatabase, admin_connect
from tests.fixtures.factories import insert_fund, make_church, populate_church

GLOBAL_TABLES = {
    "tenants", "service_switches", "schema_migrations", "rate_buckets_global",
    "job_state",  # migration 0004
    "master_key_checks", "installation",  # migration 0010 (fix B)
}  # fmt: skip

CHURCH_TABLES = {
    "tenant_settings", "tenant_keys", "provider_accounts", "funds", "givers",
    "payment_methods", "authorizations", "schedules", "gifts", "gift_attempts", "gift_events",
    "adjustments", "provider_events", "payouts", "payout_lines", "month_signoffs", "users",
    "user_roles", "login_tokens", "sessions", "audit_log", "outbox_emails", "statements",
    "rate_check", "rate_buckets", "scheduler_runs", "unmatched_payments",
    # migration 0002
    "sign_in_requests", "payout_status_changes", "rate_check_payments", "stuck_items",
    "totals_snapshots", "totals_snapshot_cells",
    # migration 0003
    "payout_pulls",
    # migration 0006
    "deposit_splits",
    # migration 0007
    "totals_payouts", "policy_proposals",
    # migration 0009 (hardening fix A)
    "audit_macs", "church_changes",
    # migration 0011 (join of fixes A and B)
    "gift_claims",
    # migration 0012 (the confirming review's fixes)
    "outbox_deliveries", "stop_tokens", "account_activations", "accounts_before_0012",
    "audit_anchors", "audit_rules_from",
    # migration 0013 (the integrity round)
    "integrity_events", "sealed_before_0013", "audit_all_macs_from",
    # migration 0016 (fix-integrity-2)
    "church_manifests", "integrity_recoveries",
}  # fmt: skip


def all_tables(conn: psycopg.Connection[tuple[str]]) -> set[str]:
    rows = conn.execute(
        "select c.relname from pg_class c join pg_namespace n on n.oid = c.relnamespace"
        " where n.nspname = 'public' and c.relkind in ('r', 'p')"
    ).fetchall()
    return {r[0] for r in rows}


def count(conn: psycopg.Connection[tuple[int]], table: str) -> int:
    row = conn.execute(sql.SQL("select count(*) from {}").format(sql.Identifier(table))).fetchone()
    assert row is not None
    return row[0]


def test_the_schema_has_exactly_the_tables_of_build_md_section_5(test_db: TestDatabase) -> None:
    with psycopg.Connection.connect(test_db.owner_url) as conn:
        assert all_tables(conn) == GLOBAL_TABLES | CHURCH_TABLES  # type: ignore[arg-type]


def test_every_table_with_tenant_id_has_rls_enabled_forced_and_one_policy(
    test_db: TestDatabase,
) -> None:
    with psycopg.Connection.connect(test_db.owner_url) as conn:
        with_tenant = {
            r[0]
            for r in conn.execute(
                "select table_name from information_schema.columns"
                " where table_schema = 'public' and column_name = 'tenant_id'"
            )
        }
        assert with_tenant == CHURCH_TABLES
        for table in CHURCH_TABLES:
            enabled, forced = conn.execute(
                "select relrowsecurity, relforcerowsecurity from pg_class where oid = %s::regclass",
                (f"public.{table}",),
            ).fetchone() or (False, False)
            assert enabled, table
            assert forced, table
            policies = conn.execute(
                "select policyname, cmd, permissive, qual, with_check from pg_policies"
                " where schemaname = 'public' and tablename = %s",
                (table,),
            ).fetchall()
            assert policies == [
                (
                    "tenant_isolation",
                    "ALL",
                    "PERMISSIVE",
                    "(tenant_id = app_tenant_id())",
                    "(tenant_id = app_tenant_id())",
                )
            ], table


def test_the_tenant_setting_function_fails_closed(owner_conn: psycopg.Connection[tuple]) -> None:
    source = owner_conn.execute("select prosrc from pg_proc where proname = 'app_tenant_id'")
    row = source.fetchone()
    assert row is not None
    assert "nullif(current_setting('app.tenant_id', true), '')::uuid" in row[0]


def test_global_tables_are_visible_only_to_service_tx(test_db: TestDatabase) -> None:
    with psycopg.Connection.connect(test_db.owner_url) as conn:
        for table in (
            "tenants",
            "service_switches",
            "job_state",
            "master_key_checks",
            "installation",
        ):
            row = conn.execute(
                "select relrowsecurity, relforcerowsecurity from pg_class where oid = %s::regclass",
                (f"public.{table}",),
            ).fetchone()
            assert row == (True, True), table


def test_giving_app_owns_nothing_and_cannot_bypass_row_security(test_db: TestDatabase) -> None:
    with admin_connect(test_db.admin_url) as conn:
        role = conn.execute(
            "select rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, rolinherit"
            " from pg_roles where rolname = 'giving_app'"
        ).fetchone()
        assert role == (False, False, False, False, False)
        owned = conn.execute(
            "select count(*) from pg_class c join pg_roles r on r.oid = c.relowner"
            " where r.rolname = 'giving_app'"
        ).fetchone()
        assert owned == (0,)
        owned_functions = conn.execute(
            "select count(*) from pg_proc p join pg_roles r on r.oid = p.proowner"
            " where r.rolname = 'giving_app'"
        ).fetchone()
        assert owned_functions == (0,)
        not_owner = conn.execute(
            "select c.relname from pg_class c join pg_namespace n on n.oid = c.relnamespace"
            " join pg_roles r on r.oid = c.relowner"
            " where n.nspname = 'public' and r.rolname <> 'giving_owner'"
        ).fetchall()
        assert not_owner == []
        member_of = conn.execute(
            "select count(*) from pg_auth_members m join pg_roles r on r.oid = m.member"
            " where r.rolname = 'giving_app'"
        ).fetchone()
        assert member_of == (0,)


def test_with_no_church_set_every_church_table_returns_nothing(
    test_db: TestDatabase, app_pool: Pool, clock: FakeClock
) -> None:
    populated = [populate_church(app_pool, clock), populate_church(app_pool, clock)]
    with tenant_tx(app_pool, populated[0].church.tenant_id) as conn:
        for table in CHURCH_TABLES:
            assert count(conn, table) > 0, f"{table} has no rows for the church"
    with psycopg.Connection.connect(test_db.app_url, autocommit=True) as conn:
        for table in CHURCH_TABLES:
            assert count(conn, table) == 0, table
        with conn.transaction():
            conn.execute("select set_config('app.tenant_id', '', true)")
            for table in CHURCH_TABLES:
                assert count(conn, table) == 0, table
    with service_tx(app_pool) as conn:
        for table in CHURCH_TABLES:
            assert count(conn, table) == 0, table


def test_with_no_church_set_writes_are_refused(test_db: TestDatabase, clock: FakeClock) -> None:
    with (
        psycopg.Connection.connect(test_db.app_url, autocommit=True) as conn,
        pytest.raises(errors.InsufficientPrivilege),
    ):
        conn.execute(
            "insert into funds (tenant_id, name, created_at, updated_at)"
            " values (gen_random_uuid(), 'Test Fund', now(), now())"
        )


def test_a_church_transaction_sees_only_its_own_church_row_and_the_switches(
    app_pool: Pool, clock: FakeClock
) -> None:
    church, other = make_church(app_pool, clock), make_church(app_pool, clock)
    with tenant_tx(app_pool, church.tenant_id) as conn:
        assert [r[0] for r in conn.execute("select id from tenants")] == [church.tenant_id]
        assert count(conn, "service_switches") == 3  # 0004 adds outgoing_mail
        assert count(conn, "schema_migrations") == 0
        assert count(conn, "job_state") == 0  # service scope only (migration 0004)
        renamed = conn.execute(
            "update tenants set display_name = 'Test Renamed', updated_at = updated_at"
        ).rowcount
        assert renamed == 0
        assert conn.execute("update service_switches set is_off = true").rowcount == 0
        with pytest.raises(errors.InsufficientPrivilege):
            conn.execute("update tenants set status = 'active'")
    with pytest.raises(errors.InsufficientPrivilege), tenant_tx(app_pool, other.tenant_id) as conn:
        conn.execute(
            "insert into tenants (slug, display_name, created_at, updated_at)"
            " values ('test-sneaky', 'Test Sneaky', now(), now())"
        )
    with service_tx(app_pool) as conn:
        assert count(conn, "tenants") >= 2
        assert count(conn, "service_switches") == 3  # 0004 adds outgoing_mail
        assert count(conn, "schema_migrations") >= 1


def test_service_tx_cannot_write_church_tables(app_pool: Pool, clock: FakeClock) -> None:
    church = make_church(app_pool, clock)
    with pytest.raises(errors.InsufficientPrivilege), service_tx(app_pool) as conn:
        insert_fund(conn, church.tenant_id, clock)


def test_a_church_cannot_write_or_change_another_churchs_rows(
    app_pool: Pool, clock: FakeClock
) -> None:
    a, b = make_church(app_pool, clock), make_church(app_pool, clock)
    with tenant_tx(app_pool, b.tenant_id) as conn:
        b_fund = insert_fund(conn, b.tenant_id, clock)
    with pytest.raises(errors.InsufficientPrivilege), tenant_tx(app_pool, a.tenant_id) as conn:
        insert_fund(conn, b.tenant_id, clock)
    with tenant_tx(app_pool, a.tenant_id) as conn:
        changed = conn.execute(
            "update funds set name = 'Test Taken' where id = %s", (b_fund,)
        ).rowcount
        assert changed == 0
    with tenant_tx(app_pool, b.tenant_id) as conn:
        a_fund = insert_fund(conn, b.tenant_id, clock)
        with pytest.raises(errors.InsufficientPrivilege):
            conn.execute("update funds set tenant_id = %s where id = %s", (a.tenant_id, a_fund))


def test_two_churches_on_one_pooled_connection_never_see_each_other(
    test_db: TestDatabase, clock: FakeClock
) -> None:
    pool = make_pool(test_db.app_url, min_size=1, max_size=1)
    try:
        a, b = make_church(pool, clock), make_church(pool, clock)
        backends: set[int] = set()
        funds: dict[TenantId, set[uuid.UUID]] = {a.tenant_id: set(), b.tenant_id: set()}
        for _round in range(3):
            for church in (a, b):
                with tenant_tx(pool, church.tenant_id) as conn:
                    pid = conn.execute("select pg_backend_pid()").fetchone()
                    assert pid is not None
                    backends.add(pid[0])
                    funds[church.tenant_id].add(insert_fund(conn, church.tenant_id, clock))
                    seen = {r[0] for r in conn.execute("select id from funds")}
                    assert seen == funds[church.tenant_id]
                    tenants_seen = {r[0] for r in conn.execute("select tenant_id from funds")}
                    assert tenants_seen == {church.tenant_id}
        assert len(backends) == 1, "the test must reuse one connection"
        with pool.connection() as conn:
            row = conn.execute(
                "select current_setting('app.tenant_id', true), current_setting('app.scope', true)"
            ).fetchone()
            assert row is not None
            assert {row[0] or "", row[1] or ""} == {""}
    finally:
        pool.close()


def test_the_church_setting_does_not_survive_a_failed_transaction(
    test_db: TestDatabase, clock: FakeClock
) -> None:
    pool = make_pool(test_db.app_url, min_size=1, max_size=1)
    try:
        church = make_church(pool, clock)
        with pytest.raises(RuntimeError), tenant_tx(pool, church.tenant_id) as conn:
            insert_fund(conn, church.tenant_id, clock)
            raise RuntimeError("boom")
        with tenant_tx(pool, church.tenant_id) as conn:
            assert count(conn, "funds") == 0  # the insert was rolled back
        with pool.connection() as conn:
            for table in ("funds", "tenant_settings"):
                assert count(conn, table) == 0
    finally:
        pool.close()


def test_giving_app_cannot_create_temporary_tables(test_db: TestDatabase) -> None:
    with psycopg.Connection.connect(test_db.app_url, autocommit=True) as conn:
        with pytest.raises(errors.InsufficientPrivilege):
            conn.execute("create temporary table payouts (x int)")
        with pytest.raises(errors.InsufficientPrivilege):
            conn.execute("create table sneaky (x int)")


def test_the_pool_refuses_a_superuser(test_db: TestDatabase) -> None:
    with pytest.raises(UnsafeDatabaseRole, match="superuser"):
        make_pool(test_db.admin_url)


def test_the_pool_refuses_the_owner(test_db: TestDatabase) -> None:
    with pytest.raises(UnsafeDatabaseRole, match="owns tables"):
        make_pool(test_db.owner_url)


def test_the_pool_refuses_a_role_that_bypasses_row_security(test_db: TestDatabase) -> None:
    password = uuid.uuid4().hex
    with admin_connect(test_db.admin_url) as admin:
        admin.execute(
            sql.SQL("create role giving_test_bypass login bypassrls password {}").format(
                sql.Literal(password)
            )
        )
    try:
        url = psycopg.conninfo.make_conninfo(
            test_db.app_url, user="giving_test_bypass", password=password
        )
        with pytest.raises(UnsafeDatabaseRole, match="BYPASSRLS"):
            make_pool(url)
    finally:
        with admin_connect(test_db.admin_url) as admin:
            admin.execute("drop role giving_test_bypass")


@pytest.mark.parametrize(
    ("setup", "message"),
    [
        ("grant giving_owner to giving_test_unsafe", "member of another role"),
        ("alter role giving_test_unsafe createrole", "new roles or databases"),
        ("alter role giving_test_unsafe createdb", "new roles or databases"),
        ("alter role giving_test_unsafe set row_security = off", "stored per-role settings"),
    ],
)
def test_the_pool_refuses_a_login_that_could_change_its_own_powers(
    test_db: TestDatabase, setup: str, message: str
) -> None:
    password = uuid.uuid4().hex
    with admin_connect(test_db.admin_url) as admin:
        admin.execute(
            sql.SQL("create role giving_test_unsafe login password {}").format(
                sql.Literal(password)
            )
        )
        admin.execute(setup)  # type: ignore[arg-type]
    try:
        url = psycopg.conninfo.make_conninfo(
            test_db.app_url, user="giving_test_unsafe", password=password
        )
        with pytest.raises(UnsafeDatabaseRole, match=message):
            make_pool(url)
    finally:
        with admin_connect(test_db.admin_url) as admin:
            admin.execute("drop owned by giving_test_unsafe")
            admin.execute("drop role giving_test_unsafe")


def test_a_pooled_connection_gives_back_any_advisory_lock(test_db: TestDatabase) -> None:
    pool = make_pool(test_db.app_url, min_size=1, max_size=1)
    try:
        with pool.connection() as conn:
            conn.execute("select pg_advisory_lock(42)")
        with psycopg.Connection.connect(test_db.app_url, autocommit=True) as other:
            row = other.execute("select pg_try_advisory_lock(42)").fetchone()
            assert row == (True,)
    finally:
        pool.close()
