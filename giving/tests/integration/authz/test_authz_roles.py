# SPDX-License-Identifier: AGPL-3.0-or-later
"""Granting and removing church roles (``RolesApi``): who may, what is refused, that every
change is in the log, and the steward's delay, alert and cancellation (decisions D34, 16;
review F5, F6, F16)."""

from __future__ import annotations

import json
import threading
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

import pytest

from giving.audit import AuditWriter, read_rows, verify_chain
from giving.authz import Roles
from giving.contracts.audit import JsonValue
from giving.contracts.authz import STEWARD_GRANT_DELAY, PendingGrant, Principal, PrincipalKind, Role
from giving.contracts.email import Recipient, RecipientKind, TemplateKind, check_params
from giving.contracts.vault import KeyVault, SealPurpose
from giving.core.clock import FakeClock
from giving.core.errors import ConfigError, Conflict, InvalidInput, NotFound, PermissionDenied
from giving.core.ids import OutboxEmailId, TenantId, UserId
from giving.db import tenant_tx
from giving.db.pool import Conn, Pool
from giving.vault import seal
from tests.fixtures.factories import fake_sealed, insert_user, make_church, user_email, user_name
from tests.fixtures.real_stack import RealStack, ready_church
from tests.integration.audit.fakes import FakeSeal, FakeVault, church_user


@dataclass
class StrictOutbox:
    """``EnqueueEmail`` as its docstring says: exact parameters (``check_params``), the
    recipient kind, an aware time; it keeps what it was asked to queue."""

    queued: list[tuple[TemplateKind, Recipient, Mapping[str, JsonValue]]] = field(
        default_factory=list
    )

    def __call__(
        self,
        conn: Conn,
        *,
        kind: TemplateKind,
        recipient: Recipient,
        params: Mapping[str, JsonValue],
        vault: KeyVault,
        at: datetime,
        send_after: datetime | None = None,
    ) -> OutboxEmailId | None:
        check_params(kind, params)
        assert at.tzinfo is not None
        self.queued.append((kind, recipient, dict(params)))
        return OutboxEmailId(uuid.uuid4())


def make_roles(outbox: StrictOutbox | None = None) -> Roles:
    return Roles(
        audit=AuditWriter(seal=FakeSeal()),
        vault=FakeVault(),
        enqueue_email=outbox or StrictOutbox(),
    )


ROLES = make_roles()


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
    outbox = StrictOutbox()
    roles = make_roles(outbox)
    now = clock.now()
    with tenant_tx(app_pool, tid) as conn:
        roles.grant_role(conn, alice, Role.OFFICER, by=operator(tid), at=now)
        roles.grant_role(conn, bob, Role.BOOKKEEPER, by=officer(tid, alice), at=now)
        roles.grant_role(conn, bob, Role.STEWARD, by=officer(tid, alice), at=now)
        # decision 16: the steward role counts only a day later
        assert roles.roles_of(conn, bob, at=now) == {Role.BOOKKEEPER}
        later = now + STEWARD_GRANT_DELAY
        assert roles.roles_of(conn, bob, at=later - timedelta(microseconds=1)) == {Role.BOOKKEEPER}
        assert roles.roles_of(conn, bob, at=later) == {Role.BOOKKEEPER, Role.STEWARD}
        roles.remove_role(conn, bob, Role.BOOKKEEPER, by=officer(tid, alice), at=now)
        assert roles.roles_of(conn, bob, at=later) == {Role.STEWARD}
        [(granted_by,)] = conn.execute(
            "select granted_by from user_roles where user_id = %s and role = 'steward'", (bob,)
        ).fetchall()
        rows = read_rows(conn)
        assert verify_chain(conn, tenant_id=tid).ok
    assert granted_by == alice
    assert [(r.actor_kind, r.action, r.subject_id, r.data) for r in rows] == [
        ("operator", "role.granted", str(alice), '{"role":"officer"}'),
        ("user", "role.granted", str(bob), '{"role":"bookkeeper"}'),
        (
            "user",
            "role.granted",
            str(bob),
            '{"effective_at":"2026-12-02T12:00:00.000000Z","role":"steward"}',
        ),
        ("user", "role.removed", str(bob), '{"role":"bookkeeper"}'),
    ]
    # Every officer is told at once (decision 16, review F5).
    assert outbox.queued == [
        (
            TemplateKind.OFFICER_ALERT,
            Recipient(kind=RecipientKind.OFFICERS),
            {"alert": "steward_granted", "subject_id": str(bob), "day": "2026-12-01"},
        )
    ]


def test_a_pending_steward_grant_is_listed_and_any_officer_can_cancel_it(
    app_pool: Pool, clock: FakeClock
) -> None:
    tid, (alice, bob, carol) = people(app_pool, clock, 3)
    now = clock.now()
    with tenant_tx(app_pool, tid) as conn:
        ROLES.grant_role(conn, alice, Role.OFFICER, by=operator(tid), at=now)
        ROLES.grant_role(conn, carol, Role.OFFICER, by=operator(tid), at=now)
        ROLES.grant_role(conn, bob, Role.STEWARD, by=officer(tid, alice), at=now)
        assert ROLES.pending_grants(conn, at=now) == [
            PendingGrant(
                user_id=bob,
                role=Role.STEWARD,
                granted_by=alice,
                granted_at=now,
                effective_at=now + STEWARD_GRANT_DELAY,
            )
        ]
        assert ROLES.pending_grants(conn, at=now + STEWARD_GRANT_DELAY) == []
        # Carol, another officer, cancels it before it takes effect.
        ROLES.remove_role(
            conn, bob, Role.STEWARD, by=officer(tid, carol), at=now + timedelta(hours=1)
        )
        assert ROLES.pending_grants(conn, at=now) == []
        assert ROLES.roles_of(conn, bob, at=now + STEWARD_GRANT_DELAY) == frozenset()
        [*_, last] = read_rows(conn)
    assert (last.action, last.actor_id, last.subject_id) == (
        "role.grant_cancelled",
        str(carol),
        str(bob),
    )


def test_nobody_makes_themselves_a_steward(app_pool: Pool, clock: FakeClock) -> None:
    """Decision D34: another officer must. Refused here before the database refuses it."""
    tid, (alice,) = people(app_pool, clock, 1)
    with tenant_tx(app_pool, tid) as conn:
        ROLES.grant_role(conn, alice, Role.OFFICER, by=operator(tid), at=clock.now())
    with pytest.raises(PermissionDenied), tenant_tx(app_pool, tid) as conn:
        ROLES.grant_role(conn, alice, Role.STEWARD, by=officer(tid, alice), at=clock.now())
    with pytest.raises(PermissionDenied), tenant_tx(app_pool, tid) as conn:
        ROLES.grant_role(conn, alice, Role.STEWARD, by=operator(tid), at=clock.now())
    with tenant_tx(app_pool, tid) as conn:
        assert ROLES.roles_of(conn, alice, at=clock.now()) == {Role.OFFICER}
        assert [r.action for r in read_rows(conn)] == ["role.granted"]


def test_only_an_active_officer_makes_a_steward(app_pool: Pool, clock: FakeClock) -> None:
    tid, (alice, bob, carol) = people(app_pool, clock, 3)
    now = clock.now()
    with tenant_tx(app_pool, tid) as conn:
        ROLES.grant_role(conn, alice, Role.OFFICER, by=operator(tid), at=now)
        ROLES.grant_role(conn, carol, Role.LEADER, by=operator(tid), at=now)
    # A leader whose principal claims to be an officer is still not one.
    with pytest.raises(PermissionDenied), tenant_tx(app_pool, tid) as conn:
        ROLES.grant_role(conn, bob, Role.STEWARD, by=officer(tid, carol), at=now)
    with tenant_tx(app_pool, tid) as conn:
        conn.execute("update users set status = 'disabled' where id = %s", (alice,))
    with pytest.raises(PermissionDenied), tenant_tx(app_pool, tid) as conn:
        ROLES.grant_role(conn, bob, Role.STEWARD, by=officer(tid, alice), at=now)
    with tenant_tx(app_pool, tid) as conn:
        assert ROLES.pending_grants(conn, at=now) == []


def test_an_officer_cannot_be_made_steward_by_an_officer_they_made(
    app_pool: Pool, clock: FakeClock
) -> None:
    """Review F5 (x3b): an officer invites a second account, makes it officer, and has it make
    them steward. Refused directly and through a chain; another officer can still do it."""
    tid, (alice, puppet, puppet2, dave) = people(app_pool, clock, 4)
    now = clock.now()
    with tenant_tx(app_pool, tid) as conn:
        ROLES.grant_role(conn, alice, Role.OFFICER, by=operator(tid), at=now)
        ROLES.grant_role(conn, dave, Role.OFFICER, by=operator(tid), at=now)
        ROLES.grant_role(conn, puppet, Role.OFFICER, by=officer(tid, alice), at=now)
        ROLES.grant_role(conn, puppet2, Role.OFFICER, by=officer(tid, puppet), at=now)
    for made_by_alice in (puppet, puppet2):
        with pytest.raises(PermissionDenied), tenant_tx(app_pool, tid) as conn:
            ROLES.grant_role(conn, alice, Role.STEWARD, by=officer(tid, made_by_alice), at=now)
    with tenant_tx(app_pool, tid) as conn:
        ROLES.grant_role(conn, alice, Role.STEWARD, by=officer(tid, dave), at=now)
        assert [g.user_id for g in ROLES.pending_grants(conn, at=now)] == [alice]


def test_the_sock_puppet_check_follows_only_current_officer_grants(
    app_pool: Pool, clock: FakeClock
) -> None:
    """What the check does not see (hand-back): once the middle account's officer role is
    removed, the chain is broken. The 24-hour wait and every officer's alert remain."""
    tid, (alice, puppet, puppet2) = people(app_pool, clock, 3)
    now = clock.now()
    with tenant_tx(app_pool, tid) as conn:
        ROLES.grant_role(conn, alice, Role.OFFICER, by=operator(tid), at=now)
        ROLES.grant_role(conn, puppet, Role.OFFICER, by=officer(tid, alice), at=now)
        ROLES.grant_role(conn, puppet2, Role.OFFICER, by=officer(tid, puppet), at=now)
        ROLES.remove_role(conn, puppet, Role.OFFICER, by=officer(tid, alice), at=now)
        ROLES.grant_role(conn, alice, Role.STEWARD, by=officer(tid, puppet2), at=now)
        assert [g.user_id for g in ROLES.pending_grants(conn, at=now)] == [alice]


def test_a_steward_grant_with_no_way_to_alert_the_officers_is_refused(
    app_pool: Pool, clock: FakeClock
) -> None:
    tid, (alice, bob) = people(app_pool, clock, 2)
    silent = Roles(audit=AuditWriter(seal=FakeSeal()), vault=FakeVault())
    with tenant_tx(app_pool, tid) as conn:
        silent.grant_role(conn, alice, Role.OFFICER, by=operator(tid), at=clock.now())
        with pytest.raises(ConfigError):
            silent.grant_role(conn, bob, Role.STEWARD, by=officer(tid, alice), at=clock.now())
        assert silent.pending_grants(conn, at=clock.now()) == []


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


def test_a_church_always_keeps_an_active_officer(app_pool: Pool, clock: FakeClock) -> None:
    """Review F16: a disabled officer does not count."""
    tid, (alice, bob, carol) = people(app_pool, clock, 3)
    now = clock.now()
    with tenant_tx(app_pool, tid) as conn:
        ROLES.grant_role(conn, alice, Role.OFFICER, by=operator(tid), at=now)
        with pytest.raises(Conflict):
            ROLES.remove_role(conn, alice, Role.OFFICER, by=officer(tid, alice), at=now)
        ROLES.grant_role(conn, carol, Role.OFFICER, by=officer(tid, alice), at=now)
        conn.execute("update users set status = 'disabled' where id = %s", (carol,))
    with pytest.raises(Conflict), tenant_tx(app_pool, tid) as conn:
        ROLES.remove_role(conn, alice, Role.OFFICER, by=officer(tid, alice), at=now)
    with tenant_tx(app_pool, tid) as conn:
        ROLES.grant_role(conn, bob, Role.OFFICER, by=officer(tid, alice), at=now)
        ROLES.remove_role(conn, alice, Role.OFFICER, by=officer(tid, bob), at=now)
        # The disabled officer's own role can go: it was never the one that counted.
        ROLES.remove_role(conn, carol, Role.OFFICER, by=officer(tid, bob), at=now)
        assert ROLES.roles_of(conn, bob, at=now) == {Role.OFFICER}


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


# --- Against the real neighbours (R6) -----------------------------------------------------


def real_user(stack: RealStack, conn: Conn, tenant_id: TenantId, n: int) -> UserId:
    """A user as P09 stores one: identity sealed under the church's key with the real vault,
    so the real outbox can open the address."""
    now = stack.clock.now()
    identity = json.dumps({"name": user_name(n), "email": user_email(n)}, separators=(",", ":"))
    sealed = seal(
        identity.encode(),
        tenant_id=tenant_id,
        purpose=SealPurpose.USER_IDENTITY,
        vault=stack.vault,
        conn=conn,
    ).encode()
    row = conn.execute(
        "insert into users (tenant_id, email_bidx, email_bidx_key_version, identity_sealed,"
        " totp_secret_sealed, status, created_at, updated_at)"
        " values (%s, %s, 1, %s, %s, 'active', %s, %s) returning id",
        (tenant_id, uuid.uuid4().bytes * 2, sealed, fake_sealed(), now, now),
    ).fetchone()
    assert row is not None
    return UserId(row[0])


def test_a_steward_grant_alerts_every_active_officer_through_the_real_outbox(
    real_stack: RealStack,
) -> None:
    church = ready_church(real_stack)
    tid, now = church.tenant_id, real_stack.clock.now()
    roles = Roles(audit=real_stack.audit, vault=real_stack.vault, enqueue_email=real_stack.outbox)
    with tenant_tx(real_stack.pool, tid) as conn:
        alice, bob, carol = (real_user(real_stack, conn, tid, n) for n in (901, 902, 903))
        roles.grant_role(conn, alice, Role.OFFICER, by=operator(tid), at=now)
        roles.grant_role(conn, carol, Role.OFFICER, by=officer(tid, alice), at=now)
        # The fixture's first officer has no real sealed address yet (a tenancy fix-phase item in
        # ready_church); this church's officers are the two made here with real addresses.
        conn.execute("update users set status = 'disabled' where id = %s", (church.officer,))
        roles.grant_role(conn, bob, Role.STEWARD, by=officer(tid, alice), at=now)
        keys = [
            r[0]
            for r in conn.execute(
                "select dedupe_key from outbox_emails where kind = 'officer_alert' order by 1"
            )
        ]
    assert keys == sorted(
        f"officer_alert:steward_granted:{bob}:2026-12-01:{who}" for who in (alice, carol)
    )
