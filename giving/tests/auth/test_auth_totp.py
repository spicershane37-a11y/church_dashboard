# SPDX-License-Identifier: AGPL-3.0-or-later
"""Church users: a link alone is never enough (S11); an authenticator code works once
(review H1); sensitive actions need a fresh code (S13)."""

from __future__ import annotations

import threading
from datetime import timedelta

import pytest

from giving.auth import repo, totp
from giving.contracts.auth import LOGIN_LINK_LIFETIME, STEP_UP_MAX_AGE, TOTP_STEP_SECONDS
from giving.contracts.authz import PrincipalKind, Role
from giving.contracts.email import RecipientKind, TemplateKind
from giving.contracts.ratelimit import RATE_LIMITS, LimitPurpose
from giving.contracts.states import SubjectKind
from giving.contracts.vault import Sealed, SealPurpose
from giving.core.errors import Conflict, InvalidInput, NotFound
from giving.db.tx import tenant_tx
from tests.auth.conftest import Kit, fake_open
from tests.auth.test_auth_links import _wait_until_blocked

STEP = timedelta(seconds=TOTP_STEP_SECONDS)


def test_a_link_alone_never_signs_a_church_user_in(kit: Kit) -> None:
    church = kit.church()
    user_id, email = kit.invite(church)
    kit.request_user_link(church, email)
    sent = kit.outbox.queued[-1]
    assert sent.kind is TemplateKind.USER_SIGN_IN_LINK
    assert sent.recipient.kind is RecipientKind.USER
    assert sent.recipient.user_id == user_id

    session = kit.redeem(church, kit.outbox.last_token())
    assert session.subject_kind is SubjectKind.USER
    assert kit.principal(church, session.token) is None
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        assert kit.auth.pending_user_for(conn, session.token, at=kit.now()) == user_id


def test_a_link_alone_is_not_enough_even_for_an_enrolled_active_user(kit: Kit) -> None:
    church = kit.church()
    user = kit.signed_in_user(church)  # active, with a working authenticator
    session = kit.user_link_session(church, user.email)
    assert kit.principal(church, session.token) is None
    assert kit.confirm(church, session.token, kit.code(user.secret, offset=1))
    assert kit.principal(church, session.token) is not None


def test_the_database_update_accepts_only_a_greater_step(kit: Kit) -> None:
    """The last line of the replay guard: even if a stale read let an old step through,
    the update that records it matches only a greater step (and the trigger refuses a
    lower one), so it reports False and the code is refused."""
    church = kit.church()
    user = kit.signed_in_user(church)
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        row = conn.execute(
            "select totp_last_step from users where id = %s", (user.user_id,)
        ).fetchone()
        assert row is not None
        last = int(row[0])
        assert not repo.advance_totp_step(conn, church.tenant_id, user.user_id, last, kit.now())
        assert not repo.advance_totp_step(conn, church.tenant_id, user.user_id, last - 1, kit.now())
        assert repo.advance_totp_step(conn, church.tenant_id, user.user_id, last + 1, kit.now())


def test_the_first_code_enrols_the_user_and_makes_the_session_usable(kit: Kit) -> None:
    church = kit.church()
    user_id, email = kit.invite(church)
    session = kit.user_link_session(church, email)
    # No authenticator yet: no code can work.
    assert not kit.confirm(church, session.token, "123456")
    secret = kit.enrol(church, user_id)
    assert not kit.confirm(church, session.token, _wrong(kit, secret))
    assert kit.confirm(church, session.token, kit.code(secret))

    principal = kit.principal(church, session.token)
    assert principal is not None
    assert principal.kind is PrincipalKind.USER
    assert principal.user_id == user_id
    assert principal.roles == frozenset()
    assert principal.stepped_up  # a code was just confirmed
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        row = conn.execute(
            "select status, totp_last_step, totp_secret_sealed from users where id = %s",
            (user_id,),
        ).fetchone()
        assert kit.auth.pending_user_for(conn, session.token, at=kit.now()) is None
    assert row is not None
    assert row[0] == "active"
    assert row[1] == totp.step_at(kit.now())
    assert secret.encode() not in bytes(row[2])


def test_the_secret_is_sealed_for_this_church_and_this_purpose_only(kit: Kit) -> None:
    church, other = kit.church(), kit.church()
    user_id, _ = kit.invite(church)
    secret = kit.enrol(church, user_id)
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        row = conn.execute(
            "select totp_secret_sealed from users where id = %s", (user_id,)
        ).fetchone()
        assert row is not None
        sealed = Sealed.decode(bytes(row[0]))
        opened = fake_open(
            sealed,
            tenant_id=church.tenant_id,
            purpose=SealPurpose.USER_TOTP_SEED,
            vault=kit.vault,
            conn=conn,
        )
        assert opened == secret.encode()
        for tenant, purpose in (
            (other.tenant_id, SealPurpose.USER_TOTP_SEED),
            (church.tenant_id, SealPurpose.USER_IDENTITY),
        ):
            with pytest.raises(InvalidInput):
                fake_open(sealed, tenant_id=tenant, purpose=purpose, vault=kit.vault, conn=conn)


def test_a_code_works_once(kit: Kit) -> None:
    church = kit.church()
    user = kit.signed_in_user(church)
    code = kit.code(user.secret)  # the code that just signed them in
    assert not kit.confirm(church, user.session.token, code, step_up=True)
    # The same code from another sign-in fails too: the step is the user's, not the session's.
    other = kit.user_link_session(church, user.email)
    assert not kit.confirm(church, other.token, code)
    # An earlier step's code, still inside the drift window, fails once a later one was used.
    assert not kit.confirm(church, other.token, kit.code(user.secret, offset=-1))
    # The next step's code works, once.
    later = kit.code(user.secret, offset=1)
    assert kit.confirm(church, other.token, later)
    assert not kit.confirm(church, user.session.token, later, step_up=True)


def test_a_code_from_just_before_or_after_is_accepted_and_none_further(kit: Kit) -> None:
    church = kit.church()
    user_id, email = kit.invite(church)
    session = kit.user_link_session(church, email)
    secret = kit.enrol(church, user_id)
    far = [kit.code(secret, offset=o) for o in (-2, 2)]
    near = {kit.code(secret, offset=o) for o in (-1, 0, 1)}
    for code in far:
        if code not in near:  # a one-in-a-million collision would be accepted, rightly
            assert not kit.confirm(church, session.token, code)
    assert kit.confirm(church, session.token, kit.code(secret, offset=-1))


def test_two_requests_with_the_same_code_at_once_succeed_only_once(kit: Kit) -> None:
    church = kit.church()
    user = kit.signed_in_user(church)
    second_session = kit.user_link_session(church, user.email)
    code = kit.code(user.secret, offset=1)
    outcome: list[bool] = []

    def second() -> None:
        outcome.append(kit.confirm(church, second_session.token, code))

    with tenant_tx(kit.pool, church.tenant_id) as conn:
        assert kit.auth.confirm_totp(
            conn, user.session.token, code, vault=kit.vault, at=kit.now(), step_up=True
        )
        thread = threading.Thread(target=second)
        thread.start()
        _wait_until_blocked(kit)
    thread.join(timeout=10)
    assert outcome == [False]


def test_a_code_must_come_soon_after_the_link(kit: Kit) -> None:
    church = kit.church()
    user = kit.signed_in_user(church)
    session = kit.user_link_session(church, user.email)
    kit.clock.advance(LOGIN_LINK_LIFETIME)
    assert not kit.confirm(church, session.token, kit.code(user.secret))
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        assert kit.auth.pending_user_for(conn, session.token, at=kit.now()) is None


def test_codes_are_rate_limited_per_user_even_when_right(kit: Kit) -> None:
    church = kit.church()
    user = kit.signed_in_user(church)  # one try used
    limit = RATE_LIMITS[LimitPurpose.TOTP_PER_USER]
    for _ in range(limit.max_hits - 1):
        assert not kit.confirm(church, user.session.token, _wrong(kit, user.secret, offset=1))
    right = kit.code(user.secret, offset=1)
    assert not kit.confirm(church, user.session.token, right, step_up=True)
    kit.clock.advance(limit.window)
    assert kit.confirm(church, user.session.token, kit.code(user.secret), step_up=True)


def test_step_up_lasts_its_time_and_a_new_code_renews_it(kit: Kit) -> None:
    church = kit.church()
    user = kit.signed_in_user(church)
    token = user.session.token
    kit.clock.advance(STEP_UP_MAX_AGE - timedelta(seconds=1))
    principal = kit.principal(church, token)
    assert principal is not None
    assert principal.stepped_up
    kit.clock.advance(timedelta(seconds=1))
    principal = kit.principal(church, token)
    assert principal is not None
    assert not principal.stepped_up

    # A code checked without step_up proves the person is there but does not renew it.
    assert kit.confirm(church, token, kit.code(user.secret))
    principal = kit.principal(church, token)
    assert principal is not None
    assert not principal.stepped_up

    kit.clock.advance(STEP)
    assert kit.confirm(church, token, kit.code(user.secret), step_up=True)
    principal = kit.principal(church, token)
    assert principal is not None
    assert principal.stepped_up
    assert principal.roles == {Role.OFFICER}


def test_a_giver_session_takes_no_code(kit: Kit) -> None:
    church = kit.church()
    _, email = kit.add_giver(church)
    session = kit.giver_session(church, email)
    assert not kit.confirm(church, session.token, "123456", step_up=True)
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        assert kit.auth.pending_user_for(conn, session.token, at=kit.now()) is None
        assert kit.auth.pending_user_for(conn, "nope", at=kit.now()) is None


@pytest.mark.parametrize("token", ["", "nope", "a" * 43])
def test_a_code_on_no_session_is_refused(kit: Kit, token: str) -> None:
    church = kit.church()
    assert not kit.confirm(church, token, "123456")


def test_a_code_on_an_idle_session_is_refused(kit: Kit) -> None:
    from giving.contracts.auth import SESSION_IDLE_LIMIT

    church = kit.church()
    user = kit.signed_in_user(church)
    kit.clock.advance(SESSION_IDLE_LIMIT)
    assert not kit.confirm(church, user.session.token, kit.code(user.secret), step_up=True)


def test_a_working_authenticator_cannot_be_replaced_through_enrolment(kit: Kit) -> None:
    church = kit.church()
    user = kit.signed_in_user(church)
    with tenant_tx(kit.pool, church.tenant_id) as conn, pytest.raises(Conflict):
        kit.auth.enrol_totp(conn, user.user_id, vault=kit.vault, at=kit.now())
    with tenant_tx(kit.pool, church.tenant_id) as conn, pytest.raises(NotFound):
        kit.auth.enrol_totp(conn, kit.invite(kit.church())[0], vault=kit.vault, at=kit.now())


def test_enrolling_again_before_the_first_code_replaces_the_secret(kit: Kit) -> None:
    church = kit.church()
    user_id, email = kit.invite(church)
    session = kit.user_link_session(church, email)
    first = kit.enrol(church, user_id)
    second = kit.enrol(church, user_id)
    assert first != second
    if kit.code(first) != kit.code(second):
        assert not kit.confirm(church, session.token, kit.code(first))
    assert kit.confirm(church, session.token, kit.code(second))


def test_the_provisioning_address_names_the_church(kit: Kit) -> None:
    church = kit.church()
    user_id, _ = kit.invite(church)
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        uri = kit.auth.enrol_totp(conn, user_id, vault=kit.vault, at=kit.now())
    assert f"Giving:{church.slug}?" in uri


def _wrong(kit: Kit, secret: str, *, offset: int = 0) -> str:
    """A six-digit code that is none of the accepted ones."""
    accepted = {kit.code(secret, offset=o) for o in (-1, 0, 1)}
    right = kit.code(secret, offset=offset)
    candidate = f"{(int(right) + 1) % 1_000_000:06d}"
    while candidate in accepted:
        candidate = f"{(int(candidate) + 1) % 1_000_000:06d}"
    return candidate
