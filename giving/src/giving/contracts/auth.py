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
    from giving.contracts.authz import Principal
    from giving.contracts.vault import KeyVault
    from giving.core.ids import SessionId, TenantId, UserId
    from giving.db.pool import Conn

LOGIN_LINK_LIFETIME: Final = timedelta(minutes=15)
GIVER_SESSION_LIFETIME: Final = timedelta(days=30)
USER_SESSION_LIFETIME: Final = timedelta(hours=12)
SESSION_IDLE_LIMIT: Final = timedelta(hours=2)  # users only; givers use the lifetime alone
STEP_UP_MAX_AGE: Final = timedelta(minutes=10)
TOTP_STEP_SECONDS: Final = 30
TOTP_DIGITS: Final = 6
TOTP_ACCEPTED_DRIFT_STEPS: Final = 1
SESSION_COOKIE: Final = "giving_session"
TOKEN_BYTES: Final = 32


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

    def request_giver_link(
        self, conn: Conn, *, email: str, client_address: str, vault: KeyVault, at: datetime
    ) -> None:
        """Make a single-use link for a known giver and queue ``giver_sign_in_link``.
        Returns the same (nothing) whether or not the email is known (S12)."""
        ...

    def request_user_link(
        self, conn: Conn, *, email: str, client_address: str, vault: KeyVault, at: datetime
    ) -> None: ...

    def redeem_link(self, conn: Conn, *, token: str, at: datetime) -> NewSession:
        """Use a link once (``login_tokens.used_at``) and start a session. A user's session
        is not usable until ``confirm_totp`` succeeds on it. Opening the link's page does
        not call this; only submitting it does."""
        ...

    def enrol_totp(self, conn: Conn, user_id: UserId, *, vault: KeyVault, at: datetime) -> str:
        """Make and seal a new TOTP secret; return the provisioning URI to show once."""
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
    ) -> bool:
        """Check a code (once per step, see the module docstring). ``step_up=True`` also
        sets ``sessions.stepped_up_at``."""
        ...

    def principal_for(
        self, conn: Conn, tenant_id: TenantId, token: str, *, at: datetime
    ) -> Principal | None:
        """The principal for a session cookie, or ``None`` (unknown, expired, revoked,
        another church's, or a user who has not confirmed a code). Updates
        ``last_seen_at``."""
        ...

    def sign_out(self, conn: Conn, token: str, *, at: datetime) -> None: ...

    def sign_out_everywhere(self, conn: Conn, principal: Principal, *, at: datetime) -> int:
        """Revoke every session of this giver or user; returns how many."""
        ...
