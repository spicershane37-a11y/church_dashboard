# SPDX-License-Identifier: AGPL-3.0-or-later
"""Church users: a link alone is never enough (S11); an authenticator code works once
(review H1); the session is replaced when a code is confirmed (decision 20); sensitive
actions need a fresh step-up code (S13, review M6); wrong codes lock the user (decision 21)."""

from __future__ import annotations

import threading
from datetime import timedelta

import pytest

from giving.auth import repo, totp
from giving.auth.tokens import token_mac
from giving.contracts.auth import (
    LOGIN_LINK_LIFETIME,
    SESSION_IDLE_LIMIT,
    SIGN_IN_CODE_STEP_UP,
    STEP_UP_MAX_AGE,
    TOTP_FAILURES_BEFORE_LOCK,
    TOTP_LOCKOUT,
    TOTP_STEP_SECONDS,
)
from giving.contracts.authz import PrincipalKind, Role
from giving.contracts.ratelimit import RATE_LIMITS, LimitPurpose
from giving.contracts.states import SubjectKind
from giving.contracts.vault import Sealed, SealPurpose, place
from giving.core.errors import Conflict, InvalidInput, NotFound
from giving.db.tx import tenant_tx
from giving.vault import open_sealed
from tests.auth.conftest import Kit
from tests.auth.test_auth_links import wait_until_blocked

STEP = timedelta(seconds=TOTP_STEP_SECONDS)


def test_a_link_alone_never_signs_a_church_user_in(kit: Kit) -> None:
    church = kit.church()
    user_id, email = kit.invite(church)
    kit.request_user_link(church, email)
    sent = kit.sent[-1]
    assert sent.kind == "user_sign_in_link"
    assert sent.address == email

    session = kit.redeem(church, kit.last_token(), expect=SubjectKind.USER)
    assert session.subject_kind is SubjectKind.USER
    assert kit.principal(church, session.token) is None
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        assert kit.auth.pending_user_for(conn, session.token, at=kit.now()) == user_id


def test_a_link_alone_is_not_enough_even_for_an_enrolled_active_user(kit: Kit) -> None:
    church = kit.church()
    user = kit.signed_in_user(church)  # active, with a working authenticator
    pending = kit.user_link_session(church, user.email)
    assert kit.principal(church, pending.token) is None
    confirmed = kit.confirm(church, pending.token, kit.code(user.secret, offset=1))
    assert confirmed is not None
    assert kit.principal(church, confirmed.token) is not None


def test_confirming_a_code_replaces_the_session_token(kit: Kit) -> None:
    """Decision 20, review auth M2: the token issued at the link (which an attacker may have
    planted) never becomes a signed-in session; the new one keeps the old one's end."""
    church = kit.church()
    user_id, email = kit.invite(church)
    pending = kit.user_link_session(church, email)
    secret = kit.enrol(church, pending.token)
    kit.clock.advance(timedelta(minutes=1))
    confirmed = kit.confirm(church, pending.token, kit.code(secret))
    assert confirmed is not None
    assert confirmed.token != pending.token
    assert confirmed.session_id != pending.session_id
    assert confirmed.subject_kind is SubjectKind.USER
    assert confirmed.expires_at == pending.expires_at
    assert kit.principal(church, pending.token) is None
    principal = kit.principal(church, confirmed.token)
    assert principal is not None
    assert principal.user_id == user_id
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        old = conn.execute(
            "select revoked_at, code_confirmed_at from sessions where id = %s",
            (pending.session_id,),
        ).fetchone()
        new = conn.execute(
            "select token_hash, code_confirmed_at, stepped_up_at, created_at from sessions"
            " where id = %s",
            (confirmed.session_id,),
        ).fetchone()
    assert old == (kit.now(), None)
    assert new is not None
    assert bytes(new[0]) == token_mac(kit.vault, confirmed.token)
    # The sign-in code counts as a fresh code for one minute only (fix A item 9).
    assert new[1:] == (kit.now(), kit.now() - STEP_UP_MAX_AGE + SIGN_IN_CODE_STEP_UP, kit.now())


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


def test_the_step_update_refuses_a_disabled_user(kit: Kit) -> None:
    """Review auth R4: if ``disable_user`` commits while a code is being checked, the step
    update finds the user disabled and the code is refused."""
    church = kit.church()
    user = kit.signed_in_user(church, roles=("bookkeeper",))  # an officer leaves by a change
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        kit.auth.disable_user(conn, user.user_id, at=kit.now())
        step = totp.step_at(kit.now()) + 1
        assert not repo.advance_totp_step(conn, church.tenant_id, user.user_id, step, kit.now())


def test_the_first_code_enrols_the_user_and_makes_the_session_usable(kit: Kit) -> None:
    church = kit.church()
    user_id, email = kit.invite(church)
    pending = kit.user_link_session(church, email)
    # No authenticator yet: no code can work.
    assert kit.confirm(church, pending.token, "123456") is None
    secret = kit.enrol(church, pending.token)
    assert kit.confirm(church, pending.token, _wrong(kit, secret)) is None
    confirmed = kit.confirm(church, pending.token, kit.code(secret))
    assert confirmed is not None

    principal = kit.principal(church, confirmed.token)
    assert principal is not None
    assert principal.kind is PrincipalKind.USER
    assert principal.user_id == user_id
    assert principal.roles == frozenset()
    assert principal.stepped_up  # the sign-in code counts for one minute (fix A item 9)
    kit.clock.advance(SIGN_IN_CODE_STEP_UP)
    later = kit.principal(church, confirmed.token)
    assert later is not None
    assert not later.stepped_up  # and no longer: it is not a step-up (review M6)
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        row = conn.execute(
            "select status, totp_last_step, totp_secret_sealed from users where id = %s",
            (user_id,),
        ).fetchone()
        assert kit.auth.pending_user_for(conn, pending.token, at=kit.now()) is None
        assert kit.auth.pending_user_for(conn, confirmed.token, at=kit.now()) is None
    assert row is not None
    assert row[0] == "active"
    assert row[1] == totp.step_at(kit.now() - SIGN_IN_CODE_STEP_UP)  # the step given above
    assert secret.encode() not in bytes(row[2])
    assert ("sign_in.code_confirmed", str(user_id), {}) in kit.audit_actions(church)


def test_the_secret_is_sealed_for_this_church_and_this_purpose_only(kit: Kit) -> None:
    church, other = kit.church(), kit.church()
    user_id, email = kit.invite(church)
    secret = kit.enrol(church, kit.user_link_session(church, email).token)
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        row = conn.execute(
            "select totp_secret_sealed from users where id = %s", (user_id,)
        ).fetchone()
        assert row is not None
        sealed = Sealed.decode(bytes(row[0]))
        opened = open_sealed(
            sealed,
            tenant_id=church.tenant_id,
            purpose=SealPurpose.USER_TOTP_SEED,
            vault=kit.vault,
            conn=conn,
            bind=place(SealPurpose.USER_TOTP_SEED, user_id),
        )
        assert opened == secret.encode()
        with pytest.raises(InvalidInput):
            open_sealed(
                sealed,
                tenant_id=church.tenant_id,
                purpose=SealPurpose.USER_IDENTITY,
                vault=kit.vault,
                conn=conn,
                bind=place(SealPurpose.USER_TOTP_SEED, user_id),
            )
        with pytest.raises(InvalidInput):  # the same value, said to be in another row
            open_sealed(
                sealed,
                tenant_id=church.tenant_id,
                purpose=SealPurpose.USER_TOTP_SEED,
                vault=kit.vault,
                conn=conn,
                bind=place(SealPurpose.USER_TOTP_SEED, kit.invite(church)[0]),
            )
    with tenant_tx(kit.pool, other.tenant_id) as conn, pytest.raises((InvalidInput, NotFound)):
        open_sealed(
            sealed,
            tenant_id=other.tenant_id,
            purpose=SealPurpose.USER_TOTP_SEED,
            vault=kit.vault,
            conn=conn,
            bind=place(SealPurpose.USER_TOTP_SEED, user_id),
        )


def test_a_code_works_once(kit: Kit) -> None:
    church = kit.church()
    user = kit.signed_in_user(church)
    code = kit.code(user.secret)  # the code that just signed them in
    assert kit.confirm(church, user.session.token, code, step_up=True) is None
    with tenant_tx(kit.pool, church.tenant_id) as conn:  # a replay counts as a wrong code
        failures = conn.execute(
            "select totp_failures from users where id = %s", (user.user_id,)
        ).fetchone()
    assert failures == (1,)
    # The same code from another sign-in fails too: the step is the user's, not the session's.
    other = kit.user_link_session(church, user.email)
    assert kit.confirm(church, other.token, code) is None
    # An earlier step's code, still inside the drift window, fails once a later one was used.
    assert kit.confirm(church, other.token, kit.code(user.secret, offset=-1)) is None
    # The next step's code works, once.
    later = kit.code(user.secret, offset=1)
    assert kit.confirm(church, other.token, later) is not None
    assert kit.confirm(church, user.session.token, later, step_up=True) is None


def test_a_code_from_just_before_or_after_is_accepted_and_none_further(kit: Kit) -> None:
    church = kit.church()
    _, email = kit.invite(church)
    pending = kit.user_link_session(church, email)
    secret = kit.enrol(church, pending.token)
    far = [kit.code(secret, offset=o) for o in (-2, 2)]
    near = {kit.code(secret, offset=o) for o in (-1, 0, 1)}
    for code in far:
        if code not in near:  # a one-in-a-million collision would be accepted, rightly
            assert kit.confirm(church, pending.token, code) is None
    assert kit.confirm(church, pending.token, kit.code(secret, offset=-1)) is not None


def test_two_requests_with_the_same_code_at_once_succeed_only_once(kit: Kit) -> None:
    church = kit.church()
    user = kit.signed_in_user(church)
    second_session = kit.user_link_session(church, user.email)
    code = kit.code(user.secret, offset=1)
    outcome: list[object] = []

    def second() -> None:
        outcome.append(kit.confirm(church, second_session.token, code))

    with tenant_tx(kit.pool, church.tenant_id) as conn:
        assert kit.auth.confirm_totp(
            conn, user.session.token, code, vault=kit.vault, at=kit.now(), step_up=True
        )
        thread = threading.Thread(target=second)
        thread.start()
        wait_until_blocked(kit)
    thread.join(timeout=10)
    assert outcome == [None]
    with tenant_tx(kit.pool, church.tenant_id) as conn:  # the loser counts as a wrong code
        failures = conn.execute(
            "select totp_failures from users where id = %s", (user.user_id,)
        ).fetchone()
    assert failures == (1,)


def test_one_session_confirmed_twice_at_once_is_replaced_once(kit: Kit) -> None:
    """Two right codes (consecutive steps) submitted on one session at the same moment: the
    second waits for the first, which has replaced the session, so it gets nothing; only
    one new token exists."""
    church = kit.church()
    user = kit.signed_in_user(church)
    pending = kit.user_link_session(church, user.email)
    outcome: list[object] = []

    def second() -> None:
        outcome.append(kit.confirm(church, pending.token, kit.code(user.secret, offset=1)))

    with tenant_tx(kit.pool, church.tenant_id) as conn:
        first = kit.auth.confirm_totp(
            conn, pending.token, kit.code(user.secret, offset=0), vault=kit.vault, at=kit.now()
        )
        assert first is None  # the step was used by the sign-in: a replay
        first = kit.auth.confirm_totp(
            conn, pending.token, kit.code(user.secret, offset=-1), vault=kit.vault, at=kit.now()
        )
        assert first is None
    kit.clock.advance(STEP)
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        first = kit.auth.confirm_totp(
            conn, pending.token, kit.code(user.secret), vault=kit.vault, at=kit.now()
        )
        assert first is not None
        thread = threading.Thread(target=second)
        thread.start()
        wait_until_blocked(kit)
    thread.join(timeout=10)
    assert outcome == [None]
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        made = conn.execute(
            "select count(*) from sessions where user_id = %s and revoked_at is null",
            (user.user_id,),
        ).fetchone()
    assert made == (2,)  # the first sign-in's and the one replacement


def test_a_link_of_a_user_disabled_since_it_was_sent_signs_nobody_in(kit: Kit) -> None:
    church = kit.church()
    _, email = kit.invite(church)
    kit.request_user_link(church, email)
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        conn.execute("update users set status = 'disabled' where email_bidx is not null")
    with pytest.raises(NotFound):
        kit.redeem(church, kit.last_token(), expect=SubjectKind.USER)


def test_a_code_must_come_soon_after_the_link(kit: Kit) -> None:
    church = kit.church()
    user = kit.signed_in_user(church)
    pending = kit.user_link_session(church, user.email)
    kit.clock.advance(LOGIN_LINK_LIFETIME)
    assert kit.confirm(church, pending.token, kit.code(user.secret)) is None
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        assert kit.auth.pending_user_for(conn, pending.token, at=kit.now()) is None


def test_wrong_codes_are_rate_limited_per_user_across_sessions_and_right_ones_are_not(
    kit: Kit,
) -> None:
    """Review auth M4/R6: the limit is the user's, not the session's. The tries are spread
    over several sign-in sessions, so a limit kept per session would let the right code in.
    Hardening fix A item 9 (review R3 F13): only wrong codes count, so a right code in
    between neither uses up the limit nor is refused, and an officer doing several sensitive
    things in a row is not locked out of them."""
    church = kit.church()
    user = kit.signed_in_user(church)  # a right code: not counted
    first = kit.user_link_session(church, user.email)
    second = kit.user_link_session(church, user.email)
    limit = RATE_LIMITS[LimitPurpose.TOTP_PER_USER]
    tries = [first, second]
    for n in range(limit.max_hits - 1):
        wrong = _wrong(kit, user.secret, offset=1)
        assert kit.confirm(church, tries[n % 2].token, wrong) is None
    # Right codes (each step once: three step-ups in a row) go through and are not counted.
    token = user.session.token
    for _ in range(3):
        kit.clock.advance(STEP)
        stepped = kit.confirm(church, token, kit.code(user.secret), step_up=True)
        assert stepped is not None
        token = stepped.token
    # One more wrong code fills the limit: then even the right code is refused.
    assert kit.confirm(church, second.token, _wrong(kit, user.secret, offset=1)) is None
    kit.clock.advance(STEP)
    assert kit.confirm(church, token, kit.code(user.secret), step_up=True) is None
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        row = conn.execute(
            "select totp_locked_until from users where id = %s", (user.user_id,)
        ).fetchone()
    assert row == (None,)  # the limit refused it, not the lock
    kit.clock.advance(limit.window)
    fresh = kit.user_link_session(church, user.email)
    assert kit.confirm(church, fresh.token, kit.code(user.secret)) is not None


def test_five_wrong_codes_in_a_row_lock_the_user_and_tell_the_officers(kit: Kit) -> None:
    """Decision 21, review auth M1. The wrong codes come just before the rate limit's window
    turns, so the codes after it are refused by the lock alone."""
    church = kit.church()
    officer = kit.signed_in_user(church)  # an officer to be told
    user = kit.signed_in_user(church, roles=("bookkeeper",))
    limit = RATE_LIMITS[LimitPurpose.TOTP_PER_USER]
    kit.clock.set(kit.now() + 2 * limit.window - timedelta(seconds=10))
    pending = kit.user_link_session(church, user.email)
    for _ in range(TOTP_FAILURES_BEFORE_LOCK):
        assert kit.confirm(church, pending.token, _wrong(kit, user.secret, offset=1)) is None
    locked_at = kit.now()

    entries = [e for e in kit.audit_actions(church) if e[1] == str(user.user_id)]
    refused = [e[2] for e in entries if e[0] == "sign_in.code_refused"]
    assert refused == [{"failures": n} for n in range(1, TOTP_FAILURES_BEFORE_LOCK + 1)]
    until = (locked_at + TOTP_LOCKOUT).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    assert ("sign_in.locked", str(user.user_id), {"failures": 5, "until": until}) in entries
    day = locked_at.date().isoformat()
    assert kit.alerts(church) == [
        f"officer_alert:sign_in_locked:{user.user_id}:{day}:{officer.user_id}"
    ]
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        row = conn.execute(
            "select totp_failures, totp_locked_until from users where id = %s", (user.user_id,)
        ).fetchone()
    assert row == (0, locked_at + TOTP_LOCKOUT)

    # Still locked one second before the end (a new rate-limit window); then the right
    # code works.
    kit.clock.set(locked_at + TOTP_LOCKOUT - timedelta(seconds=1))
    pending = kit.user_link_session(church, user.email)
    assert kit.confirm(church, pending.token, kit.code(user.secret)) is None
    kit.clock.advance(timedelta(seconds=1))
    assert kit.confirm(church, pending.token, kit.code(user.secret)) is not None


def test_a_right_code_starts_the_count_again(kit: Kit) -> None:
    church = kit.church()
    user = kit.signed_in_user(church)
    limit = RATE_LIMITS[LimitPurpose.TOTP_PER_USER]
    pending = kit.user_link_session(church, user.email)
    for _ in range(TOTP_FAILURES_BEFORE_LOCK - 1):
        assert kit.confirm(church, pending.token, _wrong(kit, user.secret, offset=1)) is None
    kit.clock.advance(limit.window)
    pending = kit.user_link_session(church, user.email)
    assert kit.confirm(church, pending.token, kit.code(user.secret)) is not None
    pending = kit.user_link_session(church, user.email)
    assert kit.confirm(church, pending.token, _wrong(kit, user.secret, offset=1)) is None
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        row = conn.execute(
            "select totp_failures, totp_locked_until from users where id = %s", (user.user_id,)
        ).fetchone()
    assert row == (1, None)


def test_only_one_of_two_requests_reaching_the_limit_locks(kit: Kit) -> None:
    church = kit.church()
    user = kit.signed_in_user(church)
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        conn.execute("update users set totp_failures = 5 where id = %s", (user.user_id,))
        until = kit.now() + TOTP_LOCKOUT
        args = {"threshold": TOTP_FAILURES_BEFORE_LOCK, "until": until, "at": kit.now()}
        assert repo.lock_user(conn, church.tenant_id, user.user_id, **args)  # type: ignore[arg-type]
        assert not repo.lock_user(conn, church.tenant_id, user.user_id, **args)  # type: ignore[arg-type]


def test_step_up_needs_its_own_code_and_lasts_its_time(kit: Kit) -> None:
    """Review auth M6: the sign-in code steps up only for ``SIGN_IN_CODE_STEP_UP`` (one
    minute, hardening fix A item 9: the same code cannot be given twice, so a step-up asked
    for straight after signing in was a trap); ``step_up=True`` does, for
    ``STEP_UP_MAX_AGE``, and replaces the token too."""
    church = kit.church()
    user = kit.signed_in_user(church)
    principal = kit.principal(church, user.session.token)
    assert principal is not None
    assert principal.stepped_up  # just signed in with a code
    kit.clock.advance(SIGN_IN_CODE_STEP_UP)
    principal = kit.principal(church, user.session.token)
    assert principal is not None
    assert not principal.stepped_up

    kit.clock.advance(STEP)
    stepped = kit.confirm(church, user.session.token, kit.code(user.secret), step_up=True)
    assert stepped is not None
    assert stepped.token != user.session.token
    assert kit.principal(church, user.session.token) is None
    kit.clock.advance(STEP_UP_MAX_AGE - timedelta(seconds=1))
    principal = kit.principal(church, stepped.token)
    assert principal is not None
    assert principal.stepped_up
    assert principal.roles == {Role.OFFICER}
    kit.clock.advance(timedelta(seconds=1))
    principal = kit.principal(church, stepped.token)
    assert principal is not None
    assert not principal.stepped_up

    # A code checked without step_up proves the person is there; it neither renews the
    # step-up nor takes away one still running.
    kit.clock.advance(STEP)
    again = kit.confirm(church, stepped.token, kit.code(user.secret), step_up=True)
    assert again is not None
    kit.clock.advance(STEP)
    plain = kit.confirm(church, again.token, kit.code(user.secret))
    assert plain is not None
    principal = kit.principal(church, plain.token)
    assert principal is not None
    assert principal.stepped_up
    kit.clock.advance(STEP_UP_MAX_AGE - STEP)
    principal = kit.principal(church, plain.token)
    assert principal is not None
    assert not principal.stepped_up


def test_a_giver_session_takes_no_code(kit: Kit) -> None:
    church = kit.church()
    _, email = kit.add_giver(church)
    session = kit.giver_session(church, email)
    assert kit.confirm(church, session.token, "123456", step_up=True) is None
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        assert kit.auth.pending_user_for(conn, session.token, at=kit.now()) is None
        assert kit.auth.pending_user_for(conn, "nope", at=kit.now()) is None


@pytest.mark.parametrize("token", ["", "nope", "a" * 43])
def test_a_code_on_no_session_is_refused(kit: Kit, token: str) -> None:
    church = kit.church()
    assert kit.confirm(church, token, "123456") is None


def test_a_code_on_an_idle_session_is_refused(kit: Kit) -> None:
    church = kit.church()
    user = kit.signed_in_user(church)
    kit.clock.advance(SESSION_IDLE_LIMIT)
    assert kit.confirm(church, user.session.token, kit.code(user.secret), step_up=True) is None


def test_enrolment_is_only_for_the_pending_sessions_own_invited_user(kit: Kit) -> None:
    """Review auth M3: ``enrol_totp`` takes the session token, never a user id."""
    church = kit.church()
    user = kit.signed_in_user(church)
    pending = kit.user_link_session(church, user.email)
    with tenant_tx(kit.pool, church.tenant_id) as conn, pytest.raises(Conflict):
        kit.auth.enrol_totp(conn, pending.token, vault=kit.vault, at=kit.now())
    # A confirmed session, a giver's, another church's, an expired one, or nothing: refused.
    _, giver_email_address = kit.add_giver(church)
    giver = kit.giver_session(church, giver_email_address)
    other = kit.church()
    _, invited_email = kit.invite(church)
    invited = kit.user_link_session(church, invited_email)
    for token in (user.session.token, giver.token, "a" * 43, "nope"):
        with tenant_tx(kit.pool, church.tenant_id) as conn, pytest.raises(NotFound):
            kit.auth.enrol_totp(conn, token, vault=kit.vault, at=kit.now())
    with tenant_tx(kit.pool, other.tenant_id) as conn, pytest.raises(NotFound):
        kit.auth.enrol_totp(conn, invited.token, vault=kit.vault, at=kit.now())
    kit.clock.advance(LOGIN_LINK_LIFETIME)
    with tenant_tx(kit.pool, church.tenant_id) as conn, pytest.raises(NotFound):
        kit.auth.enrol_totp(conn, invited.token, vault=kit.vault, at=kit.now())


def test_enrolling_again_before_the_first_code_replaces_the_secret(kit: Kit) -> None:
    church = kit.church()
    _, email = kit.invite(church)
    pending = kit.user_link_session(church, email)
    first = kit.enrol(church, pending.token)
    second = kit.enrol(church, pending.token)
    assert first != second
    if kit.code(first) != kit.code(second):
        assert kit.confirm(church, pending.token, kit.code(first)) is None
    assert kit.confirm(church, pending.token, kit.code(second)) is not None


def test_the_provisioning_address_names_the_church(kit: Kit) -> None:
    church = kit.church()
    _, email = kit.invite(church)
    pending = kit.user_link_session(church, email)
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        uri = kit.auth.enrol_totp(conn, pending.token, vault=kit.vault, at=kit.now())
    assert f"Giving:{church.slug}?" in uri


def _wrong(kit: Kit, secret: str, *, offset: int = 0) -> str:
    """A six-digit code that is none of the accepted ones."""
    accepted = {kit.code(secret, offset=o) for o in (-1, 0, 1, 2)}
    right = kit.code(secret, offset=offset)
    candidate = f"{(int(right) + 1) % 1_000_000:06d}"
    while candidate in accepted:
        candidate = f"{(int(candidate) + 1) % 1_000_000:06d}"
    return candidate
