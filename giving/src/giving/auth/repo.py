# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every SQL statement of the sign-in package (decision D4), in one place.

P09 is the only writer of ``users`` (not roles), ``login_tokens``, ``sessions``,
``sign_in_requests``, ``rate_buckets`` and ``rate_buckets_global``. It reads ``user_roles``,
``givers`` (``id`` by email index, ``status``) and ``tenants.slug``. Every statement runs in
the caller's transaction (``tenant_tx`` for church tables, ``service_tx`` for
``rate_buckets_global``); row-level security keeps each church to its own rows, and the
church tables' queries also name the church explicitly. No statement reads the database
clock: every time is passed in.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from psycopg import sql

from giving.contracts.states import LoginPurpose, SignInRequestStatus, SubjectKind, UserStatus
from giving.core.errors import DatabaseError, InvalidInput
from giving.core.ids import GiverId, LoginTokenId, SessionId, TenantId, UserId
from giving.db.pool import Conn


def _returned(row: tuple[Any, ...] | None) -> tuple[Any, ...]:
    """The row an INSERT ... RETURNING or a one-row SELECT gave back."""
    if row is None:
        raise DatabaseError("the statement returned no row")
    return row


# --- Which church this transaction is for ------------------------------------------------


def transaction_church(conn: Conn) -> TenantId | None:
    """The church ``tenant_tx`` set for this transaction, or ``None`` in a ``service_tx``.
    Read through the schema's own ``app_tenant_id()`` function; never set here."""
    row = conn.execute("select app_tenant_id()").fetchone()
    return None if row is None or row[0] is None else TenantId(row[0])


def is_service_transaction(conn: Conn) -> bool:
    row = conn.execute("select app_is_service()").fetchone()
    return bool(row and row[0])


def church_slug(conn: Conn, tenant_id: TenantId) -> str:
    # A church's own transaction always sees its own row (D31).
    row = conn.execute("select slug from tenants where id = %s", (tenant_id,)).fetchone()
    return str(_returned(row)[0])


# --- Users ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class UserRow:
    id: UserId
    status: UserStatus
    totp_secret_sealed: bytes | None
    totp_last_step: int | None
    totp_locked_until: datetime | None = None
    created_at: datetime | None = None
    row_mac: bytes | None = None


def _user(row: tuple[object, ...]) -> UserRow:
    secret = row[2]
    last = row[3]
    locked = row[4]
    created = row[5]
    mac = row[6]
    return UserRow(
        id=UserId(uuid.UUID(str(row[0]))),
        status=UserStatus(str(row[1])),
        totp_secret_sealed=bytes(secret) if isinstance(secret, (bytes, memoryview)) else None,
        totp_last_step=int(last) if isinstance(last, int) else None,
        totp_locked_until=locked if isinstance(locked, datetime) else None,
        created_at=created if isinstance(created, datetime) else None,
        row_mac=bytes(mac) if isinstance(mac, (bytes, memoryview)) else None,
    )


def user_by_email_index(conn: Conn, tenant_id: TenantId, email_bidx: bytes) -> UserRow | None:
    """The church's user with this email who is not disabled (at most one: migration 0003).
    A disabled account is never brought back; inviting the address again makes a new one."""
    row = conn.execute(
        "select id, status, totp_secret_sealed, totp_last_step, totp_locked_until, created_at,"
        " row_mac from users"
        " where tenant_id = %s and email_bidx = %s and status <> 'disabled'",
        (tenant_id, email_bidx),
    ).fetchone()
    return None if row is None else _user(row)


def user_by_id(conn: Conn, tenant_id: TenantId, user_id: UserId) -> UserRow | None:
    row = conn.execute(
        "select id, status, totp_secret_sealed, totp_last_step, totp_locked_until, created_at,"
        " row_mac from users"
        " where tenant_id = %s and id = %s",
        (tenant_id, user_id),
    ).fetchone()
    return None if row is None else _user(row)


def insert_user(
    conn: Conn,
    tenant_id: TenantId,
    *,
    user_id: UserId,
    email_bidx: bytes,
    email_bidx_key_version: int,
    identity_sealed: bytes,
    at: datetime,
) -> UserId | None:
    """A new ``invited`` user, or ``None`` if the church already has one with this email that
    is not disabled (a disabled one is never brought back: the new invitation is a fresh
    account, migration 0003)."""
    row = conn.execute(
        "insert into users (tenant_id, id, email_bidx, email_bidx_key_version, identity_sealed,"
        " status, created_at, updated_at) values (%s, %s, %s, %s, %s, 'invited', %s, %s)"
        " on conflict (tenant_id, email_bidx) where status <> 'disabled' do nothing returning id",
        (tenant_id, user_id, email_bidx, email_bidx_key_version, identity_sealed, at, at),
    ).fetchone()
    return None if row is None else UserId(row[0])


def set_totp_secret(
    conn: Conn, tenant_id: TenantId, user_id: UserId, sealed: bytes, at: datetime
) -> None:
    conn.execute(
        "update users set totp_secret_sealed = %s, updated_at = %s"
        " where tenant_id = %s and id = %s",
        (sealed, at, tenant_id, user_id),
    )


def advance_totp_step(
    conn: Conn, tenant_id: TenantId, user_id: UserId, step: int, at: datetime
) -> bool:
    """Record ``step`` as the last accepted one, only if it is greater than the stored one and
    the user is not disabled. Atomic: of two requests with the same code, the second finds
    the row already moved (READ COMMITTED re-checks the condition after the first commits)
    and gets ``False``; a ``disable_user`` that commits first makes it ``False`` too."""
    row = conn.execute(
        "update users set totp_last_step = %s, totp_failures = 0, updated_at = %s"
        " where tenant_id = %s and id = %s and status <> 'disabled'"
        " and (totp_last_step is null or totp_last_step < %s) returning id",
        (step, at, tenant_id, user_id, step),
    ).fetchone()
    return row is not None


def count_totp_failure(conn: Conn, tenant_id: TenantId, user_id: UserId, at: datetime) -> int:
    """One more wrong code in a row; returns how many there now are (decision 21)."""
    row = conn.execute(
        "update users set totp_failures = totp_failures + 1, updated_at = %s"
        " where tenant_id = %s and id = %s returning totp_failures",
        (at, tenant_id, user_id),
    ).fetchone()
    return int(_returned(row)[0])


def lock_user(
    conn: Conn,
    tenant_id: TenantId,
    user_id: UserId,
    *,
    threshold: int,
    until: datetime,
    at: datetime,
) -> bool:
    """Lock the user until ``until`` and start counting again, only if ``threshold`` wrong
    codes in a row have been counted (of two requests that both reach it, one locks)."""
    row = conn.execute(
        "update users set totp_locked_until = %s, totp_failures = 0, updated_at = %s"
        " where tenant_id = %s and id = %s and totp_failures >= %s returning id",
        (until, at, tenant_id, user_id, threshold),
    ).fetchone()
    return row is not None


def activate_user(conn: Conn, tenant_id: TenantId, user_id: UserId, at: datetime) -> bool:
    row = conn.execute(
        "update users set status = 'active', updated_at = %s"
        " where tenant_id = %s and id = %s and status = 'invited' returning id",
        (at, tenant_id, user_id),
    ).fetchone()
    return row is not None


def set_user_mac(conn: Conn, tenant_id: TenantId, user_id: UserId, row_mac: bytes) -> None:
    """The row MAC of the status the caller just wrote (``giving.integrity.rows.user``)."""
    conn.execute(
        "update users set row_mac = %s where tenant_id = %s and id = %s",
        (row_mac, tenant_id, user_id),
    )


def disable_user(conn: Conn, tenant_id: TenantId, user_id: UserId, at: datetime) -> bool:
    row = conn.execute(
        "update users set status = 'disabled', updated_at = %s"
        " where tenant_id = %s and id = %s returning id",
        (at, tenant_id, user_id),
    ).fetchone()
    return row is not None


def reset_user(conn: Conn, tenant_id: TenantId, user_id: UserId, at: datetime) -> None:
    """Back to ``invited`` with no authenticator and no lock (decision 23). The last accepted
    step is kept, so no code of the old authenticator, nor any earlier step, works again."""
    conn.execute(
        "update users set status = 'invited', totp_secret_sealed = null, totp_failures = 0,"
        " totp_locked_until = null, updated_at = %s where tenant_id = %s and id = %s",
        (at, tenant_id, user_id),
    )


@dataclass(frozen=True, slots=True)
class RoleRow:
    """One ``user_roles`` row with what its MAC binds."""

    user_id: UserId
    role: str
    granted_at: datetime
    granted_by: UserId | None
    effective_at: datetime
    row_mac: bytes | None


def user_roles(conn: Conn, tenant_id: TenantId, user_id: UserId, at: datetime) -> list[RoleRow]:
    """The roles in effect at ``at`` (a steward grant waits a day: decision 16), as stored;
    the caller checks each row's MAC."""
    rows = conn.execute(
        "select user_id, role, granted_at, granted_by, effective_at, row_mac from user_roles"
        " where tenant_id = %s and user_id = %s and effective_at <= %s",
        (tenant_id, user_id, at),
    ).fetchall()
    return [
        RoleRow(UserId(r[0]), str(r[1]), r[2], None if r[3] is None else UserId(r[3]), r[4],
                None if r[5] is None else bytes(r[5]))
        for r in rows
    ]  # fmt: skip


def active_officers(conn: Conn, tenant_id: TenantId, at: datetime) -> set[UserId]:
    """Every active user holding the officer role in effect at ``at``."""
    rows = conn.execute(
        "select u.id from users u join user_roles r"
        " on r.tenant_id = u.tenant_id and r.user_id = u.id"
        " where u.tenant_id = %s and u.status = 'active' and r.role = 'officer'"
        " and r.effective_at <= %s",
        (tenant_id, at),
    ).fetchall()
    return {UserId(r[0]) for r in rows}


# --- Givers (read only; P02 owns the table) -----------------------------------------------


def giver_by_email_index(conn: Conn, tenant_id: TenantId, email_bidx: bytes) -> GiverId | None:
    """The giver with this email index. ``GiversApi`` finds a giver only by the address,
    which the sign-in queue does not keep (contract problem, hand-back)."""
    row = conn.execute(
        "select id from givers where tenant_id = %s and email_bidx = %s", (tenant_id, email_bidx)
    ).fetchone()
    return None if row is None else GiverId(row[0])


def giver_is_active(conn: Conn, tenant_id: TenantId, giver_id: GiverId) -> bool:
    row = conn.execute(
        "select status = 'active' from givers where tenant_id = %s and id = %s",
        (tenant_id, giver_id),
    ).fetchone()
    return bool(row and row[0])


# --- The sign-in request queue (decision 22) ------------------------------------------------


@dataclass(frozen=True, slots=True)
class QueuedRequest:
    id: uuid.UUID
    kind: SubjectKind
    email_bidx: bytes
    requested_at: datetime


def insert_sign_in_request(
    conn: Conn,
    tenant_id: TenantId,
    *,
    kind: SubjectKind,
    email_bidx: bytes,
    email_bidx_key_version: int,
    at: datetime,
) -> None:
    conn.execute(
        "insert into sign_in_requests (tenant_id, kind, email_bidx, email_bidx_key_version,"
        " requested_at) values (%s, %s, %s, %s, %s)",
        (tenant_id, kind.value, email_bidx, email_bidx_key_version, at),
    )


def queued_sign_in_requests(
    conn: Conn, tenant_id: TenantId, *, at: datetime, limit: int
) -> list[QueuedRequest]:
    """The oldest queued requests made at or before ``at``."""
    rows = conn.execute(
        "select id, kind, email_bidx, requested_at from sign_in_requests"
        " where tenant_id = %s and status = 'queued' and requested_at <= %s"
        " order by requested_at, id limit %s",
        (tenant_id, at, limit),
    ).fetchall()
    return [QueuedRequest(r[0], SubjectKind(str(r[1])), bytes(r[2]), r[3]) for r in rows]


def finish_sign_in_request(
    conn: Conn,
    tenant_id: TenantId,
    request_id: uuid.UUID,
    status: SignInRequestStatus,
    at: datetime,
) -> None:
    conn.execute(
        "update sign_in_requests set status = %s, processed_at = %s"
        " where tenant_id = %s and id = %s and status = 'queued'",
        (status.value, at, tenant_id, request_id),
    )


def delete_old_sign_in_requests(
    conn: Conn, tenant_id: TenantId, *, finished_before: datetime, queued_before: datetime
) -> int:
    cur = conn.execute(
        "delete from sign_in_requests where tenant_id = %s and"
        " ((status <> 'queued' and processed_at <= %s)"
        " or (status = 'queued' and requested_at <= %s))",
        (tenant_id, finished_before, queued_before),
    )
    return cur.rowcount


def delete_requests_not_under(conn: Conn, tenant_id: TenantId, version: int) -> int:
    """Index rotation: requests whose index was made under another key version can never
    be matched again; they are dropped (the person asks again)."""
    cur = conn.execute(
        "delete from sign_in_requests where tenant_id = %s and email_bidx_key_version <> %s",
        (tenant_id, version),
    )
    return cur.rowcount


# --- Sign-in links ------------------------------------------------------------------------


def insert_login_token(
    conn: Conn,
    tenant_id: TenantId,
    *,
    token_id: LoginTokenId,
    token_hash: bytes,
    purpose: str,
    giver_id: GiverId | None,
    user_id: UserId | None,
    at: datetime,
    expires_at: datetime,
    row_mac: bytes,
) -> LoginTokenId:
    """A new sign-in link, with the row MAC the caller made for exactly these values
    (``giving.integrity.rows.login_token``)."""
    row = conn.execute(
        "insert into login_tokens (tenant_id, id, token_hash, purpose, giver_id, user_id,"
        " created_at, expires_at, row_mac) values (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
        " returning id",
        (tenant_id, token_id, token_hash, purpose, giver_id, user_id, at, expires_at, row_mac),
    ).fetchone()
    return LoginTokenId(_returned(row)[0])


@dataclass(frozen=True, slots=True)
class UsedLink:
    """Whose link it was: a giver's or a user's id (the database's CHECK ties the purpose
    to exactly one of the two)."""

    kind: SubjectKind
    subject_id: uuid.UUID


@dataclass(frozen=True, slots=True)
class LinkRow:
    """An unused, unexpired sign-in link as stored, with its row MAC."""

    id: LoginTokenId
    token_hash: bytes
    purpose: str
    giver_id: GiverId | None
    user_id: UserId | None
    created_at: datetime
    expires_at: datetime
    row_mac: bytes | None


def find_login_token(
    conn: Conn, tenant_id: TenantId, token_hash: bytes, purpose: LoginPurpose, at: datetime
) -> LinkRow | None:
    """The unused, unexpired link of this church with this token MAC made for ``purpose``,
    locked until the transaction ends (of two concurrent uses only the first finds it
    unused)."""
    row = conn.execute(
        "select id, token_hash, purpose, giver_id, user_id, created_at, expires_at, row_mac"
        " from login_tokens where tenant_id = %s and token_hash = %s and purpose = %s"
        " and used_at is null and expires_at > %s and created_at <= %s for update",
        (tenant_id, token_hash, purpose.value, at, at),
    ).fetchone()
    if row is None:
        return None
    return LinkRow(
        id=LoginTokenId(row[0]),
        token_hash=bytes(row[1]),
        purpose=str(row[2]),
        giver_id=row[3],
        user_id=row[4],
        created_at=row[5],
        expires_at=row[6],
        row_mac=None if row[7] is None else bytes(row[7]),
    )


def use_login_token(conn: Conn, tenant_id: TenantId, link: LinkRow, at: datetime) -> UsedLink:
    """Mark a link ``find_login_token`` found (and its MAC checked) used."""
    conn.execute(
        "update login_tokens set used_at = %s where tenant_id = %s and id = %s",
        (at, tenant_id, link.id),
    )
    if link.purpose == LoginPurpose.GIVER_SIGN_IN.value:
        return UsedLink(SubjectKind.GIVER, uuid.UUID(str(link.giver_id)))
    return UsedLink(SubjectKind.USER, uuid.UUID(str(link.user_id)))


def use_up_links_of(
    conn: Conn,
    tenant_id: TenantId,
    *,
    giver_id: GiverId | None,
    user_id: UserId | None,
    at: datetime,
) -> int:
    """Mark every unused link of one giver or one user used, so none of them signs in
    (sign out everywhere, disable, reset: review auth L1)."""
    column = "giver_id" if giver_id is not None else "user_id"
    subject = giver_id if giver_id is not None else user_id
    cur = conn.execute(
        sql.SQL(
            "update login_tokens set used_at = %s where tenant_id = %s and {} = %s"
            " and used_at is null and created_at <= %s"
        ).format(sql.Identifier(column)),
        (at, tenant_id, subject, at),
    )
    return cur.rowcount


def delete_expired_login_tokens(conn: Conn, tenant_id: TenantId, at: datetime) -> int:
    cur = conn.execute(
        "delete from login_tokens where tenant_id = %s and expires_at <= %s", (tenant_id, at)
    )
    return cur.rowcount


# --- Sessions -----------------------------------------------------------------------------


def insert_session(
    conn: Conn,
    tenant_id: TenantId,
    *,
    session_id: SessionId,
    token_hash: bytes,
    subject_kind: SubjectKind,
    giver_id: GiverId | None,
    user_id: UserId | None,
    at: datetime,
    expires_at: datetime,
    row_mac: bytes,
) -> SessionId:
    """A new session, with the row MAC the caller made for exactly these values
    (``giving.integrity.rows.session``)."""
    row = conn.execute(
        "insert into sessions (tenant_id, id, token_hash, subject_kind, giver_id, user_id,"
        " created_at, expires_at, last_seen_at, row_mac)"
        " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) returning id",
        (tenant_id, session_id, token_hash, subject_kind.value, giver_id, user_id, at,
         expires_at, at, row_mac),
    ).fetchone()  # fmt: skip
    return SessionId(_returned(row)[0])


def insert_confirmed_session(
    conn: Conn,
    tenant_id: TenantId,
    *,
    session_id: SessionId,
    token_hash: bytes,
    user_id: UserId,
    at: datetime,
    expires_at: datetime,
    stepped_up_at: datetime | None,
    row_mac: bytes,
) -> SessionId:
    """The session that replaces a user's session when a code is confirmed (decision 20):
    a new token, ``code_confirmed_at`` now, the old session's end."""
    row = conn.execute(
        "insert into sessions (tenant_id, id, token_hash, subject_kind, user_id, created_at,"
        " expires_at, last_seen_at, code_confirmed_at, stepped_up_at, row_mac)"
        " values (%s, %s, %s, 'user', %s, %s, %s, %s, %s, %s, %s) returning id",
        (tenant_id, session_id, token_hash, user_id, at, expires_at, at, at, stepped_up_at,
         row_mac),
    ).fetchone()  # fmt: skip
    return SessionId(_returned(row)[0])


@dataclass(frozen=True, slots=True)
class SessionRow:
    id: SessionId
    subject_kind: SubjectKind
    subject_id: uuid.UUID  # the giver's or the user's id, as subject_kind says
    created_at: datetime
    expires_at: datetime
    last_seen_at: datetime
    stepped_up_at: datetime | None
    code_confirmed_at: datetime | None = None
    token_hash: bytes = b""
    giver_id: GiverId | None = None
    user_id: UserId | None = None
    row_mac: bytes | None = None


def live_session(
    conn: Conn, tenant_id: TenantId, token_hash: bytes, at: datetime
) -> SessionRow | None:
    """The unrevoked, unexpired session with this token hash in this church, made at or
    before ``at``, with what its row MAC binds."""
    row = conn.execute(
        "select id, subject_kind, giver_id, user_id, created_at, expires_at, last_seen_at,"
        " stepped_up_at, code_confirmed_at, token_hash, row_mac from sessions"
        " where tenant_id = %s and token_hash = %s and revoked_at is null and expires_at > %s"
        " and created_at <= %s",
        (tenant_id, token_hash, at, at),
    ).fetchone()
    if row is None:
        return None
    return SessionRow(
        id=SessionId(row[0]),
        subject_kind=SubjectKind(str(row[1])),
        subject_id=row[2] if row[2] is not None else row[3],
        created_at=row[4],
        expires_at=row[5],
        last_seen_at=row[6],
        stepped_up_at=row[7],
        code_confirmed_at=row[8],
        token_hash=bytes(row[9]),
        giver_id=row[2],
        user_id=row[3],
        row_mac=None if row[10] is None else bytes(row[10]),
    )


def touch_session(conn: Conn, tenant_id: TenantId, session_id: SessionId, at: datetime) -> None:
    conn.execute(
        "update sessions set last_seen_at = greatest(last_seen_at, %s)"
        " where tenant_id = %s and id = %s",
        (at, tenant_id, session_id),
    )


def revoke_session(conn: Conn, tenant_id: TenantId, token_hash: bytes, at: datetime) -> int:
    cur = conn.execute(
        "update sessions set revoked_at = %s"
        " where tenant_id = %s and token_hash = %s and revoked_at is null",
        (at, tenant_id, token_hash),
    )
    return cur.rowcount


def revoke_session_by_id(
    conn: Conn, tenant_id: TenantId, session_id: SessionId, at: datetime
) -> bool:
    """Revoke one session, only if it is still live: of two requests that both confirmed a
    code on it, only one replaces it."""
    row = conn.execute(
        "update sessions set revoked_at = %s"
        " where tenant_id = %s and id = %s and revoked_at is null returning id",
        (at, tenant_id, session_id),
    ).fetchone()
    return row is not None


def revoke_sessions_of(
    conn: Conn,
    tenant_id: TenantId,
    *,
    giver_id: GiverId | None,
    user_id: UserId | None,
    at: datetime,
) -> int:
    """Revoke every unrevoked session of one giver or one user (expired ones too, so that
    nothing of theirs is left that could be brought back)."""
    column = "giver_id" if giver_id is not None else "user_id"
    subject = giver_id if giver_id is not None else user_id
    cur = conn.execute(
        sql.SQL(
            "update sessions set revoked_at = %s"
            " where tenant_id = %s and {} = %s and revoked_at is null"
        ).format(sql.Identifier(column)),
        (at, tenant_id, subject),
    )
    return cur.rowcount


def delete_finished_sessions(conn: Conn, tenant_id: TenantId, before: datetime) -> int:
    cur = conn.execute(
        "delete from sessions where tenant_id = %s and (expires_at <= %s or revoked_at <= %s)",
        (tenant_id, before, before),
    )
    return cur.rowcount


# --- Key rotation of users' columns (decision 24) -----------------------------------------

USER_SEALED_COLUMNS: Final = frozenset({"identity_sealed", "totp_secret_sealed"})


def _sealed_column(column: str) -> sql.Identifier:
    if column not in USER_SEALED_COLUMNS:
        raise InvalidInput("not a sealed column of users")
    return sql.Identifier(column)


def users_sealed_below(
    conn: Conn,
    tenant_id: TenantId,
    column: str,
    *,
    version: int,
    after: uuid.UUID | None,
    limit: int,
) -> list[tuple[UserId, bytes]]:
    """``(id, sealed bytes)`` of users whose ``column`` is sealed under a key version below
    ``version``, in id order after ``after``."""
    rows = conn.execute(
        sql.SQL(
            "select id, {c} from users where tenant_id = %s and {c} is not null"
            " and (sealed_key_version({c}) < %s or get_byte({c}, 0) = 1)"
            " and (%s::uuid is null or id > %s::uuid)"
            " order by id limit %s"
        ).format(c=_sealed_column(column)),
        (tenant_id, version, after, after, limit),
    ).fetchall()
    return [(UserId(r[0]), bytes(r[1])) for r in rows]


def replace_sealed(
    conn: Conn, tenant_id: TenantId, column: str, user_id: UserId, old: bytes, new: bytes
) -> bool:
    """Compare and swap: write ``new`` only if the column still holds ``old``."""
    row = conn.execute(
        sql.SQL(
            "update users set {c} = %s where tenant_id = %s and id = %s and {c} = %s returning id"
        ).format(c=_sealed_column(column)),
        (new, tenant_id, user_id, old),
    ).fetchone()
    return row is not None


def users_indexed_not_under(
    conn: Conn, tenant_id: TenantId, version: int
) -> list[tuple[UserId, bytes, bytes]]:
    """``(id, email index, sealed identity)`` of users indexed under another key version, or
    whose address as a giver's (``giver_email_bidx``, migration 0011) is."""
    rows = conn.execute(
        "select id, email_bidx, identity_sealed from users"
        " where tenant_id = %s and (email_bidx_key_version <> %s"
        " or giver_email_bidx_key_version is distinct from %s) order by id",
        (tenant_id, version, version),
    ).fetchall()
    return [(UserId(r[0]), bytes(r[1]), bytes(r[2])) for r in rows]


def replace_email_index(
    conn: Conn,
    tenant_id: TenantId,
    user_id: UserId,
    *,
    old: bytes,
    new: bytes,
    version: int,
) -> bool:
    row = conn.execute(
        "update users set email_bidx = %s, email_bidx_key_version = %s"
        " where tenant_id = %s and id = %s and email_bidx = %s returning id",
        (new, version, tenant_id, user_id, old),
    ).fetchone()
    return row is not None


def set_giver_index(
    conn: Conn, tenant_id: TenantId, user_id: UserId, *, bidx: bytes, version: int
) -> None:
    """The user's address as a giver's would be indexed (R3 F5, migration 0011), so the
    small-group rule can leave the church's own people out of its count."""
    conn.execute(
        "update users set giver_email_bidx = %s, giver_email_bidx_key_version = %s"
        " where tenant_id = %s and id = %s",
        (bidx, version, tenant_id, user_id),
    )


def users_without_giver_index(conn: Conn, tenant_id: TenantId) -> list[tuple[UserId, bytes]]:
    """``(id, sealed identity)`` of users made before migration 0011's giver index."""
    rows = conn.execute(
        "select id, identity_sealed from users where tenant_id = %s"
        " and giver_email_bidx is null order by id",
        (tenant_id,),
    ).fetchall()
    return [(UserId(r[0]), bytes(r[1])) for r in rows]


# --- Rate-limit buckets -------------------------------------------------------------------


def hit_church_bucket(
    conn: Conn,
    tenant_id: TenantId,
    key: bytes,
    window_start: datetime,
    expired_before: datetime,
    keep_until: datetime,
) -> int:
    conn.execute(
        "delete from rate_buckets where tenant_id = %s and bucket_key = %s and window_start < %s",
        (tenant_id, key, expired_before),
    )
    row = conn.execute(
        "insert into rate_buckets (tenant_id, bucket_key, window_start, hits, keep_until)"
        " values (%s, %s, %s, 1, %s) on conflict (tenant_id, bucket_key, window_start)"
        " do update set hits = rate_buckets.hits + 1 returning hits",
        (tenant_id, key, window_start, keep_until),
    ).fetchone()
    return int(_returned(row)[0])


def church_bucket_hits(conn: Conn, tenant_id: TenantId, key: bytes, window_start: datetime) -> int:
    row = conn.execute(
        "select hits from rate_buckets where tenant_id = %s and bucket_key = %s"
        " and window_start = %s",
        (tenant_id, key, window_start),
    ).fetchone()
    return 0 if row is None else int(row[0])


def global_bucket_hits(conn: Conn, key: bytes, window_start: datetime) -> int:
    row = conn.execute(
        "select hits from rate_buckets_global where bucket_key = %s and window_start = %s",
        (key, window_start),
    ).fetchone()
    return 0 if row is None else int(row[0])


def hit_global_bucket(
    conn: Conn, key: bytes, window_start: datetime, expired_before: datetime, keep_until: datetime
) -> int:
    conn.execute(
        "delete from rate_buckets_global where bucket_key = %s and window_start < %s",
        (key, expired_before),
    )
    row = conn.execute(
        "insert into rate_buckets_global (bucket_key, window_start, hits, keep_until)"
        " values (%s, %s, 1, %s) on conflict (bucket_key, window_start)"
        " do update set hits = rate_buckets_global.hits + 1 returning hits",
        (key, window_start, keep_until),
    ).fetchone()
    return int(_returned(row)[0])


def delete_old_church_buckets(
    conn: Conn, tenant_id: TenantId, at: datetime, unmarked_before: datetime
) -> int:
    """Every church bucket kept no longer (its ``keep_until`` passed at ``at``), whatever
    its key (review auth L2: keys an attacker chose are never hit again, so they are never
    cleared on a hit); a bucket written before migration 0007 has no ``keep_until`` and goes
    once its window started before ``unmarked_before``."""
    cur = conn.execute(
        "delete from rate_buckets where tenant_id = %s and (keep_until <= %s"
        " or (keep_until is null and window_start < %s))",
        (tenant_id, at, unmarked_before),
    )
    return cur.rowcount


def delete_old_global_buckets(conn: Conn, at: datetime, unmarked_before: datetime) -> int:
    cur = conn.execute(
        "delete from rate_buckets_global where keep_until <= %s"
        " or (keep_until is null and window_start < %s)",
        (at, unmarked_before),
    )
    return cur.rowcount
