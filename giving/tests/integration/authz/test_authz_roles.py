# SPDX-License-Identifier: AGPL-3.0-or-later
"""Granting and removing church roles (``RolesApi``): who may, what is refused, and that
every change is in the log (decision D34; PLAN 5.3)."""

from __future__ import annotations

import threading
import uuid
from dataclasses import replace

import pytest

from giving.audit import AuditWriter, read_rows, verify_chain
from giving.authz import Roles
from giving.contracts.authz import Principal, PrincipalKind, Role
from giving.core.clock import FakeClock
from giving.core.errors import Conflict, InvalidInput, NotFound, PermissionDenied
from giving.core.ids import TenantId, UserId
from giving.db import tenant_tx
from giving.db.pool import Pool
from tests.fixtures.factories import insert_user, make_church
from tests.integration.audit.fakes import FakeSeal, FakeVault, church_user

ROLES = Roles(audit=AuditWriter(seal=FakeSeal()), vault=FakeVault())


def people(app_pool: Pool, clock: FakeClock, n: int) -> tuple[TenantId, list[UserId]]:
    church = make_church(app_pool, clock)
    with tenant_tx(app_pool, church.tenant_id) as conn:
        return church.tenant_id, [insert_user(conn, church.tenant_id, clock) for _ in range(n)]


def officer(tenant_id: TenantId, user_id: UserId) -> Principal:
    return church_user(tenant_id, Role.OFFICER, user_id=user_id)


def operator(tenant_id: TenantId) -> Principal:
    return Principal(kind=PrincipalKind.OPERATOR, tenant_id=tenant_id, label="ops-cli")


def test_a_grant_and_a_removal_take_effect_and_are_logged(app_pool: Pool, clock: FakeClock) -> None:
    tid, (alice, bob) = people(app_pool, clock, 2)
    with tenant_tx(app_pool, tid) as conn:
        ROLES.grant_role(conn, alice, Role.OFFICER, by=operator(tid), at=clock.now())
        ROLES.grant_role(conn, bob, Role.BOOKKEEPER, by=officer(tid, alice), at=clock.now())
        ROLES.grant_role(conn, bob, Role.STEWARD, by=officer(tid, alice), at=clock.now())
        assert ROLES.roles_of(conn, bob) == {Role.BOOKKEEPER, Role.STEWARD}
        ROLES.remove_role(conn, bob, Role.BOOKKEEPER, by=officer(tid, alice), at=clock.now())
        assert ROLES.roles_of(conn, bob) == {Role.STEWARD}
        [(granted_by,)] = conn.execute(
            "select granted_by from user_roles where user_id = %s and role = 'steward'", (bob,)
        ).fetchall()
        rows = read_rows(conn)
        assert verify_chain(conn, tenant_id=tid).ok
    assert granted_by == alice
    assert [(r.actor_kind, r.action, r.subject_id, r.data) for r in rows] == [
        ("operator", "role.granted", str(alice), '{"role":"officer"}'),
        ("user", "role.granted", str(bob), '{"role":"bookkeeper"}'),
        # decision 16: a steward grant takes effect a day later, and the entry says when
        (
            "user",
            "role.granted",
            str(bob),
            '{"effective_at":"2026-12-02T12:00:00.000000Z","role":"steward"}',
        ),
        ("user", "role.removed", str(bob), '{"role":"bookkeeper"}'),
    ]


def test_nobody_makes_themselves_a_steward(app_pool: Pool, clock: FakeClock) -> None:
    """Decision D34: another officer must. Refused here before the database refuses it."""
    tid, (alice,) = people(app_pool, clock, 1)
    with pytest.raises(PermissionDenied), tenant_tx(app_pool, tid) as conn:
        ROLES.grant_role(conn, alice, Role.STEWARD, by=officer(tid, alice), at=clock.now())
    with pytest.raises(PermissionDenied), tenant_tx(app_pool, tid) as conn:
        ROLES.grant_role(conn, alice, Role.STEWARD, by=operator(tid), at=clock.now())
    with tenant_tx(app_pool, tid) as conn:
        assert ROLES.roles_of(conn, alice) == frozenset()
        assert read_rows(conn) == []


@pytest.mark.parametrize(
    "by",
    [
        Principal(kind=PrincipalKind.SYSTEM, tenant_id=None, label="scheduler"),
        Principal(kind=PrincipalKind.ANONYMOUS, tenant_id=None),
    ],
    ids=["system", "anonymous"],
)
def test_only_a_church_user_or_the_operator_changes_roles(
    app_pool: Pool, clock: FakeClock, by: Principal
) -> None:
    tid, (alice,) = people(app_pool, clock, 1)

    with pytest.raises(PermissionDenied), tenant_tx(app_pool, tid) as conn:
        ROLES.grant_role(conn, alice, Role.LEADER, by=replace(by, tenant_id=tid), at=clock.now())
    no_church = church_user(tid, Role.OFFICER)
    with pytest.raises(PermissionDenied), tenant_tx(app_pool, tid) as conn:
        ROLES.grant_role(
            conn, alice, Role.LEADER, by=replace(no_church, tenant_id=None), at=clock.now()
        )


def test_the_giver_role_is_never_granted_or_removed(app_pool: Pool, clock: FakeClock) -> None:
    tid, (alice,) = people(app_pool, clock, 1)
    with tenant_tx(app_pool, tid) as conn:
        for change in (ROLES.grant_role, ROLES.remove_role):
            with pytest.raises(InvalidInput):
                change(conn, alice, Role.GIVER, by=operator(tid), at=clock.now())


def test_grants_and_removals_that_make_no_sense_are_refused(
    app_pool: Pool, clock: FakeClock
) -> None:
    tid, (alice, bob) = people(app_pool, clock, 2)
    stranger = UserId(uuid.uuid4())
    by = operator(tid)
    with tenant_tx(app_pool, tid) as conn:
        ROLES.grant_role(conn, alice, Role.LEADER, by=by, at=clock.now())
        with pytest.raises(Conflict):
            ROLES.grant_role(conn, alice, Role.LEADER, by=by, at=clock.now())
        with pytest.raises(NotFound):
            ROLES.grant_role(conn, stranger, Role.LEADER, by=by, at=clock.now())
        with pytest.raises(NotFound):
            ROLES.remove_role(conn, bob, Role.LEADER, by=by, at=clock.now())
        conn.execute("update users set status = 'disabled' where id = %s", (bob,))
        with pytest.raises(Conflict):
            ROLES.grant_role(conn, bob, Role.LEADER, by=by, at=clock.now())


def test_a_user_of_another_church_is_not_found(app_pool: Pool, clock: FakeClock) -> None:
    tid, _ = people(app_pool, clock, 1)
    _, (theirs,) = people(app_pool, clock, 1)
    with pytest.raises(NotFound), tenant_tx(app_pool, tid) as conn:
        ROLES.grant_role(conn, theirs, Role.LEADER, by=operator(tid), at=clock.now())


def test_a_church_always_keeps_an_officer(app_pool: Pool, clock: FakeClock) -> None:
    tid, (alice, bob) = people(app_pool, clock, 2)
    with tenant_tx(app_pool, tid) as conn:
        ROLES.grant_role(conn, alice, Role.OFFICER, by=operator(tid), at=clock.now())
        with pytest.raises(Conflict):
            ROLES.remove_role(conn, alice, Role.OFFICER, by=officer(tid, alice), at=clock.now())
        ROLES.grant_role(conn, bob, Role.OFFICER, by=officer(tid, alice), at=clock.now())
        ROLES.remove_role(conn, alice, Role.OFFICER, by=officer(tid, bob), at=clock.now())
        assert ROLES.roles_of(conn, bob) == {Role.OFFICER}


def test_two_officers_removing_each_other_at_once_leave_one(
    app_pool: Pool, clock: FakeClock
) -> None:
    tid, (alice, bob) = people(app_pool, clock, 2)
    with tenant_tx(app_pool, tid) as conn:
        ROLES.grant_role(conn, alice, Role.OFFICER, by=operator(tid), at=clock.now())
        ROLES.grant_role(conn, bob, Role.OFFICER, by=officer(tid, alice), at=clock.now())
    both_inside = threading.Barrier(2, timeout=10)
    outcomes: dict[UserId, str] = {}

    def remove(target: UserId, by: UserId) -> None:
        try:
            with tenant_tx(app_pool, tid) as conn:
                conn.execute("select 1")
                both_inside.wait()
                ROLES.remove_role(conn, target, Role.OFFICER, by=officer(tid, by), at=clock.now())
            outcomes[target] = "removed"
        except Conflict:
            outcomes[target] = "refused"

    threads = [
        threading.Thread(target=remove, args=(alice, bob)),
        threading.Thread(target=remove, args=(bob, alice)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(outcomes.values()) == ["refused", "removed"]
    with tenant_tx(app_pool, tid) as conn:
        [(left,)] = conn.execute(
            "select count(*) from user_roles where role = 'officer'"
        ).fetchall()
    assert left == 1
