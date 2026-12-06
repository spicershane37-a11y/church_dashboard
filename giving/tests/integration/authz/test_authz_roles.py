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

import psycopg
import pytest
from psycopg.errors import InsufficientPrivilege

from giving.audit import AuditWriter, read_rows, verify_chain
from giving.authz import Roles
from giving.contracts.audit import JsonValue
from giving.contracts.authz import (
    OFFICER_GRANT_DELAY,
    OPERATOR_OFFICER_DELAY,
    STEWARD_GRANT_DELAY,
    PendingGrant,
    Principal,
    PrincipalKind,
    Role,
)
from giving.contracts.email import Recipient, RecipientKind, TemplateKind, check_params
from giving.contracts.vault import KeyVault, SealPurpose, place
from giving.core.clock import FakeClock
from giving.core.errors import ConfigError, Conflict, InvalidInput, NotFound, PermissionDenied
from giving.core.ids import OutboxEmailId, TenantId, UserId
from giving.db import tenant_tx
from giving.db.pool import Conn, Pool
from giving.integrity.users import seal_user_status
from giving.vault import LocalKeyVault, seal
from tests.fixtures.factories import (
    fake_sealed,
    insert_user,
    make_church,
    owner_tx,
    resigned_state,
    signed_state,
    user_email,
    user_name,
)
from tests.fixtures.real_stack import RealStack, ready_church
from tests.integration.audit.fakes import FakeSeal, church_user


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


ROLE_VAULT = LocalKeyVault.from_spec(LocalKeyVault.generate_spec())
"""A real vault: every role row now carries its MAC under the church's audit key (made the
first time it is needed), which a stand-in that refuses to wrap cannot give."""


def make_roles(outbox: StrictOutbox | None = None) -> Roles:
    return Roles(
        audit=AuditWriter(seal=FakeSeal()),
        vault=ROLE_VAULT,
        enqueue_email=outbox or StrictOutbox(),
    )


ROLES = make_roles()


def people(app_pool: Pool, clock: FakeClock, n: int) -> tuple[TenantId, list[UserId]]:
    church = make_church(app_pool, clock)
    with tenant_tx(app_pool, church.tenant_id) as conn:
        users = [insert_user(conn, church.tenant_id, clock) for _ in range(n)]
        # As create-church does: its first signed manifest (fix-integrity-2).
        signed_state(conn, church.tenant_id, vault=ROLE_VAULT, at=clock.now())
        return church.tenant_id, users


def officer(tenant_id: TenantId, user_id: UserId) -> Principal:
    return church_user(tenant_id, Role.OFFICER, user_id=user_id)


def operator(tenant_id: TenantId) -> Principal:
    return Principal(kind=PrincipalKind.OPERATOR, tenant_id=tenant_id, label="ops-cli")


MONTH = timedelta(days=31)
"""Past both of fix A's steward rules (migration 0009): the granter an officer for 7 days,
and neither one bringing the other in within 30 days."""


def test_a_grant_and_a_removal_take_effect_and_are_logged(app_pool: Pool, clock: FakeClock) -> None:
    tid, (alice, bob) = people(app_pool, clock, 2)
    outbox = StrictOutbox()
    roles = make_roles(outbox)
    start = clock.now()
    now = start + MONTH  # the steward grant, a month after alice made bob bookkeeper
    with tenant_tx(app_pool, tid) as conn:
        roles.grant_role(conn, alice, Role.OFFICER, by=operator(tid), at=start)
        roles.grant_role(conn, bob, Role.BOOKKEEPER, by=officer(tid, alice), at=start)
        clock.set(now)  # the database's clock as well (migration 0012, CONFIRM N11)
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
            '{"effective_at":"2027-01-02T12:00:00.000000Z","role":"steward"}',
        ),
        ("user", "role.removed", str(bob), '{"role":"bookkeeper"}'),
    ]
    # Every officer is told at once (decision 16, review F5).
    assert outbox.queued == [
        (
            TemplateKind.OFFICER_ALERT,
            Recipient(kind=RecipientKind.OFFICERS),
            {"alert": "steward_granted", "subject_id": str(bob), "day": "2027-01-01"},
        )
    ]


def test_an_officer_grant_waits_a_day_and_tells_every_officer_and_the_contact_address(
    app_pool: Pool, clock: FakeClock
) -> None:
    """Fix A item 2 (R3 F2): the church's first officer takes effect at once; every later
    one 24 hours after an officer grants it, with every officer and the contact address told
    at once; any officer may cancel it meanwhile. The database gives no shorter wait."""
    tid, (alice, bob, carol) = people(app_pool, clock, 3)
    outbox = StrictOutbox()
    roles = make_roles(outbox)
    now = clock.now()
    with tenant_tx(app_pool, tid) as conn:
        roles.grant_role(conn, alice, Role.OFFICER, by=operator(tid), at=now)
        assert roles.roles_of(conn, alice, at=now) == {Role.OFFICER}  # the first: at once
        roles.grant_role(conn, bob, Role.OFFICER, by=officer(tid, alice), at=now)
        assert roles.roles_of(conn, bob, at=now + timedelta(hours=23)) == frozenset()
        assert roles.roles_of(conn, bob, at=now + OFFICER_GRANT_DELAY) == {Role.OFFICER}
        roles.grant_role(conn, carol, Role.OFFICER, by=officer(tid, alice), at=now)
        roles.remove_role(conn, carol, Role.OFFICER, by=officer(tid, alice), at=now)
        assert [r.action for r in read_rows(conn)][-1] == "role.grant_cancelled"
    assert [(q[1].kind, q[2]["alert"]) for q in outbox.queued] == [
        (RecipientKind.OFFICERS_AND_CONTACT, "officer_granted"),
        (RecipientKind.OFFICERS_AND_CONTACT, "officer_granted"),
    ]
    with tenant_tx(app_pool, tid) as conn, conn.transaction(force_rollback=True):
        conn.execute(  # straight to the database function, a minute's wait
            "select role_grant(%s, 'officer', %s, 'user', %s, %s, %s)",
            (carol, alice, str(alice), now + timedelta(minutes=1), now),
        )
        # CONFIRM-2 X5 (migration 0013): the database sets the start from its own clock, so
        # the wait asked for is not the wait given: still 24 hours.
        assert conn.execute(
            "select effective_at >= db_now() + interval '24 hours' from user_roles"
            " where user_id = %s and role = 'officer'",
            (carol,),
        ).fetchall() == [(True,)]
    with pytest.raises(InsufficientPrivilege), tenant_tx(app_pool, tid) as conn:
        conn.execute(  # nor by someone who is not an officer
            "select role_grant(%s, 'officer', %s, 'user', %s, %s, %s)",
            (carol, carol, str(carol), now + OFFICER_GRANT_DELAY, now),
        )


def test_the_operator_adds_an_officer_only_where_there_is_none_and_then_waits(
    app_pool: Pool, clock: FakeClock
) -> None:
    """Fix A item 3 (R3 F3, R2 F1): the operator's officer is refused while the church has an
    active officer; with none (after it had some), it waits 72 hours and the contact address
    is told (the officers' alert falls back to it)."""
    tid, (alice, bob, carol) = people(app_pool, clock, 3)
    outbox = StrictOutbox()
    roles = make_roles(outbox)
    now = clock.now()
    with tenant_tx(app_pool, tid) as conn:
        roles.grant_role(conn, alice, Role.OFFICER, by=operator(tid), at=now)
    with pytest.raises(PermissionDenied), tenant_tx(app_pool, tid) as conn:
        roles.grant_role(conn, bob, Role.OFFICER, by=operator(tid), at=now)
    # Alice leaves for good; only the owner can now do that alone (migration 0012: the
    # program's login disables an officer only through a change everyone is told of).
    with owner_tx(tid) as owner:
        owner.execute("update users set status = 'disabled' where id = %s", (alice,))
    with tenant_tx(app_pool, tid) as conn:
        resigned_state(conn, tid, vault=ROLE_VAULT, at=now)  # the owner's step, signed
        roles.grant_role(conn, bob, Role.OFFICER, by=operator(tid), at=now)
        assert roles.roles_of(conn, bob, at=now + timedelta(hours=71)) == frozenset()
        assert roles.roles_of(conn, bob, at=now + OPERATOR_OFFICER_DELAY) == {Role.OFFICER}
    assert [(q[1].kind, q[2]["alert"]) for q in outbox.queued] == [
        (RecipientKind.OFFICERS_AND_CONTACT, "officer_added_by_operator")
    ]
    with pytest.raises(InsufficientPrivilege), tenant_tx(app_pool, tid) as conn:
        conn.execute(  # the database refuses a shorter wait for the operator
            "select role_grant(%s, 'officer', null, 'operator', 'ops-cli', %s, %s)",
            (carol, now + OFFICER_GRANT_DELAY, now),
        )


def test_a_steward_is_made_only_by_an_officer_of_a_week_who_did_not_bring_them_in(
    app_pool: Pool, clock: FakeClock
) -> None:
    """Fix A item 2 (R3 F2): the granter has been an officer for at least 7 days; the
    granter did not invite the grantee or give them a role within 30 days; and the grantee
    did not do so for the granter either."""
    tid, (alice, bob, carol) = people(app_pool, clock, 3)
    now = clock.now()
    with tenant_tx(app_pool, tid) as conn:
        ROLES.grant_role(conn, alice, Role.OFFICER, by=operator(tid), at=now)
        ROLES.grant_role(conn, bob, Role.LEADER, by=officer(tid, alice), at=now)
    # Alice is not yet an officer of a week.
    with pytest.raises(PermissionDenied), tenant_tx(app_pool, tid) as conn:
        ROLES.grant_role(conn, carol, Role.STEWARD, by=officer(tid, alice), at=now)
    week = now + timedelta(days=7)
    clock.set(week)
    with tenant_tx(app_pool, tid) as conn:  # a week on, a person she did not bring in: fine
        ROLES.grant_role(conn, carol, Role.STEWARD, by=officer(tid, alice), at=week)
    # Bob, whom she made leader a week ago, not before 30 days have passed.
    with pytest.raises(PermissionDenied), tenant_tx(app_pool, tid) as conn:
        ROLES.grant_role(conn, bob, Role.STEWARD, by=officer(tid, alice), at=week)
    clock.set(now + MONTH)
    with tenant_tx(app_pool, tid) as conn:
        ROLES.grant_role(conn, bob, Role.STEWARD, by=officer(tid, alice), at=now + MONTH)
        assert {g.user_id for g in ROLES.pending_grants(conn, at=now + MONTH)} == {bob}


def test_a_steward_is_not_made_by_someone_the_grantee_brought_in(
    app_pool: Pool, clock: FakeClock
) -> None:
    """The other direction of fix A's rule, which the chain check (officer roles only) does
    not see: carol makes frank a leader; frank, made officer by alice, then makes carol
    steward. Refused by the database for 30 days."""
    tid, (alice, carol, frank) = people(app_pool, clock, 3)
    now = clock.now()
    day = now + OFFICER_GRANT_DELAY
    with tenant_tx(app_pool, tid) as conn:
        ROLES.grant_role(conn, alice, Role.OFFICER, by=operator(tid), at=now)
        ROLES.grant_role(conn, carol, Role.OFFICER, by=officer(tid, alice), at=now)
    clock.set(day)
    with tenant_tx(app_pool, tid) as conn:
        ROLES.grant_role(conn, frank, Role.LEADER, by=officer(tid, carol), at=day)
        ROLES.grant_role(conn, frank, Role.OFFICER, by=officer(tid, alice), at=day)
    week = day + OFFICER_GRANT_DELAY + timedelta(days=7)
    clock.set(week)
    with pytest.raises(PermissionDenied), tenant_tx(app_pool, tid) as conn:
        ROLES.grant_role(conn, carol, Role.STEWARD, by=officer(tid, frank), at=week)
    clock.set(day + MONTH)
    with tenant_tx(app_pool, tid) as conn:
        ROLES.grant_role(conn, carol, Role.STEWARD, by=officer(tid, frank), at=day + MONTH)
        assert [g.user_id for g in ROLES.pending_grants(conn, at=day + MONTH)] == [carol]


def test_a_pending_steward_grant_is_listed_and_any_officer_can_cancel_it(
    app_pool: Pool, clock: FakeClock
) -> None:
    tid, (alice, bob, carol) = people(app_pool, clock, 3)
    start = clock.now()
    now = start + MONTH
    with tenant_tx(app_pool, tid) as conn:
        ROLES.grant_role(conn, alice, Role.OFFICER, by=operator(tid), at=start)
        ROLES.grant_role(conn, carol, Role.OFFICER, by=officer(tid, alice), at=start)
        clock.set(now)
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
    with owner_tx(tid) as owner:  # alice gone (migration 0012: only by a change, or the owner)
        owner.execute("update users set status = 'disabled' where id = %s", (alice,))
    with pytest.raises(PermissionDenied), tenant_tx(app_pool, tid) as conn:
        ROLES.grant_role(conn, bob, Role.STEWARD, by=officer(tid, alice), at=now)
    with tenant_tx(app_pool, tid) as conn:
        assert ROLES.pending_grants(conn, at=now) == []


def test_an_officer_cannot_be_made_steward_by_an_officer_they_made(
    app_pool: Pool, clock: FakeClock
) -> None:
    """Review F5 (x3b): an officer invites a second account, makes it officer, and has it make
    them steward. Refused directly and through a chain, even long after (the chain rule has
    no time limit); the same officers can still make someone else steward. Since fix A only
    officers make officers, so a church's first officer is at the root of every chain."""
    tid, (alice, puppet, puppet2, erin) = people(app_pool, clock, 4)
    start = clock.now()
    with tenant_tx(app_pool, tid) as conn:
        ROLES.grant_role(conn, alice, Role.OFFICER, by=operator(tid), at=start)
        ROLES.grant_role(conn, puppet, Role.OFFICER, by=officer(tid, alice), at=start)
        day = start + OFFICER_GRANT_DELAY
        clock.set(day)
        ROLES.grant_role(conn, puppet2, Role.OFFICER, by=officer(tid, puppet), at=day)
    now = start + 2 * MONTH
    clock.set(now)
    for made_by_alice in (puppet, puppet2):
        with pytest.raises(PermissionDenied), tenant_tx(app_pool, tid) as conn:
            ROLES.grant_role(conn, alice, Role.STEWARD, by=officer(tid, made_by_alice), at=now)
    with tenant_tx(app_pool, tid) as conn:
        ROLES.grant_role(conn, erin, Role.STEWARD, by=officer(tid, puppet2), at=now)
        assert [g.user_id for g in ROLES.pending_grants(conn, at=now)] == [erin]


def test_the_sock_puppet_check_follows_only_current_officer_grants(
    app_pool: Pool, clock: FakeClock
) -> None:
    """What the check does not see (hand-back): once the middle account's officer role is
    removed, the chain is broken. What remains since fix A: each officer grant waited 24
    hours with every officer and the contact address told; the steward granter must be an
    officer of a week whom the grantee did not bring in within 30 days; and the steward
    grant itself waits 24 hours with every officer told."""
    tid, (alice, puppet, puppet2) = people(app_pool, clock, 3)
    now = clock.now()
    day = now + OFFICER_GRANT_DELAY
    with tenant_tx(app_pool, tid) as conn:
        ROLES.grant_role(conn, alice, Role.OFFICER, by=operator(tid), at=now)
        ROLES.grant_role(conn, puppet, Role.OFFICER, by=officer(tid, alice), at=now)
        clock.set(day)
        ROLES.grant_role(conn, puppet2, Role.OFFICER, by=officer(tid, puppet), at=day)
        # The middle account gives up its officer role (migration 0012: only by its own
        # leaving, or by a change everyone is told of).
        conn.execute(
            "select officer_self_removal(%s, 'remove_role', 'user', %s, %s)",
            (puppet, str(puppet), day),
        )
        resigned_state(conn, tid, vault=ROLE_VAULT, at=day)  # as the program's leaving signs it
        later = day + OFFICER_GRANT_DELAY + timedelta(days=7)
        clock.set(later)
        ROLES.grant_role(conn, alice, Role.STEWARD, by=officer(tid, puppet2), at=later)
        assert [g.user_id for g in ROLES.pending_grants(conn, at=later)] == [alice]


def test_a_steward_grant_with_no_way_to_alert_the_officers_is_refused(
    app_pool: Pool, clock: FakeClock
) -> None:
    tid, (alice, bob) = people(app_pool, clock, 2)
    silent = Roles(audit=AuditWriter(seal=FakeSeal()), vault=ROLE_VAULT)
    with tenant_tx(app_pool, tid) as conn:
        silent.grant_role(conn, alice, Role.OFFICER, by=operator(tid), at=clock.now())
        with pytest.raises(ConfigError):
            silent.grant_role(conn, bob, Role.STEWARD, by=officer(tid, alice), at=clock.now())
        with pytest.raises(ConfigError):  # nor an officer grant after the first (fix A)
            silent.grant_role(conn, bob, Role.OFFICER, by=officer(tid, alice), at=clock.now())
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
        resigned_state(conn, tid, vault=ROLE_VAULT, at=clock.now())  # a disabling, signed
        with pytest.raises(Conflict):
            ROLES.grant_role(conn, bob, Role.LEADER, by=by, at=clock.now())


def test_a_user_of_another_church_is_not_found(app_pool: Pool, clock: FakeClock) -> None:
    tid, _ = people(app_pool, clock, 1)
    _, (theirs,) = people(app_pool, clock, 1)
    with pytest.raises(NotFound), tenant_tx(app_pool, tid) as conn:
        ROLES.grant_role(conn, theirs, Role.LEADER, by=operator(tid), at=clock.now())


def test_a_church_always_keeps_an_active_officer(app_pool: Pool, clock: FakeClock) -> None:
    """Review F16: a disabled officer does not count. Since migration 0012 an officer in
    effect leaves only by a change (``officer_removal_do``): its own leaving is refused while
    it is the last active officer, and a disabled officer does not count as another."""
    tid, (alice, bob, carol) = people(app_pool, clock, 3)
    start = clock.now()

    def leave(conn: Conn, who: UserId) -> None:
        conn.execute(
            "select officer_self_removal(%s, 'remove_role', 'user', %s, %s)",
            (who, str(who), clock.now()),
        )

    with tenant_tx(app_pool, tid) as conn:
        ROLES.grant_role(conn, alice, Role.OFFICER, by=operator(tid), at=start)
        ROLES.grant_role(conn, carol, Role.OFFICER, by=officer(tid, alice), at=start)
        ROLES.grant_role(conn, bob, Role.OFFICER, by=officer(tid, alice), at=start)
    with pytest.raises(psycopg.errors.RaiseException), tenant_tx(app_pool, tid) as conn:
        leave(conn, alice)  # bob and carol are not yet in effect
    clock.set(start + OFFICER_GRANT_DELAY)
    with owner_tx(tid) as owner:
        owner.execute("update users set status = 'disabled' where id = %s", (carol,))
    with tenant_tx(app_pool, tid) as conn:
        leave(conn, alice)
    with pytest.raises(psycopg.errors.RaiseException), tenant_tx(app_pool, tid) as conn:
        leave(conn, bob)  # carol is disabled: she does not count
    with tenant_tx(app_pool, tid) as conn:
        assert ROLES.roles_of(conn, bob, at=clock.now()) == {Role.OFFICER}


def test_two_officers_leaving_at_once_leave_one(app_pool: Pool, clock: FakeClock) -> None:
    tid, (alice, bob) = people(app_pool, clock, 2)
    with tenant_tx(app_pool, tid) as conn:
        ROLES.grant_role(conn, alice, Role.OFFICER, by=operator(tid), at=clock.now())
        ROLES.grant_role(conn, bob, Role.OFFICER, by=officer(tid, alice), at=clock.now())
    clock.advance(OFFICER_GRANT_DELAY)  # bob's role is in effect (fix A: a day's wait)
    both_inside = threading.Barrier(2, timeout=10)
    outcomes: dict[UserId, str] = {}

    def leave(who: UserId) -> None:
        try:
            with tenant_tx(app_pool, tid) as conn:
                conn.execute("select 1")
                both_inside.wait()
                conn.execute(
                    "select officer_self_removal(%s, 'remove_role', 'user', %s, %s)",
                    (who, str(who), clock.now()),
                )
            outcomes[who] = "removed"
        except psycopg.errors.RaiseException:
            outcomes[who] = "refused"

    threads = [threading.Thread(target=leave, args=(who,)) for who in (alice, bob)]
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
    user_id = UserId(uuid.uuid4())
    identity = json.dumps({"name": user_name(n), "email": user_email(n)}, separators=(",", ":"))
    sealed = seal(
        identity.encode(),
        tenant_id=tenant_id,
        purpose=SealPurpose.USER_IDENTITY,
        vault=stack.vault,
        conn=conn,
        bind=place(SealPurpose.USER_IDENTITY, user_id),
    ).encode()
    conn.execute(
        "insert into users (tenant_id, id, email_bidx, email_bidx_key_version, identity_sealed,"
        " totp_secret_sealed, status, created_at, updated_at)"
        " values (%s, %s, %s, 1, %s, %s, 'active', %s, %s)",
        (tenant_id, user_id, uuid.uuid4().bytes * 2, sealed, fake_sealed(), now, now),
    )
    seal_user_status(conn, tenant_id, user_id, "active", vault=stack.vault, at=now)
    return user_id


def test_a_steward_grant_alerts_every_active_officer_through_the_real_outbox(
    real_stack: RealStack,
) -> None:
    church = ready_church(real_stack)
    tid, start = church.tenant_id, real_stack.clock.now()
    first = church.officer
    roles = real_stack.roles  # wired with the outbox, as the wiring map says
    now = start + MONTH
    with tenant_tx(real_stack.pool, tid) as conn:
        alice, bob, carol = (real_user(real_stack, conn, tid, n) for n in (901, 902, 903))
        roles.grant_role(conn, alice, Role.OFFICER, by=officer(tid, first), at=start)
        roles.grant_role(conn, carol, Role.OFFICER, by=officer(tid, first), at=start)
        real_stack.clock.set(now)
        roles.grant_role(conn, bob, Role.STEWARD, by=officer(tid, alice), at=now)
        keys = [
            r[0]
            for r in conn.execute(
                "select dedupe_key from outbox_emails where kind = 'officer_alert'"
                " and dedupe_key like 'officer_alert:steward_granted:%%' order by 1"
            )
        ]
    assert keys == sorted(
        f"officer_alert:steward_granted:{bob}:2027-01-01:{who}"
        for who in (church.officer, alice, carol)  # ready_church's officer too, invited by P09
    )
