# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sign-in and sessions: what P09 (``giving.auth``) provides (decision D16;
ENGINEERING-STANDARDS S11 to S13; review B1, H1).

**What identifies a principal in a session.** The browser holds one cookie with a random
token (32 bytes, URL-safe base64). The database keeps only ``sha256(token)`` in
``sessions.token_hash``, with the church (``tenant_id``), the kind (``giver`` or ``user``)
and the giver's or user's id. The church comes from the page address (I1); a session of
another church is "not found". A user's roles are read from ``user_roles`` on **every**
request, never stored in the session, so removing a role takes effect at once.
``stepped_up`` is true when ``sessions.stepped_up_at`` is within ``STEP_UP_MAX_AGE``.

**TOTP (RFC 6238).** 30-second steps, 6 digits, the previous and next step also accepted.
A code is accepted only for a step **greater than** ``users.totp_last_step``, which is
then set to that step in the same transaction (the database refuses to lower it), so a
code works once (review H1).

**Ownership.** P09 is the only writer of ``users`` (except roles), ``login_tokens`` and
``sessions``. Granting and removing roles (``user_roles``) is P10's, after
``authz.decide`` allows ``MANAGE_USERS``; nobody may grant themselves ``steward``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Final, Protocol

from giving.contracts.states import SubjectKind

if TYPE_CHECKING:
    from giving.contracts.authz import Decision, Principal
    from giving.contracts.vault import KeyVault, Reindexer, Resealer
    from giving.core.ids import SessionId, TenantId, UserId
    from giving.db.pool import Conn

LOGIN_LINK_LIFETIME: Final = timedelta(minutes=15)
GIVER_SESSION_LIFETIME: Final = timedelta(days=30)
USER_SESSION_LIFETIME: Final = timedelta(hours=12)
SESSION_IDLE_LIMIT: Final = timedelta(hours=2)  # users only; givers use the lifetime alone
STEP_UP_MAX_AGE: Final = timedelta(minutes=10)
SIGN_IN_CODE_STEP_UP: Final = timedelta(minutes=1)
"""How long the code given at sign-in also counts as a fresh code (hardening fix A item 9):
the same code cannot be used twice, so without this a person asked for a fresh code straight
after signing in had to wait for the next one, and a retry counted toward the lock."""
TOTP_STEP_SECONDS: Final = 30
TOTP_DIGITS: Final = 6
TOTP_ACCEPTED_DRIFT_STEPS: Final = 1
SESSION_COOKIE: Final = "giving_session"
TOKEN_BYTES: Final = 32
TOTP_FAILURES_BEFORE_LOCK: Final = 5
TOTP_LOCKOUT: Final = timedelta(minutes=15)
"""Five wrong codes in a row lock that user for 15 minutes (decision 21)."""
SIGN_IN_REQUEST_LIFETIME: Final = timedelta(hours=1)
"""An unprocessed ``sign_in_requests`` row older than this is dropped, never acted on."""
SESSION_COOKIE_PATH: Final = "/c/{slug}"
"""The session cookie's ``Path`` (decision 25): the church's pages live under ``/c/<slug>``.
``HttpOnly; Secure; SameSite=Lax``."""


@dataclass(frozen=True, slots=True)
class NewSession:
    """A session just made. ``token`` goes into the cookie and nowhere else (hidden from
    ``repr``); only its SHA-256 is stored."""

    session_id: SessionId
    subject_kind: SubjectKind
    expires_at: datetime
    token: str

    def __repr__(self) -> str:
        return f"NewSession(session_id={self.session_id}, subject_kind={self.subject_kind})"


class AuthApi(Protocol):
    """P09. Every function takes the church's ``tenant_tx``. Errors: ``NotFound``,
    ``PermissionDenied``, ``InvalidInput``; rate limits through ``contracts.ratelimit``."""

    def request_link(
        self,
        conn: Conn,
        *,
        email: str,
        kind: SubjectKind,
        client_address: str,
        vault: KeyVault,
        at: datetime,
    ) -> None:
        """Ask for a sign-in link (decision 22): count the rate limits, compute the email's
        blind index and write one ``sign_in_requests`` row, **the same work whether or not the
        email is known**, and return nothing. No giver or user is looked up here."""
        ...

    def process_sign_in_requests(self, conn: Conn, *, vault: KeyVault, at: datetime) -> int:
        """The queue worker (under ``LockName.SIGN_IN_QUEUE``): for each unprocessed request,
        find the giver or user by blind index; if one may sign in, make the single-use link
        and queue its email; mark the request processed either way. Returns how many it
        processed. A request that keeps failing is set aside and alerted (R2)."""
        ...

    def redeem_link(
        self,
        conn: Conn,
        *,
        token: str,
        expect: SubjectKind,
        at: datetime,
        previous_token: str | None = None,
    ) -> NewSession:
        """Use a link once (``login_tokens.used_at``) and start a session; ``NotFound`` if
        the link is not for ``expect`` (review auth L3). ``previous_token``: the browser's
        old session cookie, revoked here (rotation at sign-in). A user's session is not
        usable until ``confirm_totp`` succeeds on it. Opening the link's page does not call
        this; only submitting it does."""
        ...

    def pending_user_for(self, conn: Conn, session_token: str, *, at: datetime) -> UserId | None:
        """The user of a session that has redeemed a link but not yet confirmed a code."""
        ...

    def enrol_totp(self, conn: Conn, session_token: str, *, vault: KeyVault, at: datetime) -> str:
        """Make and seal a new TOTP secret for the **pending session's own** invited user
        (review auth M3: never a user id from the caller); return the provisioning URI to
        show once."""
        ...

    def confirm_totp(
        self,
        conn: Conn,
        session_token: str,
        code: str,
        *,
        vault: KeyVault,
        at: datetime,
        step_up: bool = False,
    ) -> NewSession | None:
        """Check a code (once per step, see the module docstring). ``None`` for a wrong code
        (the caller **commits**, so the failure counts). On the first code of a session it
        sets ``sessions.code_confirmed_at`` and **replaces the session token** (decision 20,
        review auth M2), returning the new ``NewSession`` the caller must set as the cookie;
        the old token stops working. ``step_up=True`` sets ``stepped_up_at`` (and also
        replaces the token); the sign-in code alone is not a step-up (review M6).

        Five wrong codes in a row lock the user for ``TOTP_LOCKOUT`` (decision 21):
        ``users.totp_failures``/``totp_locked_until``, an audit entry
        (``sign_in.code_refused``, ``sign_in.locked``) and an officer alert
        (``AlertCode.SIGN_IN_LOCKED``). While locked every code is refused."""
        ...

    def invite_user(
        self, conn: Conn, *, name: str, email: str, vault: KeyVault, at: datetime
    ) -> UserId:
        """A new ``invited`` church user (sealed identity, blind index under
        ``share_church_keys`` with ``blind_index_versioned``). ``Conflict`` for an address
        already used in this church by a user who is not disabled. Inviting the address of a
        disabled user makes a **fresh** account (new id, no roles); the disabled one stays
        disabled for good (lead decision at the integration; migration 0003). The caller
        decided ``MANAGE_USERS`` and audits."""
        ...

    def user_names(self, conn: Conn, *, decision: Decision, vault: KeyVault) -> dict[UserId, str]:
        """Every church user's name, opened (the people screen; join note item 7). Refuses
        (``PermissionDenied``) unless ``decision`` allows ``MANAGE_USERS`` on this church's
        users (``require_decision_for``); the caller wrote the audit entry for that decision
        (``Guard.require``). Names only: never an email or anything still sealed."""
        ...

    def disable_user(self, conn: Conn, user_id: UserId, *, at: datetime) -> None:
        """``disabled`` for good (the database refuses any way back: invite again for a fresh
        account); every session and unused link revoked. The caller audits."""
        ...

    def reset_authenticator(
        self, conn: Conn, user_id: UserId, *, by: Principal, at: datetime
    ) -> None:
        """A lost authenticator (decision 23): the user goes back to ``invited``, the secret
        is cleared (``totp_last_step`` kept), every session and link revoked, lock counters
        cleared; audited ``user.authenticator_reset`` and every officer alerted. ``by`` is
        another officer (``PermissionDenied`` for oneself), or the operator, who alone may
        reset a church's only officer, with ``operator_access_notice`` to the church. The
        entry and the emails seal with the key vault the implementation is built with (P09's
        ``AuthService(vault=)``, required; integration-seams 7), so no vault is passed here."""
        ...

    def purge_expired(self, conn: Conn, *, at: datetime) -> int:
        """Delete expired links, sessions, processed sign-in requests and old rate buckets
        (review auth L2). Daily."""
        ...

    def reindexers(self) -> list[Reindexer]:
        """``users.email_bidx`` (decision 24)."""
        ...

    def resealers(self) -> list[Resealer]:
        """``users.identity_sealed`` and ``users.totp_secret_sealed`` (decision 24)."""
        ...

    def principal_for(
        self, conn: Conn, tenant_id: TenantId, token: str, *, at: datetime
    ) -> Principal | None:
        """The principal for a session cookie, or ``None`` (unknown, expired, revoked,
        another church's, or a user whose session has no ``code_confirmed_at``). Roles are
        read from ``user_roles`` rows **effective at ``at``** (decision 16). Updates
        ``last_seen_at``."""
        ...

    def sign_out(self, conn: Conn, token: str, *, at: datetime) -> None: ...

    def sign_out_everywhere(self, conn: Conn, principal: Principal, *, at: datetime) -> int:
        """Revoke every session **and unused sign-in link** of this giver or user (review
        auth L1); returns how many sessions."""
        ...
