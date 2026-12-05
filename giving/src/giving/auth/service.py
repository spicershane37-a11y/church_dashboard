# SPDX-License-Identifier: AGPL-3.0-or-later
"""``contracts.auth.AuthApi``: sign-in links, sessions, authenticator codes and step-up
(P09; decision D16; ENGINEERING-STANDARDS S11 to S13).

How a sign-in goes:

* **Giver.** ``request_giver_link`` -> email with a single-use link -> the page shows a
  button (opening it changes nothing) -> submitting calls ``redeem_link`` -> a giver
  session.
* **Church user.** ``request_user_link`` -> ``redeem_link`` gives a session that is **not
  yet usable**: ``principal_for`` returns ``None`` for it until ``confirm_totp`` accepts an
  authenticator code on it, within ``LOGIN_LINK_LIFETIME`` of the link being used. A user
  who has never enrolled (``invited``) first calls ``enrol_totp`` (I1 finds their id with
  ``pending_user_for``); their first accepted code makes them ``active``.

The session row has no "code confirmed" column, so a user session counts as confirmed once
``sessions.stepped_up_at`` is set: the first accepted code always sets it, because it *is*
a freshly confirmed code; later codes set it only with ``step_up=True``. ``Principal.stepped_up``
is then "a code was confirmed within ``STEP_UP_MAX_AGE``", exactly as ``contracts.auth``
defines it.

Every answer that could tell an outsider whether an email is known is the same either way
(S12): ``request_*_link`` returns ``None``, counts the same rate-limit hits and raises the
same errors whether or not the email matches anyone. Every failed redemption raises the same
``NotFound``, whatever the reason (unknown, used, expired, another church's).
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Final

from giving.auth import repo
from giving.auth import totp as totp_codes
from giving.auth.tokens import is_token_shaped, new_token, token_hash
from giving.contracts.auth import (
    GIVER_SESSION_LIFETIME,
    LOGIN_LINK_LIFETIME,
    SESSION_IDLE_LIMIT,
    STEP_UP_MAX_AGE,
    USER_SESSION_LIFETIME,
    NewSession,
)
from giving.contracts.authz import Principal, PrincipalKind, Role
from giving.contracts.email import Recipient, RecipientKind, TemplateKind
from giving.contracts.ledger import GiverStatus
from giving.contracts.ratelimit import LimitPurpose
from giving.contracts.states import LoginPurpose, SubjectKind, UserStatus
from giving.contracts.vault import IndexPurpose, Sealed, SealPurpose
from giving.core.errors import Conflict, InvalidInput, NotFound, PermissionDenied
from giving.core.ids import GiverId, UserId

if TYPE_CHECKING:
    from giving.contracts.email import EnqueueEmail
    from giving.contracts.givers import GiversApi
    from giving.contracts.ratelimit import RateLimiter
    from giving.contracts.vault import BlindIndexFunction, KeyVault, OpenFunction, SealFunction
    from giving.core.ids import TenantId
    from giving.db.pool import Conn

MAX_EMAIL_LENGTH: Final = 254
MAX_NAME_LENGTH: Final = 200
_EMAIL_SHAPE: Final = re.compile(r"^[^@\s]+@[^@\s]+$")
_CONTROL: Final = re.compile(r"[\x00-\x1f\x7f]")


def check_email(email: str) -> str:
    """The email, trimmed, if it is shaped like one address; ``InvalidInput`` otherwise. The
    check looks only at the text, never at whether anyone has that address."""
    trimmed = email.strip()
    if (
        len(trimmed) > MAX_EMAIL_LENGTH
        or _CONTROL.search(trimmed)
        or not _EMAIL_SHAPE.fullmatch(trimmed)
    ):
        raise InvalidInput("not an email address")
    return trimmed


def _check_name(name: str) -> str:
    trimmed = name.strip()
    if not 1 <= len(trimmed) <= MAX_NAME_LENGTH or _CONTROL.search(trimmed):
        raise InvalidInput("a name is 1 to 200 characters on one line")
    return trimmed


# FIX-PHASE(auth): implement AuthApi.request_link, process_sign_in_requests (decision 22),
#   reset_authenticator (23), reindexers/resealers (24); enrol_totp takes the session token;
#   redeem_link takes expect; confirm_totp returns NewSession | None (20, 21).
class AuthService:
    """Implements ``contracts.auth.AuthApi``. Every method takes the church's ``tenant_tx``
    (the church is read from the transaction itself, never from an argument that could
    disagree with it). Collaborators are the other packages' contracts:

    * ``givers``: P02's ``GiversApi`` (``find_by_email``);
    * ``enqueue_email``: P11's ``notify.enqueue_email``;
    * ``seal``, ``open_sealed``, ``blind_index``: P02's ``vault`` functions;
    * ``rate_limiter``: a ``RateLimiter`` (normally ``auth.DbRateLimiter``).
    """

    def __init__(
        self,
        *,
        givers: GiversApi,
        enqueue_email: EnqueueEmail,
        seal: SealFunction,
        open_sealed: OpenFunction,
        blind_index: BlindIndexFunction,
        rate_limiter: RateLimiter,
    ) -> None:
        self._givers = givers
        self._enqueue_email = enqueue_email
        self._seal = seal
        self._open = open_sealed
        self._blind_index = blind_index
        self._limits = rate_limiter

    # --- Sign-in links ---------------------------------------------------------------------

    def request_giver_link(
        self, conn: Conn, *, email: str, client_address: str, vault: KeyVault, at: datetime
    ) -> None:
        tenant_id = _church(conn)
        address = check_email(email)
        if not self._link_allowed(conn, address, client_address, vault=vault, at=at):
            return
        giver = self._givers.find_by_email(conn, email=address, vault=vault)
        if giver is None or giver.status is not GiverStatus.ACTIVE:
            return
        self._send_link(
            conn,
            tenant_id,
            purpose=LoginPurpose.GIVER_SIGN_IN,
            giver_id=giver.id,
            user_id=None,
            vault=vault,
            at=at,
        )

    def request_user_link(
        self, conn: Conn, *, email: str, client_address: str, vault: KeyVault, at: datetime
    ) -> None:
        tenant_id = _church(conn)
        address = check_email(email)
        if not self._link_allowed(conn, address, client_address, vault=vault, at=at):
            return
        bidx = self._blind_index(
            address, tenant_id=tenant_id, purpose=IndexPurpose.USER_EMAIL, vault=vault, conn=conn
        )
        user = repo.user_by_email_index(conn, tenant_id, bidx)
        if user is None or user.status is UserStatus.DISABLED:
            return
        self._send_link(
            conn,
            tenant_id,
            purpose=LoginPurpose.USER_SIGN_IN,
            giver_id=None,
            user_id=user.id,
            vault=vault,
            at=at,
        )

    def _link_allowed(
        self, conn: Conn, email: str, client_address: str, *, vault: KeyVault, at: datetime
    ) -> bool:
        # Both limits are always counted (no short-circuit), so the counts never depend on
        # which one is full, and never on whether the email is known.
        per_email = self._limits.hit(
            conn, LimitPurpose.SIGN_IN_LINK_PER_EMAIL, email, now=at, vault=vault
        )
        per_address = self._limits.hit(
            conn, LimitPurpose.SIGN_IN_LINK_PER_ADDRESS, client_address, now=at, vault=vault
        )
        return per_email and per_address

    def _send_link(
        self,
        conn: Conn,
        tenant_id: TenantId,
        *,
        purpose: LoginPurpose,
        giver_id: GiverId | None,
        user_id: UserId | None,
        vault: KeyVault,
        at: datetime,
    ) -> None:
        token = new_token()
        token_id = repo.insert_login_token(
            conn,
            tenant_id,
            token_hash=token_hash(token),
            purpose=purpose.value,
            giver_id=giver_id,
            user_id=user_id,
            at=at,
            expires_at=at + LOGIN_LINK_LIFETIME,
        )
        if giver_id is not None:
            kind = TemplateKind.GIVER_SIGN_IN_LINK
            recipient = Recipient(RecipientKind.GIVER, giver_id=giver_id)
        else:
            kind = TemplateKind.USER_SIGN_IN_LINK
            recipient = Recipient(RecipientKind.USER, user_id=user_id)
        # The token leaves this function only inside the sealed outbox parameters, which
        # P11 overwrites once the email is sent (contracts.email).
        self._enqueue_email(
            conn,
            kind=kind,
            recipient=recipient,
            params={"login_token_id": str(token_id), "token": token},
            vault=vault,
            at=at,
        )

    def redeem_link(
        self, conn: Conn, *, token: str, at: datetime, previous_token: str | None = None
    ) -> NewSession:
        """Use a link once and start a new session (a new token every sign-in: sessions are
        rotated). ``previous_token``, the cookie the browser already held, if any, is
        revoked in the same transaction (an extension of the contract; optional)."""
        tenant_id = _church(conn)
        if not is_token_shaped(token):
            raise NotFound("this sign-in link is not valid")
        link = repo.use_login_token(conn, tenant_id, token_hash(token), at)
        if link is None:
            raise NotFound("this sign-in link is not valid")
        giver_id: GiverId | None = None
        user_id: UserId | None = None
        if link.kind is SubjectKind.GIVER:
            giver_id = GiverId(link.subject_id)
            if not repo.giver_is_active(conn, tenant_id, giver_id):
                raise NotFound("this sign-in link is not valid")
            lifetime = GIVER_SESSION_LIFETIME
        else:
            user_id = UserId(link.subject_id)
            user = repo.user_by_id(conn, tenant_id, user_id)
            if user is None or user.status is UserStatus.DISABLED:
                raise NotFound("this sign-in link is not valid")
            lifetime = USER_SESSION_LIFETIME
        if previous_token is not None and is_token_shaped(previous_token):
            repo.revoke_session(conn, tenant_id, token_hash(previous_token), at)
        session_token = new_token()
        expires_at = at + lifetime
        session_id = repo.insert_session(
            conn,
            tenant_id,
            token_hash=token_hash(session_token),
            subject_kind=link.kind,
            giver_id=giver_id,
            user_id=user_id,
            at=at,
            expires_at=expires_at,
        )
        return NewSession(
            session_id=session_id,
            subject_kind=link.kind,
            expires_at=expires_at,
            token=session_token,
        )

    # --- Authenticator codes ---------------------------------------------------------------

    def enrol_totp(self, conn: Conn, user_id: UserId, *, vault: KeyVault, at: datetime) -> str:
        """Make and seal a new secret for an ``invited`` user. A user who has already
        confirmed a code (``active``) or is ``disabled`` cannot be re-enrolled here
        (``Conflict``): replacing a working authenticator would let whoever holds the email
        take over the account. Calling it again before the first code replaces the secret."""
        tenant_id = _church(conn)
        user = repo.user_by_id(conn, tenant_id, user_id)
        if user is None:
            raise NotFound("no such user")
        if user.status is not UserStatus.INVITED:
            raise Conflict("this user already has an authenticator or is disabled")
        secret = totp_codes.new_secret()
        sealed = self._seal(
            secret.encode("ascii"),
            tenant_id=tenant_id,
            purpose=SealPurpose.USER_TOTP_SEED,
            vault=vault,
            conn=conn,
        )
        repo.set_totp_secret(conn, tenant_id, user_id, sealed.encode(), at)
        return totp_codes.provisioning_uri(secret, repo.church_slug(conn, tenant_id))

    def confirm_totp(
        self,
        conn: Conn,
        session_token: str,
        code: str,
        *,
        vault: KeyVault,
        at: datetime,
        step_up: bool = False,
    ) -> bool:
        tenant_id = _church(conn)
        if not is_token_shaped(session_token):
            return False
        session = repo.live_session(conn, tenant_id, token_hash(session_token), at)
        if session is None or session.subject_kind is not SubjectKind.USER:
            return False
        user_id = UserId(session.subject_id)
        confirmed = session.stepped_up_at is not None
        if confirmed and at - session.last_seen_at >= SESSION_IDLE_LIMIT:
            return False
        if not confirmed and at - session.created_at >= LOGIN_LINK_LIFETIME:
            return False
        # Counted before the code is looked at, and committed with the answer (a wrong code
        # returns False; it does not raise and roll the count back).
        if not self._limits.hit(
            conn, LimitPurpose.TOTP_PER_USER, str(user_id), now=at, vault=vault
        ):
            return False
        user = repo.user_by_id(conn, tenant_id, user_id)
        if user is None or user.status is UserStatus.DISABLED or user.totp_secret_sealed is None:
            return False
        secret = self._open(
            Sealed.decode(user.totp_secret_sealed),
            tenant_id=tenant_id,
            purpose=SealPurpose.USER_TOTP_SEED,
            vault=vault,
            conn=conn,
        ).decode("ascii")
        step = totp_codes.match_step(secret, code, at=at, last_step=user.totp_last_step)
        if step is None or not repo.advance_totp_step(conn, tenant_id, user.id, step, at):
            return False
        if user.status is UserStatus.INVITED:
            repo.activate_user(conn, tenant_id, user.id, at)
        if step_up or not confirmed:
            repo.mark_stepped_up(conn, tenant_id, session.id, at)
        else:
            repo.touch_session(conn, tenant_id, session.id, at)
        return True

    # --- Sessions --------------------------------------------------------------------------

    def principal_for(
        self, conn: Conn, tenant_id: TenantId, token: str, *, at: datetime
    ) -> Principal | None:
        if _church(conn) != tenant_id or not is_token_shaped(token):
            return None
        session = repo.live_session(conn, tenant_id, token_hash(token), at)
        if session is None:
            return None
        if session.subject_kind is SubjectKind.GIVER:
            giver_id = GiverId(session.subject_id)
            if not repo.giver_is_active(conn, tenant_id, giver_id):
                return None
            repo.touch_session(conn, tenant_id, session.id, at)
            return Principal(
                kind=PrincipalKind.GIVER,
                tenant_id=tenant_id,
                giver_id=giver_id,
                roles=frozenset({Role.GIVER}),
            )
        if session.stepped_up_at is None or at - session.last_seen_at >= SESSION_IDLE_LIMIT:
            return None
        user = repo.user_by_id(conn, tenant_id, UserId(session.subject_id))
        if user is None or user.status is not UserStatus.ACTIVE:
            return None
        roles = frozenset(Role(r) for r in repo.user_roles(conn, tenant_id, user.id))
        repo.touch_session(conn, tenant_id, session.id, at)
        return Principal(
            kind=PrincipalKind.USER,
            tenant_id=tenant_id,
            user_id=user.id,
            roles=roles,
            stepped_up=session.stepped_up_at <= at < session.stepped_up_at + STEP_UP_MAX_AGE,
        )

    def pending_user_for(self, conn: Conn, token: str, *, at: datetime) -> UserId | None:
        """The user of a session that has not yet confirmed a code and may still do so
        (within ``LOGIN_LINK_LIFETIME`` of the link). I1 needs it to call ``enrol_totp`` and
        to show the code form; it is never a principal. (Extension of the contract.)"""
        tenant_id = _church(conn)
        if not is_token_shaped(token):
            return None
        session = repo.live_session(conn, tenant_id, token_hash(token), at)
        if (
            session is None
            or session.subject_kind is not SubjectKind.USER
            or session.stepped_up_at is not None
            or at - session.created_at >= LOGIN_LINK_LIFETIME
        ):
            return None
        return UserId(session.subject_id)

    def sign_out(self, conn: Conn, token: str, *, at: datetime) -> None:
        tenant_id = _church(conn)
        if is_token_shaped(token):
            repo.revoke_session(conn, tenant_id, token_hash(token), at)

    def sign_out_everywhere(self, conn: Conn, principal: Principal, *, at: datetime) -> int:
        tenant_id = _church(conn)
        if principal.tenant_id != tenant_id:
            raise PermissionDenied("not this church's principal")
        if principal.kind is PrincipalKind.GIVER:
            return repo.revoke_sessions_of(
                conn, tenant_id, giver_id=principal.giver_id, user_id=None, at=at
            )
        if principal.kind is PrincipalKind.USER:
            return repo.revoke_sessions_of(
                conn, tenant_id, giver_id=None, user_id=principal.user_id, at=at
            )
        raise InvalidInput("only givers and church users have sessions")

    # --- Church users (P09 is the only writer of ``users``) --------------------------------

    def invite_user(
        self, conn: Conn, *, email: str, name: str, vault: KeyVault, at: datetime
    ) -> UserId:
        """Record a new church user as ``invited`` with their name and email sealed and the
        email's blind index; they then sign in with ``request_user_link`` and enrol. The
        caller has already had ``MANAGE_USERS`` allowed by ``authz.decide`` and writes the
        audit entry; roles are granted separately through P10's ``RolesApi``. ``Conflict`` if
        the church already has a user with this email. (Extension: ``AuthApi`` has no way to
        create a user although P09 is the only writer of ``users``.)"""
        tenant_id = _church(conn)
        address = check_email(email)
        person = _check_name(name)
        version = repo.current_index_key_version(conn, tenant_id)
        if version is None:
            raise Conflict("the church has no index key yet")
        bidx = self._blind_index(
            address, tenant_id=tenant_id, purpose=IndexPurpose.USER_EMAIL, vault=vault, conn=conn
        )
        identity = self._seal(
            json.dumps({"name": person, "email": address}, separators=(",", ":")).encode(),
            tenant_id=tenant_id,
            purpose=SealPurpose.USER_IDENTITY,
            vault=vault,
            conn=conn,
        )
        user_id = repo.insert_user(
            conn,
            tenant_id,
            email_bidx=bidx,
            email_bidx_key_version=version,
            identity_sealed=identity.encode(),
            at=at,
        )
        if user_id is None:
            raise Conflict("the church already has a user with this email")
        return user_id

    def disable_user(self, conn: Conn, user_id: UserId, *, at: datetime) -> int:
        """Disable a church user and revoke every session they have; returns how many.
        ``NotFound`` for an unknown user. The caller has had ``MANAGE_USERS`` allowed and
        writes the audit entry. (Extension of the contract.)"""
        tenant_id = _church(conn)
        if not repo.disable_user(conn, tenant_id, user_id, at):
            raise NotFound("no such user")
        return repo.revoke_sessions_of(conn, tenant_id, giver_id=None, user_id=user_id, at=at)

    def purge_expired(self, conn: Conn, *, at: datetime) -> int:
        """Delete links that have expired and sessions that ended (expired or revoked) more
        than a day before ``at``; returns how many rows went. For a periodic job."""
        tenant_id = _church(conn)
        removed = repo.delete_expired_login_tokens(conn, tenant_id, at)
        return removed + repo.delete_finished_sessions(conn, tenant_id, at - _PURGE_GRACE)


_PURGE_GRACE: Final = timedelta(days=1)


def _church(conn: Conn) -> TenantId:
    tenant_id = repo.transaction_church(conn)
    if tenant_id is None:
        raise InvalidInput("sign-in works only inside a church's transaction")
    return tenant_id
