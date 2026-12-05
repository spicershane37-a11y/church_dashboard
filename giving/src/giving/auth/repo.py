# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every SQL statement of the sign-in package (decision D4), in one place.

P09 is the only writer of ``users`` (not roles), ``login_tokens``, ``sessions``,
``rate_buckets`` and ``rate_buckets_global``. It reads ``user_roles``, ``givers.status``,
``tenants.slug`` and the current index key version in ``tenant_keys``. Every statement runs
in the caller's transaction (``tenant_tx`` for church tables, ``service_tx`` for
``rate_buckets_global``); row-level security keeps each church to its own rows, and the
church tables' queries also name the church explicitly. No statement reads the database
clock: every time is passed in.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from giving.contracts.states import LoginPurpose, SubjectKind, UserStatus
from giving.core.errors import DatabaseError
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


def current_index_key_version(conn: Conn, tenant_id: TenantId) -> int | None:
    row = conn.execute(
        "select max(version) from tenant_keys"
        " where tenant_id = %s and kind = 'index' and retired_at is null",
        (tenant_id,),
    ).fetchone()
    return None if row is None or row[0] is None else int(row[0])


# --- Users ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class UserRow:
    id: UserId
    status: UserStatus
    totp_secret_sealed: bytes | None
    totp_last_step: int | None


def _user(row: tuple[object, ...]) -> UserRow:
    secret = row[2]
    last = row[3]
    return UserRow(
        id=UserId(uuid.UUID(str(row[0]))),
        status=UserStatus(str(row[1])),
        totp_secret_sealed=bytes(secret) if isinstance(secret, (bytes, memoryview)) else None,
        totp_last_step=int(last) if isinstance(last, int) else None,
    )


def user_by_email_index(conn: Conn, tenant_id: TenantId, email_bidx: bytes) -> UserRow | None:
    row = conn.execute(
        "select id, status, totp_secret_sealed, totp_last_step from users"
        " where tenant_id = %s and email_bidx = %s",
        (tenant_id, email_bidx),
    ).fetchone()
    return None if row is None else _user(row)


def user_by_id(conn: Conn, tenant_id: TenantId, user_id: UserId) -> UserRow | None:
    row = conn.execute(
        "select id, status, totp_secret_sealed, totp_last_step from users"
        " where tenant_id = %s and id = %s",
        (tenant_id, user_id),
    ).fetchone()
    return None if row is None else _user(row)


def insert_user(
    conn: Conn,
    tenant_id: TenantId,
    *,
    email_bidx: bytes,
    email_bidx_key_version: int,
    identity_sealed: bytes,
    at: datetime,
) -> UserId | None:
    """A new ``invited`` user, or ``None`` if the church already has one with this email."""
    row = conn.execute(
        "insert into users (tenant_id, email_bidx, email_bidx_key_version, identity_sealed,"
        " status, created_at, updated_at) values (%s, %s, %s, %s, 'invited', %s, %s)"
        " on conflict (tenant_id, email_bidx) do nothing returning id",
        (tenant_id, email_bidx, email_bidx_key_version, identity_sealed, at, at),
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
    """Record ``step`` as the last accepted one, only if it is greater than the stored one.
    Atomic: of two requests with the same code, the second finds the row already moved
    (READ COMMITTED re-checks the condition after the first commits) and gets ``False``."""
    row = conn.execute(
        "update users set totp_last_step = %s, updated_at = %s"
        " where tenant_id = %s and id = %s and status <> 'disabled'"
        " and (totp_last_step is null or totp_last_step < %s) returning id",
        (step, at, tenant_id, user_id, step),
    ).fetchone()
    return row is not None


def activate_user(conn: Conn, tenant_id: TenantId, user_id: UserId, at: datetime) -> None:
    conn.execute(
        "update users set status = 'active', updated_at = %s"
        " where tenant_id = %s and id = %s and status = 'invited'",
        (at, tenant_id, user_id),
    )


def disable_user(conn: Conn, tenant_id: TenantId, user_id: UserId, at: datetime) -> bool:
    row = conn.execute(
        "update users set status = 'disabled', updated_at = %s"
        " where tenant_id = %s and id = %s returning id",
        (at, tenant_id, user_id),
    ).fetchone()
    return row is not None


def user_roles(conn: Conn, tenant_id: TenantId, user_id: UserId) -> list[str]:
    rows = conn.execute(
        "select role from user_roles where tenant_id = %s and user_id = %s",
        (tenant_id, user_id),
    ).fetchall()
    return [str(r[0]) for r in rows]


def giver_is_active(conn: Conn, tenant_id: TenantId, giver_id: GiverId) -> bool:
    row = conn.execute(
        "select status = 'active' from givers where tenant_id = %s and id = %s",
        (tenant_id, giver_id),
    ).fetchone()
    return bool(row and row[0])


# --- Sign-in links ------------------------------------------------------------------------


def insert_login_token(
    conn: Conn,
    tenant_id: TenantId,
    *,
    token_hash: bytes,
    purpose: str,
    giver_id: GiverId | None,
    user_id: UserId | None,
    at: datetime,
    expires_at: datetime,
) -> LoginTokenId:
    row = conn.execute(
        "insert into login_tokens (tenant_id, token_hash, purpose, giver_id, user_id,"
        " created_at, expires_at) values (%s, %s, %s, %s, %s, %s, %s) returning id",
        (tenant_id, token_hash, purpose, giver_id, user_id, at, expires_at),
    ).fetchone()
    return LoginTokenId(_returned(row)[0])


@dataclass(frozen=True, slots=True)
class UsedLink:
    """Whose link it was: a giver's or a user's id (the database's CHECK ties the purpose
    to exactly one of the two)."""

    kind: SubjectKind
    subject_id: uuid.UUID


def use_login_token(
    conn: Conn, tenant_id: TenantId, token_hash: bytes, at: datetime
) -> UsedLink | None:
    """Mark the link used, once: only an unused, unexpired link of this church matches, and
    of two concurrent uses only the first does."""
    row = conn.execute(
        "update login_tokens set used_at = %s"
        " where tenant_id = %s and token_hash = %s and used_at is null"
        " and expires_at > %s and created_at <= %s"
        " returning purpose, giver_id, user_id",
        (at, tenant_id, token_hash, at, at),
    ).fetchone()
    if row is None:
        return None
    if row[0] == LoginPurpose.GIVER_SIGN_IN.value:
        return UsedLink(SubjectKind.GIVER, row[1])
    return UsedLink(SubjectKind.USER, row[2])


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
    token_hash: bytes,
    subject_kind: SubjectKind,
    giver_id: GiverId | None,
    user_id: UserId | None,
    at: datetime,
    expires_at: datetime,
) -> SessionId:
    row = conn.execute(
        "insert into sessions (tenant_id, token_hash, subject_kind, giver_id, user_id,"
        " created_at, expires_at, last_seen_at) values (%s, %s, %s, %s, %s, %s, %s, %s)"
        " returning id",
        (tenant_id, token_hash, subject_kind.value, giver_id, user_id, at, expires_at, at),
    ).fetchone()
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


def live_session(
    conn: Conn, tenant_id: TenantId, token_hash: bytes, at: datetime
) -> SessionRow | None:
    """The unrevoked, unexpired session with this token hash in this church."""
    row = conn.execute(
        "select id, subject_kind, giver_id, user_id, created_at, expires_at, last_seen_at,"
        " stepped_up_at from sessions where tenant_id = %s and token_hash = %s"
        " and revoked_at is null and expires_at > %s and created_at <= %s",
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
    )


def touch_session(conn: Conn, tenant_id: TenantId, session_id: SessionId, at: datetime) -> None:
    conn.execute(
        "update sessions set last_seen_at = greatest(last_seen_at, %s)"
        " where tenant_id = %s and id = %s",
        (at, tenant_id, session_id),
    )


def mark_stepped_up(conn: Conn, tenant_id: TenantId, session_id: SessionId, at: datetime) -> None:
    conn.execute(
        # FIX-PHASE(auth): set code_confirmed_at on the first code only, stepped_up_at only
        # for step_up=True, and replace the token (decision 20, review M2/M6). Until then
        # both are set together, as before (migration 0002 needs a confirmed code first).
        "update sessions set stepped_up_at = %s, code_confirmed_at = coalesce(code_confirmed_at,"
        " %s), last_seen_at = greatest(last_seen_at, %s) where tenant_id = %s and id = %s",
        (at, at, at, tenant_id, session_id),
    )


def revoke_session(conn: Conn, tenant_id: TenantId, token_hash: bytes, at: datetime) -> int:
    cur = conn.execute(
        "update sessions set revoked_at = %s"
        " where tenant_id = %s and token_hash = %s and revoked_at is null",
        (at, tenant_id, token_hash),
    )
    return cur.rowcount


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
    if giver_id is not None:
        cur = conn.execute(
            "update sessions set revoked_at = %s"
            " where tenant_id = %s and giver_id = %s and revoked_at is null",
            (at, tenant_id, giver_id),
        )
    else:
        cur = conn.execute(
            "update sessions set revoked_at = %s"
            " where tenant_id = %s and user_id = %s and revoked_at is null",
            (at, tenant_id, user_id),
        )
    return cur.rowcount


def delete_finished_sessions(conn: Conn, tenant_id: TenantId, before: datetime) -> int:
    cur = conn.execute(
        "delete from sessions where tenant_id = %s and (expires_at <= %s or revoked_at <= %s)",
        (tenant_id, before, before),
    )
    return cur.rowcount


# --- Rate-limit buckets -------------------------------------------------------------------


def hit_church_bucket(
    conn: Conn, tenant_id: TenantId, key: bytes, window_start: datetime, expired_before: datetime
) -> int:
    conn.execute(
        "delete from rate_buckets where tenant_id = %s and bucket_key = %s and window_start < %s",
        (tenant_id, key, expired_before),
    )
    row = conn.execute(
        "insert into rate_buckets (tenant_id, bucket_key, window_start, hits)"
        " values (%s, %s, %s, 1) on conflict (tenant_id, bucket_key, window_start)"
        " do update set hits = rate_buckets.hits + 1 returning hits",
        (tenant_id, key, window_start),
    ).fetchone()
    return int(_returned(row)[0])


def hit_global_bucket(
    conn: Conn, key: bytes, window_start: datetime, expired_before: datetime
) -> int:
    conn.execute(
        "delete from rate_buckets_global where bucket_key = %s and window_start < %s",
        (key, expired_before),
    )
    row = conn.execute(
        "insert into rate_buckets_global (bucket_key, window_start, hits)"
        " values (%s, %s, 1) on conflict (bucket_key, window_start)"
        " do update set hits = rate_buckets_global.hits + 1 returning hits",
        (key, window_start),
    ).fetchone()
    return int(_returned(row)[0])
