# SPDX-License-Identifier: AGPL-3.0-or-later
"""``contracts.auth.AuthApi``: sign-in links, sessions, authenticator codes and step-up
(P09; decisions 20 to 25; ENGINEERING-STANDARDS S11 to S13).

How a sign-in goes:

* **Asking for a link** (decision 22). ``request_link`` counts the rate limits, computes the
  email's blind index and writes one ``sign_in_requests`` row: exactly the same statements
  whether or not anyone has that email, and nothing else. It looks nobody up and returns
  nothing. ``process_sign_in_requests`` (a job, every minute) then finds the giver or user by
  the index and, if they may sign in, makes the single-use link and queues its email.
* **Giver.** Submitting the link's page calls ``redeem_link(expect=GIVER)``: a giver session.
* **Church user.** ``redeem_link(expect=USER)`` gives a session that is **not yet usable**:
  ``principal_for`` returns ``None`` for it until ``confirm_totp`` accepts an authenticator
  code on it, within ``LOGIN_LINK_LIFETIME`` of the link being used. An ``invited`` user first
  calls ``enrol_totp`` with that session's token. An accepted code **replaces the session**
  (a new token, ``code_confirmed_at`` set; decision 20) and the caller sets the new cookie.
  ``stepped_up_at`` is set only for ``step_up=True`` (review M6): the sign-in code alone is
  not a step-up.
* **Wrong codes** (decision 21). Each is counted (``users.totp_failures``) and audited
  (``sign_in.code_refused``); the fifth in a row locks the user for ``TOTP_LOCKOUT``, audited
  (``sign_in.locked``) with every officer alerted (``SIGN_IN_LOCKED``). A wrong code returns
  ``None`` and the caller **commits**, so the count stands.

Every failed redemption raises the same ``NotFound``, whatever the reason (unknown, used,
expired, another church's, another purpose's).
"""

from __future__ import annotations

import ipaddress
import json
import logging
import re
import uuid as _uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final, cast

from giving.auth import repo
from giving.auth import totp as totp_codes
from giving.auth.ratelimit import KEEP_CHURCH_BUCKETS
from giving.auth.rotation import SignInRequestReindexer, UserColumnResealer, UserEmailReindexer
from giving.auth.tokens import is_token_shaped, new_token, token_mac
from giving.contracts.audit import SubjectRef, format_instant
from giving.contracts.auth import (
    GIVER_SESSION_LIFETIME,
    LOGIN_LINK_LIFETIME,
    SESSION_IDLE_LIMIT,
    SIGN_IN_CODE_STEP_UP,
    SIGN_IN_REQUEST_LIFETIME,
    STEP_UP_MAX_AGE,
    TOTP_FAILURES_BEFORE_LOCK,
    TOTP_LOCKOUT,
    USER_SESSION_LIFETIME,
    NewSession,
)
from giving.contracts.authz import (
    Action,
    Decision,
    Principal,
    PrincipalKind,
    ResourceKind,
    Role,
    require_decision_for,
)
from giving.contracts.email import AlertCode, Recipient, RecipientKind, TemplateKind
from giving.contracts.ledger import GiverStatus
from giving.contracts.ratelimit import LimitPurpose, address_key
from giving.contracts.scheduler import (
    ADVISORY_TRY_LOCK,
    ADVISORY_UNLOCK,
    LockName,
    lock_text,
    lock_text_for_ref,
)
from giving.contracts.states import LoginPurpose, SignInRequestStatus, SubjectKind, UserStatus
from giving.contracts.stuck import StuckKind
from giving.contracts.vault import (
    IndexPurpose,
    Sealed,
    SealPurpose,
    normalize_for_index,
    place,
)
from giving.core.errors import ConfigError, Conflict, InvalidInput, NotFound, PermissionDenied
from giving.core.ids import GiverId, LoginTokenId, SessionId, UserId
from giving.integrity import events as integrity_events
from giving.integrity import manifest
from giving.integrity import rows as integrity_rows

if TYPE_CHECKING:
    import uuid

    from giving.contracts.audit import AuditFunction
    from giving.contracts.auth import AuthApi
    from giving.contracts.email import EnqueueEmail
    from giving.contracts.givers import GiversApi
    from giving.contracts.ratelimit import RateLimiter
    from giving.contracts.stuck import StuckItemsApi
    from giving.contracts.vault import (
        BlindIndexFunction,
        BlindIndexVersionedFunction,
        KeyVault,
        OpenFunction,
        Reindexer,
        Resealer,
        SealFunction,
    )
    from giving.core.ids import TenantId
    from giving.db.pool import Conn

log = logging.getLogger(__name__)

MAX_EMAIL_LENGTH: Final = 254
MAX_NAME_LENGTH: Final = 200
QUEUE_BATCH: Final = 200
"""Requests one run of ``process_sign_in_requests`` handles; the rest wait a minute."""
_EMAIL_SHAPE: Final = re.compile(r"^[^@\s]+@[^@\s]+$")
_CONTROL: Final = re.compile(r"[\x00-\x1f\x7f]")
_PURGE_GRACE: Final = timedelta(days=1)
_PEOPLE_ACTIONS: Final = frozenset({Action.MANAGE_USERS})
_USER_IDENTITIES: Final = "select id, identity_sealed from users order by created_at, id"
_PURPOSE_OF: Final = {
    SubjectKind.GIVER: LoginPurpose.GIVER_SIGN_IN,
    SubjectKind.USER: LoginPurpose.USER_SIGN_IN,
}
_INDEX_OF: Final = {
    SubjectKind.GIVER: IndexPurpose.GIVER_EMAIL,
    SubjectKind.USER: IndexPurpose.USER_EMAIL,
}

type ShareChurchKeys = Callable[[Conn, TenantId], None]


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


def client_address_key(address: str) -> str:
    """What the per-address limit counts (``contracts.ratelimit.address_key``): an IPv4
    address, or an IPv6 address's /64 (review auth L2). A value that is already a /64, as
    ``address_key`` gives, is accepted as it is, so a caller that keyed it first counts the
    same bucket. Anything else is ``InvalidInput``."""
    try:
        return address_key(address)
    except InvalidInput:
        try:
            network = ipaddress.ip_network(address, strict=True)
        except ValueError as exc:
            raise InvalidInput("not a network address") from exc
        if network.version != 6 or network.prefixlen != 64:
            raise InvalidInput("not a network address") from None
        return str(network)


def error_code(exc: BaseException) -> str:
    """A stuck item's error code: the exception's class name in lower case words."""
    words = re.sub(r"(?<!^)(?=[A-Z])", "_", type(exc).__name__).lower()
    return re.sub(r"[^a-z0-9_]", "", words).lstrip("_0123456789")[:100] or "error"


def _vault_blind_index_versioned(
    value: str, *, tenant_id: TenantId, purpose: IndexPurpose, vault: KeyVault, conn: Conn
) -> tuple[bytes, int]:
    """P02's ``blind_index_versioned`` in the contract's shape, ``(index, version)``. P02's
    function today returns ``(version, index)`` (hand-back, shared problems); either order is
    taken, by type, so this keeps working when P02 matches the contract."""
    from giving.vault import blind_index_versioned

    first, second = blind_index_versioned(
        value, tenant_id=tenant_id, purpose=purpose, vault=vault, conn=conn
    )
    return _index_and_version(first, second)


def _index_and_version(first: object, second: object) -> tuple[bytes, int]:
    if isinstance(first, bytes) and isinstance(second, int):
        return first, second
    if isinstance(first, int) and isinstance(second, bytes):
        return second, first
    raise InvalidInput("a blind index comes with its key version")


def _vault_share_church_keys(conn: Conn, tenant_id: TenantId) -> None:
    from giving.vault.keys import share_church_keys

    share_church_keys(conn, tenant_id)


def _system(tenant_id: TenantId) -> Principal:
    """The actor of entries the sign-in code writes itself (no person is signed in yet)."""
    return Principal(kind=PrincipalKind.SYSTEM, tenant_id=tenant_id, label="sign-in")


def _day(at: datetime) -> str:
    return at.astimezone(UTC).date().isoformat()


class AuthService:
    """Implements ``contracts.auth.AuthApi``. Every method takes the church's ``tenant_tx``
    (the church is read from the transaction itself, never from an argument that could
    disagree with it). Collaborators are the other packages' contracts:

    * ``givers``: P02's ``GiversApi`` (``get_giver``);
    * ``enqueue_email``: P11's ``notify.Outbox``;
    * ``seal``, ``open_sealed``, ``blind_index``: P02's ``vault`` functions;
    * ``rate_limiter``: a ``RateLimiter`` (normally ``auth.DbRateLimiter``);
    * ``audit``: P10's ``AuditWriter`` (default: ``AuditWriter(seal=seal, mac=seal_entry)``);
    * ``blind_index_versioned``, ``share_church_keys``: P02's (default: ``giving.vault``'s);
    * ``stuck``: the shared ``StuckItemsApi`` (default: ``giving.db.stuck.stuck_items``);
    * ``vault``: the ``KeyVault``, **required** (the wiring passes it; integration-seams
      7): ``reset_authenticator`` writes an audit entry and queues emails, both of which
      seal, and its contract signature carries no vault. A service built without one
      refuses to start (``ConfigError``) rather than fail at the first reset.

    ``audit``, ``blind_index_versioned``, ``share_church_keys`` and ``stuck`` are optional
    (each has the package's default); the wiring passes the shared ``audit`` instance.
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
        vault: KeyVault,
        audit: AuditFunction | None = None,
        blind_index_versioned: BlindIndexVersionedFunction | None = None,
        share_church_keys: ShareChurchKeys | None = None,
        stuck: StuckItemsApi | None = None,
    ) -> None:
        if cast("object", vault) is None:  # past the type checker: refuse at start-up
            raise ConfigError("the sign-in service needs the key vault")
        if audit is None:
            from giving.audit import AuditWriter, seal_entry

            audit = AuditWriter(seal=seal, mac=seal_entry)
        if stuck is None:
            from giving.db.stuck import stuck_items

            stuck = stuck_items
        self._givers = givers
        self._enqueue_email = enqueue_email
        self._seal = seal
        self._open = open_sealed
        self._blind_index = blind_index
        self._limits = rate_limiter
        self._audit = audit
        self._index_versioned = blind_index_versioned or _vault_blind_index_versioned
        self._share_keys = share_church_keys or _vault_share_church_keys
        self._stuck = stuck
        self._vault = vault

    # --- Asking for a link (decision 22) ---------------------------------------------------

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
        tenant_id = _church(conn)
        # Not normalized here: the church-scope limit's key and the email index are both
        # blind indexes, which normalize the value themselves (contracts.vault).
        address = check_email(email)
        # Both limits are always counted (no short-circuit), so the counts never depend on
        # which one is full, and never on whether the email is known.
        per_email = self._limits.hit(
            conn, LimitPurpose.SIGN_IN_LINK_PER_EMAIL, address, now=at, vault=vault
        )
        per_address = self._limits.hit(
            conn,
            LimitPurpose.SIGN_IN_LINK_PER_ADDRESS,
            client_address_key(client_address),
            now=at,
            vault=vault,
        )
        if not (per_email and per_address):
            return
        self._share_keys(conn, tenant_id)
        bidx, version = self._index_versioned(
            address, tenant_id=tenant_id, purpose=_INDEX_OF[kind], vault=vault, conn=conn
        )
        repo.insert_sign_in_request(
            conn, tenant_id, kind=kind, email_bidx=bidx, email_bidx_key_version=version, at=at
        )

    def link_allowed_across_churches(
        self, conn: Conn, *, email: str, vault: KeyVault, at: datetime
    ) -> bool:
        """``SIGN_IN_LINK_PER_EMAIL_ALL_CHURCHES`` (review auth L5), counted in a
        ``service_tx`` that I1 commits **before** ``request_link``; ``False``: do not call it.
        The email is normalized as for the index, so ``A@x`` and ``a@x`` count together.
        (Not on ``AuthApi``: hand-back.)"""
        address = normalize_for_index(check_email(email))
        return self._limits.hit(
            conn, LimitPurpose.SIGN_IN_LINK_PER_EMAIL_ALL_CHURCHES, address, now=at, vault=vault
        )

    def process_sign_in_requests(self, conn: Conn, *, vault: KeyVault, at: datetime) -> int:
        tenant_id = _church(conn)
        key = lock_text(LockName.SIGN_IN_QUEUE, tenant_id)
        got = conn.execute(ADVISORY_TRY_LOCK, (key,)).fetchone()
        if not (got and got[0]):
            return 0  # another worker is on this church's queue
        try:
            done = 0
            for request in repo.queued_sign_in_requests(conn, tenant_id, at=at, limit=QUEUE_BATCH):
                try:
                    with conn.transaction():
                        self._process_request(conn, tenant_id, request, vault=vault, at=at)
                except Exception as exc:  # noqa: BLE001 - R2: one request never blocks the rest
                    self._request_failed(conn, tenant_id, request.id, exc, vault=vault, at=at)
                    continue
                done += 1
            return done
        finally:
            conn.execute(ADVISORY_UNLOCK, (key,))

    def _process_request(
        self,
        conn: Conn,
        tenant_id: TenantId,
        request: repo.QueuedRequest,
        *,
        vault: KeyVault,
        at: datetime,
    ) -> None:
        if at - request.requested_at < SIGN_IN_REQUEST_LIFETIME:
            if request.kind is SubjectKind.GIVER:
                giver_id = repo.giver_by_email_index(conn, tenant_id, request.email_bidx)
                if (
                    giver_id is not None
                    and self._givers.get_giver(conn, giver_id).status is GiverStatus.ACTIVE
                ):
                    self._send_link(
                        conn, tenant_id, giver_id=giver_id, user_id=None, vault=vault, at=at
                    )
            else:
                user = repo.user_by_email_index(conn, tenant_id, request.email_bidx)
                if user is not None:  # never a disabled one (the lookup leaves them out)
                    self._send_link(
                        conn, tenant_id, giver_id=None, user_id=user.id, vault=vault, at=at
                    )
        repo.finish_sign_in_request(conn, tenant_id, request.id, SignInRequestStatus.PROCESSED, at)

    def _request_failed(
        self,
        conn: Conn,
        tenant_id: TenantId,
        request_id: uuid.UUID,
        exc: Exception,
        *,
        vault: KeyVault,
        at: datetime,
    ) -> None:
        log.warning("sign-in request %s failed: %s", request_id, type(exc).__name__)
        state = self._stuck.record_failure(
            conn,
            kind=StuckKind.SIGN_IN_REQUEST,
            subject_id=str(request_id),
            error_code=error_code(exc),
            at=at,
        )
        if state.newly_set_aside:
            repo.finish_sign_in_request(
                conn, tenant_id, request_id, SignInRequestStatus.SET_ASIDE, at
            )
            self._alert(conn, AlertCode.ITEM_SET_ASIDE, str(request_id), vault=vault, at=at)

    def _send_link(
        self,
        conn: Conn,
        tenant_id: TenantId,
        *,
        giver_id: GiverId | None,
        user_id: UserId | None,
        vault: KeyVault,
        at: datetime,
    ) -> None:
        token = new_token()
        purpose = LoginPurpose.GIVER_SIGN_IN if giver_id is not None else LoginPurpose.USER_SIGN_IN
        # A new link retires every older unused one of the same person (hardening fix A item
        # 9): only the newest email signs in, so an old one left in an inbox is worth nothing.
        repo.use_up_links_of(conn, tenant_id, giver_id=giver_id, user_id=user_id, at=at)
        token_id = LoginTokenId(_uuid.uuid4())
        stored = self._stored(token)
        expires_at = at + LOGIN_LINK_LIFETIME
        bound = integrity_rows.login_token(
            token_id, token_hash=stored, purpose=purpose.value, giver_id=giver_id,
            user_id=user_id, created_at=at, expires_at=expires_at,
        )  # fmt: skip
        repo.insert_login_token(
            conn,
            tenant_id,
            token_id=token_id,
            token_hash=stored,
            purpose=purpose.value,
            giver_id=giver_id,
            user_id=user_id,
            at=at,
            expires_at=expires_at,
            row_mac=integrity_rows.mac(conn, tenant_id, bound, vault=self._vault, at=at),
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

    def _stored(self, token: str) -> bytes:
        """The stored form of a sign-in link's or a session's token: keyed by the vault, so
        the database alone cannot make one (CONFIRM N3; ``auth.tokens.token_mac``)."""
        return token_mac(self._vault, token)

    # --- Row MACs (fix-integrity items 1, 2; CONFIRM-2 X1) ------------------------------------

    def _row_ok(
        self,
        conn: Conn,
        tenant_id: TenantId,
        bound: integrity_rows.Bound,
        stored: bytes | None,
        at: datetime,
    ) -> bool:
        """Whether a row's MAC checks; a row that fails is recorded and alerted (once) and
        the caller refuses it."""
        if integrity_rows.checks(conn, tenant_id, bound, stored, vault=self._vault):
            return True

        def alert(conn: Conn, subject_id: str) -> None:
            self._alert(
                conn, AlertCode.INTEGRITY_FAILED, subject_id, vault=self._vault, at=at,
                to=RecipientKind.OFFICERS_AND_CONTACT,
            )  # fmt: skip

        integrity_events.hostile(conn, tenant_id, bound, vault=self._vault, at=at, alert=alert)
        return False

    def _as_signed(self, conn: Conn, tenant_id: TenantId, user_id: UserId, at: datetime) -> bool:
        """Whether the user's status and roles are what the church's manifest signed
        (CONFIRM-3 Y2, Y3: a role row deleted or put back, an earlier status replayed, show
        there and nowhere else). A difference is recorded and alerted; the user is refused."""
        try:
            manifest.check(
                conn, tenant_id, (f"users/{user_id}", f"roles/{user_id}/"), vault=self._vault
            )
        except manifest.Broken as broken:
            self._row_ok(conn, tenant_id, broken.bound, None, at)
            return False
        return True

    def _live(
        self, conn: Conn, tenant_id: TenantId, token: str, at: datetime
    ) -> repo.SessionRow | None:
        """The live session of this token whose row MAC checks (``None`` otherwise): a row
        written or changed by anyone but the program is no session (CONFIRM-2 X1)."""
        session = repo.live_session(conn, tenant_id, self._stored(token), at)
        if session is None:
            return None
        bound = integrity_rows.session(
            session.id, token_hash=session.token_hash, subject_kind=session.subject_kind.value,
            giver_id=session.giver_id, user_id=session.user_id, created_at=session.created_at,
            expires_at=session.expires_at, code_confirmed_at=session.code_confirmed_at,
            stepped_up_at=session.stepped_up_at,
        )  # fmt: skip
        return session if self._row_ok(conn, tenant_id, bound, session.row_mac, at) else None

    def _user_row(
        self, conn: Conn, tenant_id: TenantId, user_id: UserId, at: datetime
    ) -> repo.UserRow | None:
        """The user, if their row's MAC checks (their status is what the program wrote). A
        session or link names its user by a foreign key, so the row is there."""
        user = repo.user_by_id(conn, tenant_id, user_id)
        bound = integrity_rows.user(user_id, status=user.status.value if user else "")
        ok = user is not None and self._row_ok(conn, tenant_id, bound, user.row_mac, at)
        return user if ok else None

    def _seal_user(
        self, conn: Conn, tenant_id: TenantId, user_id: UserId, status: UserStatus, at: datetime
    ) -> None:
        """Write the MAC of the status the program just set."""
        bound = integrity_rows.user(user_id, status=status.value)
        repo.set_user_mac(
            conn, tenant_id, user_id,
            integrity_rows.mac(conn, tenant_id, bound, vault=self._vault, at=at),
        )  # fmt: skip

    def verified_roles(
        self, conn: Conn, tenant_id: TenantId, user_id: UserId, at: datetime
    ) -> frozenset[Role]:
        """The user's roles in effect at ``at`` whose rows' MACs check; a row that fails is
        no role (and is recorded and alerted)."""
        found: set[Role] = set()
        for row in repo.user_roles(conn, tenant_id, user_id, at):
            bound = integrity_rows.role(
                row.user_id, row.role, granted_at=row.granted_at, granted_by=row.granted_by,
                effective_at=row.effective_at,
            )  # fmt: skip
            if self._row_ok(conn, tenant_id, bound, row.row_mac, at):
                found.add(Role(row.role))
        return frozenset(found)

    def _alert(
        self,
        conn: Conn,
        alert: AlertCode,
        subject_id: str,
        *,
        vault: KeyVault,
        at: datetime,
        to: RecipientKind = RecipientKind.OFFICERS,
    ) -> None:
        self._enqueue_email(
            conn,
            kind=TemplateKind.OFFICER_ALERT,
            recipient=Recipient(to),
            params={"alert": alert.value, "subject_id": subject_id, "day": _day(at)},
            vault=vault,
            at=at,
        )

    # --- Using a link ----------------------------------------------------------------------

    def redeem_link(
        self,
        conn: Conn,
        *,
        token: str,
        expect: SubjectKind,
        at: datetime,
        previous_token: str | None = None,
    ) -> NewSession:
        tenant_id = _church(conn)
        if not is_token_shaped(token):
            raise NotFound("this sign-in link is not valid")
        found = repo.find_login_token(conn, tenant_id, self._stored(token), _PURPOSE_OF[expect], at)
        if found is None or not self._row_ok(
            conn, tenant_id,
            integrity_rows.login_token(
                found.id, token_hash=found.token_hash, purpose=found.purpose,
                giver_id=found.giver_id, user_id=found.user_id, created_at=found.created_at,
                expires_at=found.expires_at,
            ),
            found.row_mac, at,
        ):  # fmt: skip
            raise NotFound("this sign-in link is not valid")
        link = repo.use_login_token(conn, tenant_id, found, at)
        giver_id: GiverId | None = None
        user_id: UserId | None = None
        if link.kind is SubjectKind.GIVER:
            giver_id = GiverId(link.subject_id)
            if not repo.giver_is_active(conn, tenant_id, giver_id):
                raise NotFound("this sign-in link is not valid")
            lifetime = GIVER_SESSION_LIFETIME
        else:
            user_id = UserId(link.subject_id)
            user = self._user_row(conn, tenant_id, user_id, at)
            if user is None or user.status is UserStatus.DISABLED:
                raise NotFound("this sign-in link is not valid")
            lifetime = USER_SESSION_LIFETIME
        if previous_token is not None and is_token_shaped(previous_token):
            repo.revoke_session(conn, tenant_id, self._stored(previous_token), at)
        session_token = new_token()
        expires_at = at + lifetime
        session_id = SessionId(_uuid.uuid4())
        stored = self._stored(session_token)
        bound = integrity_rows.session(
            session_id, token_hash=stored, subject_kind=link.kind.value, giver_id=giver_id,
            user_id=user_id, created_at=at, expires_at=expires_at, code_confirmed_at=None,
            stepped_up_at=None,
        )  # fmt: skip
        repo.insert_session(
            conn,
            tenant_id,
            session_id=session_id,
            token_hash=stored,
            subject_kind=link.kind,
            giver_id=giver_id,
            user_id=user_id,
            at=at,
            expires_at=expires_at,
            row_mac=integrity_rows.mac(conn, tenant_id, bound, vault=self._vault, at=at),
        )
        return NewSession(
            session_id=session_id,
            subject_kind=link.kind,
            expires_at=expires_at,
            token=session_token,
        )

    def pending_user_for(self, conn: Conn, session_token: str, *, at: datetime) -> UserId | None:
        tenant_id = _church(conn)
        session = self._pending_session(conn, tenant_id, session_token, at)
        return None if session is None else UserId(session.subject_id)

    def _pending_session(
        self, conn: Conn, tenant_id: TenantId, token: str, at: datetime
    ) -> repo.SessionRow | None:
        if not is_token_shaped(token):
            return None
        session = self._live(conn, tenant_id, token, at)
        if (
            session is None
            or session.subject_kind is not SubjectKind.USER
            or session.code_confirmed_at is not None
            or at - session.created_at >= LOGIN_LINK_LIFETIME
        ):
            return None
        return session

    # --- Authenticator codes ---------------------------------------------------------------

    def enrol_totp(self, conn: Conn, session_token: str, *, vault: KeyVault, at: datetime) -> str:
        """Make and seal a new secret for the pending session's own ``invited`` user (review
        M3). ``NotFound`` without such a session; ``Conflict`` for a user who already has a
        working authenticator (replacing it would let whoever holds the email take the
        account: a lost one is reset by another officer). Again before the first code
        replaces the secret."""
        tenant_id = _church(conn)
        user_id = self.pending_user_for(conn, session_token, at=at)
        if user_id is None:
            raise NotFound("no sign-in in progress")
        user = repo.user_by_id(conn, tenant_id, user_id)
        if user is None or user.status is not UserStatus.INVITED:
            raise Conflict("this user already has an authenticator or is disabled")
        secret = totp_codes.new_secret()
        sealed = self._seal(
            secret.encode("ascii"),
            tenant_id=tenant_id,
            purpose=SealPurpose.USER_TOTP_SEED,
            vault=vault,
            conn=conn,
            bind=place(SealPurpose.USER_TOTP_SEED, user_id),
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
    ) -> NewSession | None:
        tenant_id = _church(conn)
        if not is_token_shaped(session_token):
            return None
        session = self._live(conn, tenant_id, session_token, at)
        if session is None or session.subject_kind is not SubjectKind.USER:
            return None
        user_id = UserId(session.subject_id)
        confirmed = session.code_confirmed_at is not None
        if confirmed and at - session.last_seen_at >= SESSION_IDLE_LIMIT:
            return None
        if not confirmed and at - session.created_at >= LOGIN_LINK_LIFETIME:
            return None
        # One code check per user at a time, so the look at the limit and the count of a wrong
        # code cannot be raced. Only wrong codes are counted (hardening fix A item 9, review
        # R3 F13): an officer doing several sensitive things in a row is not refused for it.
        conn.execute(
            "select pg_advisory_xact_lock(hashtextextended(%s, 0))",
            (lock_text_for_ref(LockName.TOTP_CHECK, tenant_id, str(user_id)),),
        )
        if not self._limits.allows(
            conn, LimitPurpose.TOTP_PER_USER, str(user_id), now=at, vault=vault
        ):
            return None
        user = self._user_row(conn, tenant_id, user_id, at)
        if user is None or user.status is UserStatus.DISABLED or user.totp_secret_sealed is None:
            return None
        if user.totp_locked_until is not None and at < user.totp_locked_until:
            return None
        secret = self._open(
            Sealed.decode(user.totp_secret_sealed),
            tenant_id=tenant_id,
            purpose=SealPurpose.USER_TOTP_SEED,
            vault=vault,
            conn=conn,
            bind=place(SealPurpose.USER_TOTP_SEED, user.id),
        ).decode("ascii")
        step = totp_codes.match_step(secret, code, at=at, last_step=user.totp_last_step)
        if step is None or not repo.advance_totp_step(conn, tenant_id, user.id, step, at):
            self._limits.hit(conn, LimitPurpose.TOTP_PER_USER, str(user_id), now=at, vault=vault)
            self._code_refused(conn, tenant_id, user.id, vault=vault, at=at)
            return None
        if user.status is UserStatus.INVITED and repo.activate_user(conn, tenant_id, user.id, at):
            self._seal_user(conn, tenant_id, user.id, UserStatus.ACTIVE, at)
        if not repo.revoke_session_by_id(conn, tenant_id, session.id, at):
            return None  # another request replaced this session first, with its own code
        new_token_text = new_token()
        new_id = SessionId(_uuid.uuid4())
        stored = self._stored(new_token_text)
        stepped_up_at = _stepped_up_at(
            at, step_up=step_up, signing_in=not confirmed, before=session.stepped_up_at
        )
        bound = integrity_rows.session(
            new_id, token_hash=stored, subject_kind=SubjectKind.USER.value, giver_id=None,
            user_id=user.id, created_at=at, expires_at=session.expires_at,
            code_confirmed_at=at, stepped_up_at=stepped_up_at,
        )  # fmt: skip
        repo.insert_confirmed_session(
            conn,
            tenant_id,
            session_id=new_id,
            token_hash=stored,
            user_id=user.id,
            at=at,
            expires_at=session.expires_at,
            stepped_up_at=stepped_up_at,
            row_mac=integrity_rows.mac(conn, tenant_id, bound, vault=self._vault, at=at),
        )
        self._audit(
            conn,
            actor=_system(tenant_id),
            action="sign_in.code_confirmed",
            subject=SubjectRef("user", str(user.id)),
            data={},
            occurred_at=at,
            vault=vault,
        )
        return NewSession(
            session_id=new_id,
            subject_kind=SubjectKind.USER,
            expires_at=session.expires_at,
            token=new_token_text,
        )

    def _code_refused(
        self, conn: Conn, tenant_id: TenantId, user_id: UserId, *, vault: KeyVault, at: datetime
    ) -> None:
        failures = repo.count_totp_failure(conn, tenant_id, user_id, at)
        subject = SubjectRef("user", str(user_id))
        self._audit(
            conn,
            actor=_system(tenant_id),
            action="sign_in.code_refused",
            subject=subject,
            data={"failures": failures},
            occurred_at=at,
            vault=vault,
        )
        until = at + TOTP_LOCKOUT
        if failures >= TOTP_FAILURES_BEFORE_LOCK and repo.lock_user(
            conn, tenant_id, user_id, threshold=TOTP_FAILURES_BEFORE_LOCK, until=until, at=at
        ):
            self._audit(
                conn,
                actor=_system(tenant_id),
                action="sign_in.locked",
                subject=subject,
                data={"until": format_instant(until), "failures": failures},
                occurred_at=at,
                vault=vault,
            )
            self._alert(conn, AlertCode.SIGN_IN_LOCKED, str(user_id), vault=vault, at=at)

    # --- Sessions --------------------------------------------------------------------------

    def principal_for(
        self, conn: Conn, tenant_id: TenantId, token: str, *, at: datetime
    ) -> Principal | None:
        if _church(conn) != tenant_id or not is_token_shaped(token):
            return None
        session = self._live(conn, tenant_id, token, at)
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
                session_id=session.id,
            )
        if session.code_confirmed_at is None or at - session.last_seen_at >= SESSION_IDLE_LIMIT:
            return None
        user = self._user_row(conn, tenant_id, UserId(session.subject_id), at)
        if user is None or user.status is not UserStatus.ACTIVE:
            return None
        if not self._as_signed(conn, tenant_id, user.id, at):
            return None
        roles = self.verified_roles(conn, tenant_id, user.id, at)
        repo.touch_session(conn, tenant_id, session.id, at)
        stepped = session.stepped_up_at
        return Principal(
            kind=PrincipalKind.USER,
            tenant_id=tenant_id,
            user_id=user.id,
            roles=roles,
            stepped_up=stepped is not None and stepped <= at < stepped + STEP_UP_MAX_AGE,
            session_id=session.id,
        )

    def sign_out(self, conn: Conn, token: str, *, at: datetime) -> None:
        tenant_id = _church(conn)
        if is_token_shaped(token):
            repo.revoke_session(conn, tenant_id, self._stored(token), at)

    def sign_out_everywhere(self, conn: Conn, principal: Principal, *, at: datetime) -> int:
        tenant_id = _church(conn)
        if principal.tenant_id != tenant_id:
            raise PermissionDenied("not this church's principal")
        if principal.kind not in {PrincipalKind.GIVER, PrincipalKind.USER}:
            raise InvalidInput("only givers and church users have sessions")
        return self._end_everything(
            conn, tenant_id, giver_id=principal.giver_id, user_id=principal.user_id, at=at
        )

    def _end_everything(
        self,
        conn: Conn,
        tenant_id: TenantId,
        *,
        giver_id: GiverId | None,
        user_id: UserId | None,
        at: datetime,
    ) -> int:
        """Revoke every session and use up every unused link of one person (review L1)."""
        repo.use_up_links_of(conn, tenant_id, giver_id=giver_id, user_id=user_id, at=at)
        return repo.revoke_sessions_of(conn, tenant_id, giver_id=giver_id, user_id=user_id, at=at)

    # --- Church users (P09 is the only writer of ``users``) --------------------------------

    def invite_user(
        self, conn: Conn, *, name: str, email: str, vault: KeyVault, at: datetime
    ) -> UserId:
        tenant_id = _church(conn)
        address = check_email(email)
        person = _check_name(name)
        # The index and its key version come from one call, under the shared key lock, so a
        # rotation cannot commit in between (review auth M5).
        self._share_keys(conn, tenant_id)
        bidx, version = self._index_versioned(
            address, tenant_id=tenant_id, purpose=IndexPurpose.USER_EMAIL, vault=vault, conn=conn
        )
        new_id = UserId(_uuid.uuid4())
        identity = self._seal(
            json.dumps({"name": person, "email": address}, separators=(",", ":")).encode(),
            tenant_id=tenant_id,
            purpose=SealPurpose.USER_IDENTITY,
            vault=vault,
            conn=conn,
            bind=place(SealPurpose.USER_IDENTITY, new_id),
        )
        made = repo.insert_user(
            conn,
            tenant_id,
            user_id=new_id,
            email_bidx=bidx,
            email_bidx_key_version=version,
            identity_sealed=identity.encode(),
            at=at,
        )
        if made is None:
            raise Conflict("the church already has a user with this email")
        user_id = made
        self._seal_user(conn, tenant_id, user_id, UserStatus.INVITED, at)
        as_giver, _ = self._index_versioned(
            address, tenant_id=tenant_id, purpose=IndexPurpose.GIVER_EMAIL, vault=vault, conn=conn
        )
        repo.set_giver_index(conn, tenant_id, user_id, bidx=as_giver, version=version)
        return user_id

    def fill_giver_indexes(self, conn: Conn, *, vault: KeyVault) -> int:
        """Index, as a giver's address would be, the address of every church user made before
        migration 0011 (R3 F5: the small-group rule leaves the church's own people out of its
        count). Run by the totals job before it counts; returns how many were filled."""
        tenant_id = _church(conn)
        missing = repo.users_without_giver_index(conn, tenant_id)
        if not missing:
            return 0
        self._share_keys(conn, tenant_id)
        for user_id, sealed in missing:
            identity = json.loads(
                self._open(
                    Sealed.decode(sealed), tenant_id=tenant_id,
                    purpose=SealPurpose.USER_IDENTITY, vault=vault, conn=conn,
                    bind=place(SealPurpose.USER_IDENTITY, user_id),
                )
            )  # fmt: skip
            bidx, version = self._index_versioned(
                str(identity["email"]), tenant_id=tenant_id, purpose=IndexPurpose.GIVER_EMAIL,
                vault=vault, conn=conn,
            )  # fmt: skip
            repo.set_giver_index(conn, tenant_id, user_id, bidx=bidx, version=version)
        return len(missing)

    def user_names(self, conn: Conn, *, decision: Decision, vault: KeyVault) -> dict[UserId, str]:
        tenant_id = _church(conn)
        require_decision_for(
            decision, tenant_id=tenant_id, actions=_PEOPLE_ACTIONS, kind=ResourceKind.USER
        )
        names: dict[UserId, str] = {}
        for user_id, sealed in conn.execute(_USER_IDENTITIES).fetchall():
            identity = json.loads(
                self._open(
                    Sealed.decode(bytes(sealed)),
                    tenant_id=tenant_id,
                    purpose=SealPurpose.USER_IDENTITY,
                    vault=vault,
                    conn=conn,
                    bind=place(SealPurpose.USER_IDENTITY, user_id),
                )
            )
            names[UserId(user_id)] = str(identity["name"])
        return names

    def disable_user(self, conn: Conn, user_id: UserId, *, at: datetime) -> None:
        tenant_id = _church(conn)
        if not repo.disable_user(conn, tenant_id, user_id, at):
            raise NotFound("no such user")
        self._seal_user(conn, tenant_id, user_id, UserStatus.DISABLED, at)
        self._end_everything(conn, tenant_id, giver_id=None, user_id=user_id, at=at)

    def reset_authenticator(
        self,
        conn: Conn,
        user_id: UserId,
        *,
        by: Principal,
        at: datetime,
    ) -> None:
        """As the contract says. The audit entry and the emails seal with the service's own
        key vault (``AuthService(vault=)``, required)."""
        keys = self._vault
        tenant_id = _church(conn)
        if by.tenant_id != tenant_id:
            raise PermissionDenied("not this church's principal")
        user = repo.user_by_id(conn, tenant_id, user_id)
        if user is None:
            raise NotFound("no such user")
        officers = repo.active_officers(conn, tenant_id, at)
        if by.kind is PrincipalKind.USER:
            if by.user_id == user_id:
                raise PermissionDenied("another officer resets your authenticator")
            if by.user_id not in officers or not by.stepped_up:
                raise PermissionDenied("an officer with a fresh code resets an authenticator")
            if Role.OFFICER in self.verified_roles(conn, tenant_id, user_id, at):
                # CONFIRM-2 X3: another officer's reset is a change everyone is told of, 24
                # hours before it takes effect (``ChurchAdmin.reset_officer``).
                raise PermissionDenied("an officer's authenticator is reset by a change")
        elif by.kind is PrincipalKind.OPERATOR:
            if officers != {user_id}:
                raise PermissionDenied("the operator resets only a church's only officer")
        else:
            raise PermissionDenied("an officer or the operator resets an authenticator")
        if user.status is UserStatus.DISABLED:
            raise Conflict("a disabled user is not reset")
        repo.reset_user(conn, tenant_id, user_id, at)
        self._seal_user(conn, tenant_id, user_id, UserStatus.INVITED, at)
        self._end_everything(conn, tenant_id, giver_id=None, user_id=user_id, at=at)
        by_operator = by.kind is PrincipalKind.OPERATOR
        seq = self._audit(
            conn,
            actor=by,
            action="user.authenticator_reset",
            subject=SubjectRef("user", str(user_id)),
            data={"by_operator": by_operator},
            occurred_at=at,
            vault=keys,
        )
        self._alert(conn, AlertCode.AUTHENTICATOR_RESET, str(user_id), vault=keys, at=at)
        if by_operator:
            self._enqueue_email(
                conn,
                kind=TemplateKind.OPERATOR_ACCESS_NOTICE,
                recipient=Recipient(RecipientKind.OFFICERS),
                params={"audit_seq": seq},
                vault=keys,
                at=at,
            )

    def purge_expired(self, conn: Conn, *, at: datetime) -> int:
        """Delete expired links, sessions that ended more than a day ago, sign-in requests
        finished more than a day ago (or never processed and long stale), and rate-limit
        buckets kept no longer (two of their own windows), whatever their key (review L2)."""
        tenant_id = _church(conn)
        return (
            repo.delete_expired_login_tokens(conn, tenant_id, at)
            + repo.delete_finished_sessions(conn, tenant_id, at - _PURGE_GRACE)
            + repo.delete_old_sign_in_requests(
                conn,
                tenant_id,
                finished_before=at - _PURGE_GRACE,
                queued_before=at - SIGN_IN_REQUEST_LIFETIME - _PURGE_GRACE,
            )
            + repo.delete_old_church_buckets(conn, tenant_id, at, at - KEEP_CHURCH_BUCKETS)
        )

    # --- Key rotation (decision 24) --------------------------------------------------------

    def reindexers(self) -> list[Reindexer]:
        return [
            UserEmailReindexer(open_sealed=self._open, blind_index_versioned=self._index_versioned),
            SignInRequestReindexer(),
        ]

    def resealers(self) -> list[Resealer]:
        return [
            UserColumnResealer(
                "identity_sealed",
                SealPurpose.USER_IDENTITY,
                seal=self._seal,
                open_sealed=self._open,
            ),
            UserColumnResealer(
                "totp_secret_sealed",
                SealPurpose.USER_TOTP_SEED,
                seal=self._seal,
                open_sealed=self._open,
            ),
        ]


def _stepped_up_at(
    at: datetime, *, step_up: bool, signing_in: bool, before: datetime | None
) -> datetime | None:
    """When the new session's step-up counts from. A step-up code: now, for
    ``STEP_UP_MAX_AGE``. The sign-in code: dated so that it lasts ``SIGN_IN_CODE_STEP_UP``
    only (hardening fix A item 9: the step-up is not demanded again within the same minute;
    review auth M6 still holds after that). Any other code keeps what the session had."""
    if step_up:
        return at
    if signing_in:
        return at - STEP_UP_MAX_AGE + SIGN_IN_CODE_STEP_UP
    return before


def _church(conn: Conn) -> TenantId:
    tenant_id = repo.transaction_church(conn)
    if tenant_id is None:
        raise InvalidInput("sign-in works only inside a church's transaction")
    return tenant_id


if TYPE_CHECKING:

    def _implements_the_contract(service: AuthService) -> AuthApi:
        """mypy checks here that ``AuthService`` is an ``AuthApi``."""
        return service
