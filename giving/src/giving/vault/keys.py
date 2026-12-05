# SPDX-License-Identifier: AGPL-3.0-or-later
"""A church's data keys: the only code that reads or writes ``tenant_keys`` (P02).

Each church has two key families (``DataKeyKind``): ``seal`` (AES-256-GCM) and ``index``
(HMAC-SHA256). Each family is versioned. The **current** key of a family is its highest
version that is not retired; it seals or indexes everything new. A retired key still opens
what it sealed: append-only tables (authorizations, the audit log, statements) can never be
re-sealed, so an old seal key is needed for as long as they are kept.

Keys are stored only wrapped by the ``KeyVault``. Unwrapped keys live in local variables for
the length of one call and are never cached, returned to other packages, or logged.

Every change to a church's keys takes a transaction-level advisory lock for that church
(``giving.vault.keys:<tenant uuid>``), so two workers can never both make "version 2".
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Final

from giving.contracts.states import DataKeyKind
from giving.contracts.vault import KeyVault, WrappedKey
from giving.core.errors import NotFound
from giving.core.ids import TenantId
from giving.db.pool import Conn
from giving.vault.crypto import new_data_key

KEYS_LOCK_NAME: Final = "giving.vault.keys"
"""Advisory lock name (with ``:<tenant uuid>``) held while a church's keys change. No other
package may use it."""

_LOCK = "select pg_advisory_xact_lock(hashtextextended(%s, 0))"
_SHARE = "select pg_advisory_xact_lock_shared(hashtextextended(%s, 0))"


class NoDataKey(NotFound):
    """The church has no data key of that family or version. A new church gets its first
    keys from ``ensure_church_keys``."""


@dataclass(frozen=True, slots=True)
class DataKeyInfo:
    """One ``tenant_keys`` row, without the key."""

    kind: DataKeyKind
    version: int
    kek_id: str
    kek_version: int
    created_at: datetime
    retired_at: datetime | None
    wrapped: WrappedKey = field(repr=False)


def lock_church_keys(conn: Conn, tenant_id: TenantId) -> None:
    """Hold the church's key lock, exclusively, until the transaction ends: taken by
    everything that adds a key or rewrites sealed values or blind indexes."""
    conn.execute(_LOCK, (f"{KEYS_LOCK_NAME}:{tenant_id}",))


def share_church_keys(conn: Conn, tenant_id: TenantId) -> None:
    """Hold the church's key lock in shared mode until the transaction ends: taken by code
    that computes a blind index or seal with the current key and then stores or looks it
    up, so that a rotation cannot commit in between and leave a row under a retired key."""
    conn.execute(_SHARE, (f"{KEYS_LOCK_NAME}:{tenant_id}",))


def list_keys(conn: Conn, tenant_id: TenantId) -> list[DataKeyInfo]:
    """Every data key of the church, by family then version."""
    rows = conn.execute(
        "select kind, version, kek_id, kek_version, wrapped_key, created_at, retired_at"
        " from tenant_keys where tenant_id = %s order by kind, version",
        (tenant_id,),
    ).fetchall()
    return [
        DataKeyInfo(
            kind=DataKeyKind(kind),
            version=version,
            kek_id=kek_id,
            kek_version=kek_version,
            created_at=created_at,
            retired_at=retired_at,
            wrapped=WrappedKey(kek_id=kek_id, kek_version=kek_version, blob=bytes(blob)),
        )
        for kind, version, kek_id, kek_version, blob, created_at, retired_at in rows
    ]


def current_version(conn: Conn, tenant_id: TenantId, kind: DataKeyKind) -> int | None:
    """The version that seals or indexes new values, or ``None`` if the church has none."""
    row = conn.execute(
        "select max(version) from tenant_keys"
        " where tenant_id = %s and kind = %s and retired_at is null",
        (tenant_id, kind.value),
    ).fetchone()
    return None if row is None else row[0]


def load_key(
    conn: Conn, tenant_id: TenantId, kind: DataKeyKind, version: int, *, vault: KeyVault
) -> bytes:
    """Unwrap one data key. ``NoDataKey`` if this church has no such key (including when
    ``conn`` is another church's transaction: row security hides the row)."""
    row = conn.execute(
        "select kek_id, kek_version, wrapped_key from tenant_keys"
        " where tenant_id = %s and kind = %s and version = %s",
        (tenant_id, kind.value, version),
    ).fetchone()
    if row is None:
        raise NoDataKey("the church has no such data key")
    kek_id, kek_version, blob = row
    return vault.unwrap(
        WrappedKey(kek_id=kek_id, kek_version=kek_version, blob=bytes(blob)), tenant_id
    )


def current_key(
    conn: Conn, tenant_id: TenantId, kind: DataKeyKind, *, vault: KeyVault
) -> tuple[int, bytes]:
    """The current version of a family and its unwrapped key."""
    version = current_version(conn, tenant_id, kind)
    if version is None:
        raise NoDataKey("the church has no data key yet")
    return version, load_key(conn, tenant_id, kind, version, vault=vault)


def _insert_key(
    conn: Conn,
    tenant_id: TenantId,
    kind: DataKeyKind,
    version: int,
    *,
    vault: KeyVault,
    at: datetime,
) -> None:
    wrapped = vault.wrap(new_data_key(), tenant_id)
    conn.execute(
        "insert into tenant_keys (tenant_id, kind, version, kek_id, kek_version, wrapped_key,"
        " created_at) values (%s, %s, %s, %s, %s, %s, %s)",
        (tenant_id, kind.value, version, wrapped.kek_id, wrapped.kek_version, wrapped.blob, at),
    )


def ensure_church_keys(conn: Conn, tenant_id: TenantId, *, vault: KeyVault, at: datetime) -> None:
    """Give the church version 1 of each key family it does not have yet. Safe to call any
    number of times and from several workers at once. Takes the exclusive lock only when a
    family is missing, so once the church has its keys it costs one query."""
    row = conn.execute(
        "select count(distinct kind) from tenant_keys where tenant_id = %s", (tenant_id,)
    ).fetchone()
    (families,) = row or (0,)
    if families == len(DataKeyKind):
        return
    lock_church_keys(conn, tenant_id)
    for kind in DataKeyKind:
        row = conn.execute(
            "select 1 from tenant_keys where tenant_id = %s and kind = %s limit 1",
            (tenant_id, kind.value),
        ).fetchone()
        if row is None:
            _insert_key(conn, tenant_id, kind, 1, vault=vault, at=at)


def add_key_version(
    conn: Conn, tenant_id: TenantId, kind: DataKeyKind, *, vault: KeyVault, at: datetime
) -> int:
    """Make a new current key for one family and retire the others (they still open what
    they sealed). Returns the new version."""
    lock_church_keys(conn, tenant_id)
    row = conn.execute(
        "select coalesce(max(version), 0) from tenant_keys where tenant_id = %s and kind = %s",
        (tenant_id, kind.value),
    ).fetchone()
    (highest,) = row or (0,)  # an aggregate always returns one row
    version = int(highest) + 1
    # Migration 0002's tenant_keys_guard refuses retiring the newest version of a kind, so the
    # new key is added first and then the older ones retired.
    _insert_key(conn, tenant_id, kind, version, vault=vault, at=at)
    conn.execute(
        "update tenant_keys set retired_at = %s"
        " where tenant_id = %s and kind = %s and retired_at is null and version < %s",
        (at, tenant_id, kind.value, version),
    )
    return version
