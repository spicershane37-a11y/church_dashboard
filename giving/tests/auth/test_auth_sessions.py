# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sessions: hashed at rest, expiring, idle-limited for church users, revocable, rotated at
sign-in, kept to their church, roles read on every request, sign-out everywhere."""

from __future__ import annotations

from datetime import timedelta

import psycopg
import pytest

from giving.auth import repo
from giving.auth.tokens import new_token, token_mac
from giving.contracts.auth import (
    GIVER_SESSION_LIFETIME,
    SESSION_IDLE_LIMIT,
    USER_SESSION_LIFETIME,
)
from giving.contracts.authz import Principal, PrincipalKind, Role
from giving.contracts.ratelimit import LimitPurpose
from giving.contracts.states import SubjectKind
from giving.core.errors import Conflict, InvalidInput, NotFound, PermissionDenied
from giving.db.tx import tenant_tx
from tests.auth.conftest import Kit
from tests.fixtures.factories import grant_role_row, make_church


def test_only_the_hash_of_a_session_token_is_stored(kit: Kit) -> None:
    church = kit.church()
    _, email = kit.add_giver(church)
    session = kit.giver_session(church, email)
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        rows = conn.execute("select * from sessions").fetchall()
    assert len(rows) == 1
    flat = b"".join(v if isinstance(v, bytes) else str(v).encode() for v in rows[0])
    assert token_mac(kit.vault, session.token) in flat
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
    new = kit.redeem(church, kit.last_token(), previous=old.token)
    assert new.token != old.token
    assert new.session_id != old.session_id
    assert kit.principal(church, old.token) is None
    assert kit.principal(church, new.token) is not None
    kit.request_giver_link(church, email)
    kit.redeem(church, kit.last_token(), previous="garbage")  # ignored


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
    session = kit.giver_session(church, email)
    principal = kit.principal(church, session.token)
    assert principal == Principal(
        kind=PrincipalKind.GIVER,
        tenant_id=church.tenant_id,
        giver_id=giver_id,
        roles=frozenset({Role.GIVER}),
        session_id=session.session_id,  # the integrity round: the session it was found in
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
        # (Removing the role, not the officer: a second officer would wait a day, fix A.)
        # Through the program (fix-integrity-2): a role removed by calling the database
        # function directly is a change the church's manifest did not sign, and refused.
        kit.stack.roles.remove_role(
            conn, user.user_id, Role.BOOKKEEPER,
            by=Principal(kind=PrincipalKind.OPERATOR, tenant_id=church.tenant_id, label="operator"),
            at=kit.now(),
        )  # fmt: skip
    principal = kit.principal(church, user.session.token)
    assert principal is not None
    assert principal.roles == {Role.OFFICER}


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
    assert kit.confirm(church, second.token, kit.code(user.secret, offset=1)) is None


def test_sign_out_everywhere_also_ends_unused_links(kit: Kit) -> None:
    """Review auth L1: after a suspected compromise, a link already sent stops working."""
    church = kit.church()
    _, email = kit.add_giver(church)
    _, other_email = kit.add_giver(church)
    session = kit.giver_session(church, email)
    kit.request_giver_link(church, email)
    unused = kit.last_token()
    kit.request_giver_link(church, other_email)
    theirs = kit.last_token()
    principal = kit.principal(church, session.token)
    assert principal is not None
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        kit.auth.sign_out_everywhere(conn, principal, at=kit.now())
    with pytest.raises(NotFound):
        kit.redeem(church, unused)
    kit.redeem(church, theirs)  # another giver's link is untouched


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


def test_a_disabled_user_loses_every_session_and_link_and_cannot_sign_in(kit: Kit) -> None:
    church = kit.church()
    user = kit.signed_in_user(church, roles=("bookkeeper",))  # an officer leaves by a change
    kit.request_user_link(church, user.email)
    unused_link = kit.last_token()
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        kit.auth.disable_user(conn, user.user_id, at=kit.now())
    assert kit.principal(church, user.session.token) is None
    # The session and the link are revoked, not merely refused while the user is disabled.
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        assert conn.execute(
            "select count(*) from sessions where user_id = %s and revoked_at is null",
            (user.user_id,),
        ).fetchone() == (0,)
        assert conn.execute(
            "select count(*) from login_tokens where user_id = %s and used_at is null",
            (user.user_id,),
        ).fetchone() == (0,)
    with pytest.raises(NotFound):
        kit.redeem(church, unused_link, expect=SubjectKind.USER)
    # A disabled user is never brought back (lead decision; migration 0003).
    with (
        pytest.raises(psycopg.errors.RaiseException, match="never brought back"),
        tenant_tx(kit.pool, church.tenant_id) as conn,
    ):
        conn.execute("update users set status = 'active' where id = %s", (user.user_id,))
    sent = len(kit.sent)
    kit.request_user_link(church, user.email)
    assert len(kit.sent) == sent
    with tenant_tx(kit.pool, church.tenant_id) as conn, pytest.raises(NotFound):
        kit.auth.disable_user(conn, kit.invite(kit.church())[0], at=kit.now())


def test_inviting_a_disabled_users_address_again_makes_a_fresh_account(kit: Kit) -> None:
    """Lead decision: a disabled user is never brought back; a new invitation creates a new
    account (new id, no roles, its own sign-in), and the old one stays disabled."""
    church = kit.church()
    user = kit.signed_in_user(church, roles=("bookkeeper",))  # an officer leaves by a change
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        kit.auth.disable_user(conn, user.user_id, at=kit.now())
    fresh, _ = kit.invite(church, email=user.email)
    assert fresh != user.user_id
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        rows = dict(conn.execute("select id, status from users where id in (%s, %s)",
                                 (user.user_id, fresh)).fetchall())  # fmt: skip
        held = conn.execute("select count(*) from user_roles where user_id = %s", (fresh,))
        assert held.fetchone() == (0,)
    assert rows == {user.user_id: "disabled", fresh: "invited"}
    pending = kit.user_link_session(church, user.email)  # the link names the fresh account
    secret = kit.enrol(church, pending.token)
    assert kit.confirm(church, pending.token, kit.code(secret)) is not None
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        statuses = dict(conn.execute("select id, status from users where id in (%s, %s)",
                                     (user.user_id, fresh)).fetchall())  # fmt: skip
    assert statuses == {user.user_id: "disabled", fresh: "active"}
    with tenant_tx(kit.pool, church.tenant_id) as conn, pytest.raises(Conflict):
        kit.auth.invite_user(
            conn, email=user.email, name="Test Officer 501", vault=kit.vault, at=kit.now()
        )  # the address is in use again, by the fresh account


def test_a_disabled_user_with_a_live_session_row_is_still_refused(kit: Kit) -> None:
    church = kit.church()
    user = kit.signed_in_user(church, roles=("bookkeeper",))  # an officer leaves by a change
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        conn.execute("update users set status = 'disabled' where id = %s", (user.user_id,))
    assert kit.principal(church, user.session.token) is None
    assert kit.confirm(church, user.session.token, kit.code(user.secret, offset=1)) is None


def test_only_an_active_user_is_a_principal(kit: Kit) -> None:
    """Review auth R12: a confirmed session of a user who is not ``active`` (here put back
    to ``invited`` behind the package's back) gives no principal."""
    church = kit.church()
    user = kit.signed_in_user(church)
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        conn.execute("update users set status = 'invited' where id = %s", (user.user_id,))
    assert kit.principal(church, user.session.token) is None


def test_a_session_is_nothing_before_it_was_made(kit: Kit) -> None:
    """Review auth R9: ``created_at <= at`` in the session look-up."""
    church = kit.church()
    _, email = kit.add_giver(church)
    session = kit.giver_session(church, email)
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        earlier = kit.now() - timedelta(seconds=1)
        assert kit.auth.principal_for(conn, church.tenant_id, session.token, at=earlier) is None
    assert kit.principal(church, session.token) is not None


def test_a_role_counts_only_from_when_it_takes_effect(kit: Kit) -> None:
    """Decision 16: a steward grant waits a day before ``principal_for`` shows it."""
    church = kit.church()
    officer = kit.signed_in_user(church)
    kit.clock.advance(timedelta(days=8))  # fix A: a steward's granter is an officer of a week
    user = kit.signed_in_user(church, roles=("bookkeeper",))
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        grant_role_row(
            conn,
            user.user_id,
            "steward",
            kit.clock,
            by=officer.user_id,
            effective_now=False,
            vault=kit.vault,
        )
    principal = kit.principal(church, user.session.token)
    assert principal is not None
    assert principal.roles == {Role.BOOKKEEPER}
    kit.clock.advance(timedelta(days=1))
    fresh = kit.user_link_session(church, user.email)
    confirmed = kit.confirm(church, fresh.token, kit.code(user.secret))
    assert confirmed is not None
    principal = kit.principal(church, confirmed.token)
    assert principal is not None
    assert principal.roles == {Role.BOOKKEEPER, Role.STEWARD}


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
    church = make_church(kit.pool, kit.clock)
    with tenant_tx(kit.pool, church.tenant_id) as conn, pytest.raises(NotFound):
        kit.auth.invite_user(
            conn, email="officer778@example.test", name="Test Officer 778", vault=kit.vault,
            at=kit.now(),
        )  # fmt: skip


def test_old_links_sessions_requests_and_buckets_are_purged(kit: Kit) -> None:
    """Review auth L2: buckets keyed on values an attacker chose are cleared too."""
    church = kit.church()
    _, email = kit.add_giver(church)
    ended = kit.giver_session(church, email)
    live = kit.giver_session(church, email)
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        kit.auth.sign_out(conn, ended.token, at=kit.now())
    kit.request_giver_link(church, email)  # an unused link
    kit.ask(church, "giver9600@example.test", SubjectKind.GIVER)  # queued, never processed
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        for n in range(3):
            kit.stack.limiter.hit(
                conn, LimitPurpose.SIGN_IN_ATTEMPT_PER_ADDRESS, f"198.51.100.{n}",
                now=kit.now(), vault=kit.vault,
            )  # fmt: skip
        buckets = conn.execute("select count(*) from rate_buckets").fetchone()
    # 3 attempts, the giver's email, the other email and the one address.
    assert buckets == (6,)
    kit.clock.advance(timedelta(hours=1, minutes=59))
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        # Three used or expired links; nothing else is old enough yet.
        assert kit.auth.purge_expired(conn, at=kit.now()) == 3
    kit.clock.advance(timedelta(days=1))
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        # The session signed out a day ago, the four requests and the six buckets.
        assert kit.auth.purge_expired(conn, at=kit.now()) == 1 + 4 + 6
        assert conn.execute("select count(*) from sessions").fetchone() == (1,)
        assert conn.execute("select count(*) from sign_in_requests").fetchone() == (0,)
        assert conn.execute("select count(*) from rate_buckets").fetchone() == (0,)
        assert repo.live_session(
            conn, church.tenant_id, token_mac(kit.vault, live.token), kit.now()
        )
