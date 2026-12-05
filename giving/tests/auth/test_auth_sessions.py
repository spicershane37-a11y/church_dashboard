# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sessions: hashed at rest, expiring, idle-limited for church users, revocable, rotated at
sign-in, kept to their church, roles read on every request, sign-out everywhere."""

from __future__ import annotations

from datetime import timedelta

import pytest

from giving.auth.tokens import new_token, token_hash
from giving.contracts.auth import (
    GIVER_SESSION_LIFETIME,
    SESSION_IDLE_LIMIT,
    USER_SESSION_LIFETIME,
)
from giving.contracts.authz import Principal, PrincipalKind, Role
from giving.core.errors import Conflict, InvalidInput, NotFound, PermissionDenied
from giving.db.tx import tenant_tx
from tests.auth.conftest import Kit
from tests.fixtures.factories import grant_role_row, insert_user


def test_only_the_hash_of_a_session_token_is_stored(kit: Kit) -> None:
    church = kit.church()
    _, email = kit.add_giver(church)
    session = kit.giver_session(church, email)
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        rows = conn.execute("select * from sessions").fetchall()
    assert len(rows) == 1
    flat = b"".join(v if isinstance(v, bytes) else str(v).encode() for v in rows[0])
    assert token_hash(session.token) in flat
    assert session.token.encode() not in flat
    assert session.token not in repr(session)


def test_a_giver_session_lasts_its_lifetime_and_no_longer(kit: Kit) -> None:
    church = kit.church()
    _, email = kit.add_giver(church)
    session = kit.giver_session(church, email)
    kit.clock.advance(GIVER_SESSION_LIFETIME - timedelta(seconds=1))
    assert kit.principal(church, session.token) is not None  # givers have no idle limit
    kit.clock.advance(timedelta(seconds=1))
    assert kit.principal(church, session.token) is None


def test_a_user_session_lasts_its_lifetime_while_in_use(kit: Kit) -> None:
    church = kit.church()
    user = kit.signed_in_user(church)
    assert user.session.expires_at == kit.now() + USER_SESSION_LIFETIME
    step = SESSION_IDLE_LIMIT - timedelta(minutes=1)
    while kit.now() + step < user.session.expires_at:
        kit.clock.advance(step)
        assert kit.principal(church, user.session.token) is not None
    kit.clock.set(user.session.expires_at)
    assert kit.principal(church, user.session.token) is None


def test_a_user_session_left_idle_ends(kit: Kit) -> None:
    church = kit.church()
    user = kit.signed_in_user(church)
    kit.clock.advance(SESSION_IDLE_LIMIT - timedelta(seconds=1))
    assert kit.principal(church, user.session.token) is not None  # and that counts as use
    kit.clock.advance(SESSION_IDLE_LIMIT)
    assert kit.principal(church, user.session.token) is None


def test_sign_out_ends_the_session_and_only_that_one(kit: Kit) -> None:
    church = kit.church()
    _, email = kit.add_giver(church)
    first = kit.giver_session(church, email)
    second = kit.giver_session(church, email)
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        kit.auth.sign_out(conn, first.token, at=kit.now())
        kit.auth.sign_out(conn, first.token, at=kit.now())  # twice is harmless
        kit.auth.sign_out(conn, "not a token", at=kit.now())
        kit.auth.sign_out(conn, new_token(), at=kit.now())
    assert kit.principal(church, first.token) is None
    assert kit.principal(church, second.token) is not None


def test_each_sign_in_makes_a_new_session_and_retires_the_browsers_old_one(kit: Kit) -> None:
    church = kit.church()
    _, email = kit.add_giver(church)
    old = kit.giver_session(church, email)
    kit.request_giver_link(church, email)
    new = kit.redeem(church, kit.outbox.last_token(), previous=old.token)
    assert new.token != old.token
    assert new.session_id != old.session_id
    assert kit.principal(church, old.token) is None
    assert kit.principal(church, new.token) is not None
    kit.request_giver_link(church, email)
    kit.redeem(church, kit.outbox.last_token(), previous="garbage")  # ignored


def test_a_session_of_one_church_is_nothing_at_another(kit: Kit) -> None:
    church_a, church_b = kit.church(), kit.church()
    _, email = kit.add_giver(church_a)
    session = kit.giver_session(church_a, email)
    # Asked in church B's transaction.
    assert kit.principal(church_b, session.token) is None
    # Asked in A's transaction, but for B (an address naming B with A's cookie): refused.
    assert kit.principal(church_a, session.token, tenant=church_b.tenant_id) is None
    # Signing out at B does not touch it.
    with tenant_tx(kit.pool, church_b.tenant_id) as conn:
        kit.auth.sign_out(conn, session.token, at=kit.now())
    assert kit.principal(church_a, session.token) is not None


def test_a_giver_principal_holds_exactly_the_giver_role_and_is_never_stepped_up(
    kit: Kit,
) -> None:
    church = kit.church()
    giver_id, email = kit.add_giver(church)
    principal = kit.principal(church, kit.giver_session(church, email).token)
    assert principal == Principal(
        kind=PrincipalKind.GIVER,
        tenant_id=church.tenant_id,
        giver_id=giver_id,
        roles=frozenset({Role.GIVER}),
    )


def test_a_giver_who_is_disabled_loses_their_session_at_once(kit: Kit) -> None:
    church = kit.church()
    giver_id, email = kit.add_giver(church)
    session = kit.giver_session(church, email)
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        conn.execute("update givers set status = 'disabled' where id = %s", (giver_id,))
    assert kit.principal(church, session.token) is None


def test_roles_are_read_on_every_request(kit: Kit) -> None:
    church = kit.church()
    user = kit.signed_in_user(church, roles=("officer", "bookkeeper"))
    principal = kit.principal(church, user.session.token)
    assert principal is not None
    assert principal.roles == {Role.OFFICER, Role.BOOKKEEPER}
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        other = insert_user(conn, church.tenant_id, kit.clock)
        grant_role_row(conn, other, "officer", kit.clock)
        conn.execute(
            "select role_remove(%s, 'officer', 'system', 'tests', %s)", (user.user_id, kit.now())
        )
    principal = kit.principal(church, user.session.token)
    assert principal is not None
    assert principal.roles == {Role.BOOKKEEPER}


def test_sign_out_everywhere_ends_every_session_of_that_person_only(kit: Kit) -> None:
    church = kit.church()
    _giver_id, email = kit.add_giver(church)
    _, other_email = kit.add_giver(church)
    mine = [kit.giver_session(church, email) for _ in range(3)]
    theirs = kit.giver_session(church, other_email)
    principal = kit.principal(church, mine[0].token)
    assert principal is not None
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        assert kit.auth.sign_out_everywhere(conn, principal, at=kit.now()) == 3
        assert kit.auth.sign_out_everywhere(conn, principal, at=kit.now()) == 0
    assert all(kit.principal(church, s.token) is None for s in mine)
    assert kit.principal(church, theirs.token) is not None


def test_sign_out_everywhere_for_a_church_user(kit: Kit) -> None:
    church = kit.church()
    user = kit.signed_in_user(church)
    principal = kit.principal(church, user.session.token)
    assert principal is not None
    second = kit.user_link_session(church, user.email)  # not yet confirmed: still revoked
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        assert kit.auth.sign_out_everywhere(conn, principal, at=kit.now()) == 2
    assert kit.principal(church, user.session.token) is None
    assert not kit.confirm(church, second.token, kit.code(user.secret, offset=1))


def test_sign_out_everywhere_refuses_another_churchs_principal_and_non_people(
    kit: Kit,
) -> None:
    church_a, church_b = kit.church(), kit.church()
    _giver_id, email = kit.add_giver(church_a)
    session = kit.giver_session(church_a, email)
    principal = kit.principal(church_a, session.token)
    assert principal is not None
    with tenant_tx(kit.pool, church_b.tenant_id) as conn, pytest.raises(PermissionDenied):
        kit.auth.sign_out_everywhere(conn, principal, at=kit.now())
    system = Principal(kind=PrincipalKind.SYSTEM, tenant_id=church_a.tenant_id, label="scheduler")
    with tenant_tx(kit.pool, church_a.tenant_id) as conn, pytest.raises(InvalidInput):
        kit.auth.sign_out_everywhere(conn, system, at=kit.now())
    assert kit.principal(church_a, session.token) is not None


def test_a_disabled_user_loses_every_session_and_cannot_sign_in(kit: Kit) -> None:
    church = kit.church()
    user = kit.signed_in_user(church)
    kit.request_user_link(church, user.email)
    unused_link = kit.outbox.last_token()
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        assert kit.auth.disable_user(conn, user.user_id, at=kit.now()) == 1
    assert kit.principal(church, user.session.token) is None
    # The session itself is revoked, not merely refused while the user is disabled: it
    # stays dead if the user is made active again.
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        conn.execute("update users set status = 'active' where id = %s", (user.user_id,))
        assert conn.execute(
            "select count(*) from sessions where user_id = %s and revoked_at is null",
            (user.user_id,),
        ).fetchone() == (0,)
    assert kit.principal(church, user.session.token) is None
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        conn.execute("update users set status = 'disabled' where id = %s", (user.user_id,))
    with pytest.raises(NotFound):
        kit.redeem(church, unused_link)
    sent = len(kit.outbox.queued)
    kit.request_user_link(church, user.email)
    assert len(kit.outbox.queued) == sent
    with tenant_tx(kit.pool, church.tenant_id) as conn, pytest.raises(NotFound):
        kit.auth.disable_user(conn, kit.invite(kit.church())[0], at=kit.now())


def test_a_disabled_user_with_a_live_session_row_is_still_refused(kit: Kit) -> None:
    church = kit.church()
    user = kit.signed_in_user(church)
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        conn.execute("update users set status = 'disabled' where id = %s", (user.user_id,))
    assert kit.principal(church, user.session.token) is None
    assert not kit.confirm(church, user.session.token, kit.code(user.secret, offset=1))


def test_inviting_a_user_seals_their_identity_and_refuses_a_second_with_the_same_email(
    kit: Kit,
) -> None:
    church = kit.church()
    user_id, email = kit.invite(church)
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        row = conn.execute(
            "select status, identity_sealed, totp_secret_sealed, email_bidx_key_version"
            " from users where id = %s",
            (user_id,),
        ).fetchone()
        assert row is not None
        assert row[0] == "invited"
        assert email.encode() not in bytes(row[1])
        assert b"Test Officer" not in bytes(row[1])
        assert row[2] is None
        assert row[3] == 1
        with pytest.raises(Conflict):
            kit.auth.invite_user(
                conn, email=email.upper(), name="Test Officer 501", vault=kit.vault, at=kit.now()
            )
        for name in ("", "x" * 201, "Test\nOfficer"):
            with pytest.raises(InvalidInput):
                kit.auth.invite_user(
                    conn, email="officer777@example.test", name=name, vault=kit.vault,
                    at=kit.now(),
                )  # fmt: skip


def test_a_user_cannot_be_invited_before_the_church_has_an_index_key(kit: Kit) -> None:
    from tests.fixtures.factories import make_church

    church = make_church(kit.pool, kit.clock)
    with tenant_tx(kit.pool, church.tenant_id) as conn, pytest.raises(Conflict):
        kit.auth.invite_user(
            conn, email="officer778@example.test", name="Test Officer 778", vault=kit.vault,
            at=kit.now(),
        )  # fmt: skip


def test_old_links_and_finished_sessions_are_purged(kit: Kit) -> None:
    church = kit.church()
    _, email = kit.add_giver(church)
    ended = kit.giver_session(church, email)
    live = kit.giver_session(church, email)
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        kit.auth.sign_out(conn, ended.token, at=kit.now())
    kit.request_giver_link(church, email)  # an unused link
    kit.clock.advance(timedelta(days=1))
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        # Three used or expired links, and the session signed out a day ago.
        assert kit.auth.purge_expired(conn, at=kit.now()) == 4
        assert conn.execute("select count(*) from sessions").fetchone() == (1,)
    assert kit.principal(church, live.token) is not None
