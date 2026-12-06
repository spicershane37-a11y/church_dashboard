# SPDX-License-Identifier: AGPL-3.0-or-later
"""Creating churches and changing their status only through the two owner functions
(decision D31; review B8)."""

from __future__ import annotations

import json

import pytest
from psycopg import errors

from giving.contracts.settings import ChurchProfile
from giving.contracts.states import TENANT_TRANSITIONS, TenantStatus
from giving.core.clock import FakeClock
from giving.core.ids import ProviderAccountId, TenantId
from giving.db import service_tx, tenant_tx
from giving.db.pool import Conn, Pool
from tests.fixtures.factories import (
    CREATE_TENANT,
    SAFE_CAPABILITIES,
    activate_first_account,
    create_tenant_args,
    fake_sealed,
    make_church,
    prepare_for_activation,
)

P0001 = errors.RaiseException


def add_account(
    conn: Conn, tenant_id: TenantId, clock: FakeClock, status: str = "active"
) -> ProviderAccountId:
    """A probed-safe account; ``active`` the only way the program's login may make one
    (migration 0009: the church's first account, through ``church_change_apply``)."""
    now = clock.now()
    row = conn.execute(
        "insert into provider_accounts (tenant_id, processor, mode, key_sealed,"
        " webhook_secret_sealed, capabilities, capabilities_probed_at, status, created_at,"
        " updated_at) values (%s, 'fake', 'test', %s, %s, %s, %s, 'pending', %s, %s)"
        " returning id",
        (
            tenant_id,
            fake_sealed(),
            fake_sealed(),
            json.dumps(SAFE_CAPABILITIES.to_json()),
            now,
            now,
            now,
        ),
    ).fetchone()
    assert row is not None
    account_id = ProviderAccountId(row[0])
    if status == "active":
        activate_first_account(conn, account_id, now)
    return account_id


def status_of(pool: Pool, tenant_id: TenantId) -> str:
    with tenant_tx(pool, tenant_id) as conn:
        row = conn.execute("select status from tenants").fetchone()
    assert row is not None
    return str(row[0])


def set_status(conn: Conn, tenant_id: TenantId, status: str, clock: FakeClock) -> None:
    conn.execute("select set_tenant_status(%s, %s, %s)", (tenant_id, status, clock.now()))


def test_create_tenant_makes_the_church_its_settings_and_rate_check_at_once(
    app_pool: Pool, clock: FakeClock
) -> None:
    church = make_church(app_pool, clock)
    with tenant_tx(app_pool, church.tenant_id) as conn:
        assert conn.execute("select status from tenants").fetchone() == ("pending",)
        assert conn.execute("select count(*) from tenant_settings").fetchone() == (1,)
        assert conn.execute("select state from rate_check").fetchone() == ("not_applied",)


def test_a_church_with_bad_settings_is_not_half_made(app_pool: Pool, clock: FakeClock) -> None:
    args = list(create_tenant_args(900, "test-church-half", "Not/AZone", clock.now()))
    with pytest.raises(errors.CheckViolation), service_tx(app_pool) as conn:
        conn.execute(CREATE_TENANT, args)
    with service_tx(app_pool) as conn:
        made = conn.execute("select count(*) from tenants where slug = 'test-church-half'")
        assert made.fetchone() == (0,)


@pytest.mark.parametrize(
    ("column", "value"),
    [
        (2, "EST5EDT; drop"),  # time zone
        (4, json.dumps({"version": 1, "small_group_threshold": 2})),  # policy below the floor
        (7, json.dumps({"version": 1, "min_gift_cents": 0, "max_gift_cents": 1,
                        "daily_run_ceiling_cents": 1})),  # limits
        (5, json.dumps({"version": 2})),  # features of an unknown version
    ],
)  # fmt: skip
def test_the_database_checks_the_settings_it_can(
    app_pool: Pool, clock: FakeClock, column: int, value: str
) -> None:
    args = list(create_tenant_args(901, "test-church-bad", "America/Chicago", clock.now()))
    args[column] = value
    with pytest.raises(errors.CheckViolation), service_tx(app_pool) as conn:
        conn.execute(CREATE_TENANT, args)


def test_a_church_cannot_create_another_church(app_pool: Pool, clock: FakeClock) -> None:
    church = make_church(app_pool, clock)
    args = create_tenant_args(902, "test-church-inner", "America/Chicago", clock.now())
    with (
        pytest.raises(errors.InsufficientPrivilege, match="service scope"),
        tenant_tx(app_pool, church.tenant_id) as conn,
    ):
        conn.execute(CREATE_TENANT, args)


def test_the_program_cannot_insert_a_church_or_set_its_status_directly(
    app_pool: Pool, clock: FakeClock
) -> None:
    church = make_church(app_pool, clock)
    with pytest.raises(errors.InsufficientPrivilege), service_tx(app_pool) as conn:
        conn.execute(
            "insert into tenants (slug, display_name, created_at, updated_at)"
            " values ('test-direct', 'Test Direct', now(), now())"
        )
    with pytest.raises(errors.InsufficientPrivilege), service_tx(app_pool) as conn:
        conn.execute("update tenants set status = 'active' where id = %s", (church.tenant_id,))


def test_a_church_becomes_active_only_with_a_safe_account(app_pool: Pool, clock: FakeClock) -> None:
    church = make_church(app_pool, clock)
    tid = church.tenant_id
    with pytest.raises(P0001, match="verified, safe processor account"), service_tx(app_pool) as c:
        set_status(c, tid, "active", clock)
    with tenant_tx(app_pool, tid) as conn:
        add_account(conn, tid, clock, status="pending")
    with pytest.raises(P0001, match="verified, safe"), tenant_tx(app_pool, tid) as conn:
        set_status(conn, tid, "active", clock)
    with pytest.raises(errors.InsufficientPrivilege), tenant_tx(app_pool, tid) as conn:
        conn.execute("update provider_accounts set status = 'active'")  # migration 0009
    with tenant_tx(app_pool, tid) as conn:
        ((account,),) = conn.execute("select id from provider_accounts").fetchall()
        activate_first_account(conn, account, clock.now())
        prepare_for_activation(conn, tid, clock)
        set_status(conn, tid, "active", clock)
    assert status_of(app_pool, tid) == "active"


def test_a_church_needs_a_complete_profile_to_become_active(
    app_pool: Pool, clock: FakeClock
) -> None:
    church = make_church(app_pool, clock)
    tid = church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        add_account(conn, tid, clock)
        ((contact,),) = conn.execute(
            "select profile ->> 'contact_email' from tenant_settings"
        ).fetchall()
        incomplete = ChurchProfile(legal_name="Test Church", contact_email=contact)
        conn.execute("update tenant_settings set profile = %s", (json.dumps(incomplete.to_json()),))
    with pytest.raises(P0001, match="complete profile"), tenant_tx(app_pool, tid) as conn:
        set_status(conn, tid, "active", clock)


def test_a_church_can_set_only_its_own_status(app_pool: Pool, clock: FakeClock) -> None:
    a, b = make_church(app_pool, clock), make_church(app_pool, clock)
    with (
        pytest.raises(errors.NoDataFound, match="no such church"),
        tenant_tx(app_pool, a.tenant_id) as conn,
    ):
        set_status(conn, b.tenant_id, "closed", clock)
    with pytest.raises(errors.NoDataFound), service_tx(app_pool) as conn:
        set_status(conn, TenantId(a.tenant_id.__class__(int=1)), "closed", clock)
    assert status_of(app_pool, b.tenant_id) == "pending"


def test_closed_is_final(app_pool: Pool, clock: FakeClock) -> None:
    church = make_church(app_pool, clock)
    with service_tx(app_pool) as conn:
        set_status(conn, church.tenant_id, "closed", clock)
    with pytest.raises(P0001, match="from closed to pending"), service_tx(app_pool) as conn:
        set_status(conn, church.tenant_id, "pending", clock)


def test_the_database_church_status_machine_is_exactly_the_contract(owner_conn: Conn) -> None:
    allowed = set()
    for current in TenantStatus:
        for new in TenantStatus:
            row = owner_conn.execute(
                "select tenant_transition_allowed(%s, %s)", (current.value, new.value)
            ).fetchone()
            assert row is not None
            if row[0]:
                allowed.add((current, new))
    assert allowed == set(TENANT_TRANSITIONS)


def test_an_active_church_keeps_an_active_account(
    app_pool: Pool, clock: FakeClock, owner_conn: Conn
) -> None:
    church = make_church(app_pool, clock)
    tid = church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        add_account(conn, tid, clock)
        prepare_for_activation(conn, tid, clock)
        set_status(conn, tid, "active", clock)
    with pytest.raises(P0001, match="active processor account"), tenant_tx(app_pool, tid) as c:
        c.execute("update provider_accounts set status = 'disabled'")
    with tenant_tx(app_pool, tid) as conn:
        spare = add_account(conn, tid, clock, status="pending")
    # Replacing the account in one go is fine. Since migration 0009 only church_change_apply
    # (running as the owner) makes an account active, so the owner stands in for it here.
    with owner_conn.transaction():
        owner_conn.execute("select set_config('app.tenant_id', %s, true)", (str(tid),))
        owner_conn.execute("update provider_accounts set status = 'disabled' where id <> %s",
                           (spare,))  # fmt: skip
        owner_conn.execute("update provider_accounts set status = 'active' where id = %s",
                           (spare,))  # fmt: skip
    with tenant_tx(app_pool, tid) as conn:  # so is setting the church pending first
        set_status(conn, tid, "pending", clock)
        conn.execute("update provider_accounts set status = 'disabled'")


def test_large_objects_cannot_be_made(app_pool: Pool, clock: FakeClock) -> None:
    church = make_church(app_pool, clock)
    with pytest.raises(errors.InsufficientPrivilege), tenant_tx(app_pool, church.tenant_id) as c:
        c.execute("select lo_create(0)")
