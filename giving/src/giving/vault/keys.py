# SPDX-License-Identifier: AGPL-3.0-or-later
"""A church's data keys: the only code that reads or writes ``tenant_keys`` (P02).

Each church has two key families (``DataKeyKind``): ``seal`` (AES-256-GCM) and ``index``
(HMAC-SHA256), and from its first audit entry after migration 0009 a third, ``audit``
(HMAC-SHA256 over audit entries, ``audit_key``; hardening fix A item 7).
Each family is versioned. The **current** key of a family is its highest version that is
not retired; it seals or indexes everything new. A retired key still opens what it sealed:
append-only tables (authorizations, the audit log, statements) can never be re-sealed,
so an old seal key is needed for as long as they are kept.

Keys are stored only wrapped by the ``KeyVault``. Unwrapped keys live in local variables for
the length of one call and are never returned to other packages or logged. Within one call
that handles many values (a re-seal batch, a re-index) a ``KeyRing`` unwraps each version
once and forgets it when the call ends (review vault-givers F7): with a remote key service
every unwrap is a network call, made while the church's key lock is held.

Every change to a church's keys takes a transaction-level advisory lock for that church
(``LockName.VAULT_KEYS``, ``giving.vault.keys:<tenant uuid>``), so two workers can never
both make "version 2". Migration 0002's ``tenant_keys_guard`` refuses a version out of
order, a retired key un-retired, the newest key retired and any change but a re-wrap.

**Erasure and backups (review F15).** A church's data keys are never destroyed (retired keys
still open old rows), so erasing a giver is not crypto-shredding: a backup, the write-ahead
log or an append-only row made before the erasure still holds the old sealed identity, and
the church's keys still open it. Erasure makes the live row unreadable and unfindable; the
backups keep the old value until they expire under the operator's retention.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime

from giving.contracts.scheduler import LockName, lock_text
from giving.contracts.states import DataKeyKind
from giving.contracts.tenancy import FirstChurchKeys
from giving.contracts.vault import KeyVault, WrappedKey
from giving.core.errors import InvalidInput, NotFound
from giving.core.ids import TenantId
from giving.db.pool import Conn
from giving.vault.crypto import new_data_key

log = logging.getLogger(__name__)

_LOCK = "select pg_advisory_xact_lock(hashtextextended(%s, 0))"
_SHARE = "select pg_advisory_xact_lock_shared(hashtextextended(%s, 0))"
_FIRST_FAMILIES = (DataKeyKind.SEAL, DataKeyKind.INDEX)
"""The families every church has from the start. The ``audit`` family (hardening fix A) is
made the first time an audit entry is sealed (``audit_key``)."""


class NoDataKey(NotFound):
    """The church has no data key of that family or version. A new church gets its first
    keys from ``create_church`` (``first_church_keys``) or ``ensure_church_keys``."""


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


def _lock_text(tenant_id: TenantId) -> str:
    return lock_text(LockName.VAULT_KEYS, tenant_id)


def lock_church_keys(conn: Conn, tenant_id: TenantId) -> None:
    """Hold the church's key lock, exclusively, until the transaction ends: taken by
    everything that adds a key or rewrites sealed values or blind indexes."""
    conn.execute(_LOCK, (_lock_text(tenant_id),))


def share_church_keys(conn: Conn, tenant_id: TenantId) -> None:
    """Hold the church's key lock in shared mode until the transaction ends: taken by code
    that computes a blind index or seal with the current key and then stores or looks it
    up, so that a rotation cannot commit in between and leave a row under a retired key."""
    conn.execute(_SHARE, (_lock_text(tenant_id),))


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
    """The current version of a family and its unwrapped key, read in one statement, so the
    version returned is the version of the key returned (contract-gaps 39)."""
    row = conn.execute(
        "select version, kek_id, kek_version, wrapped_key from tenant_keys"
        " where tenant_id = %s and kind = %s and retired_at is null"
        " order by version desc limit 1",
        (tenant_id, kind.value),
    ).fetchone()
    if row is None:
        raise NoDataKey("the church has no data key yet")
    version, kek_id, kek_version, blob = row
    wrapped = WrappedKey(kek_id=kek_id, kek_version=kek_version, blob=bytes(blob))
    return int(version), vault.unwrap(wrapped, tenant_id)


class KeyRing:
    """One church's data keys, each version unwrapped at most once, for the length of one
    call (review F7). Made inside that call and dropped when it returns; never returned."""

    __slots__ = ("_conn", "_keys", "_tenant_id", "_vault")

    def __init__(self, conn: Conn, tenant_id: TenantId, *, vault: KeyVault) -> None:
        self._conn = conn
        self._tenant_id = tenant_id
        self._vault = vault
        self._keys: dict[tuple[DataKeyKind, int], bytes] = {}

    @property
    def vault(self) -> KeyVault:
        return self._vault

    def key(self, kind: DataKeyKind, version: int) -> bytes:
        """The unwrapped key ``version`` of ``kind`` (``NoDataKey`` if the church has none)."""
        found = self._keys.get((kind, version))
        if found is None:
            found = load_key(self._conn, self._tenant_id, kind, version, vault=self._vault)
            self._keys[(kind, version)] = found
        return found

    def __repr__(self) -> str:
        return f"KeyRing({len(self._keys)} keys, <hidden>)"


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
    family is missing, so once the church has its keys it costs one query.
    (``contracts.vault.EnsureChurchKeys``; new churches get their keys from
    ``create_church`` through ``first_church_keys``, decision 26.)"""
    row = conn.execute(
        "select count(distinct kind) from tenant_keys where tenant_id = %s"
        " and kind in ('seal', 'index')",
        (tenant_id,),
    ).fetchone()
    (families,) = row or (0,)
    if families == len(_FIRST_FAMILIES):
        return
    lock_church_keys(conn, tenant_id)
    for kind in _FIRST_FAMILIES:
        row = conn.execute(
            "select 1 from tenant_keys where tenant_id = %s and kind = %s limit 1",
            (tenant_id, kind.value),
        ).fetchone()
        if row is None:
            _insert_key(conn, tenant_id, kind, 1, vault=vault, at=at)


def audit_key(
    conn: Conn, tenant_id: TenantId, *, vault: KeyVault, at: datetime
) -> tuple[int, bytes]:
    """The church's current ``audit`` key and its version, made (version 1, under the
    church's exclusive key lock) the first time it is needed (hardening fix A item 7)."""
    try:
        return current_key(conn, tenant_id, DataKeyKind.AUDIT, vault=vault)
    except NoDataKey:
        lock_church_keys(conn, tenant_id)
        if current_version(conn, tenant_id, DataKeyKind.AUDIT) is None:
            _insert_key(conn, tenant_id, DataKeyKind.AUDIT, 1, vault=vault, at=at)
        return current_key(conn, tenant_id, DataKeyKind.AUDIT, vault=vault)


def first_church_keys(vault: KeyVault) -> FirstChurchKeys:
    """The ``contracts.tenancy.FirstChurchKeys`` that ``Tenancy`` is built with (decision 26,
    contract-gaps 3): for a new church, one fresh seal key and one fresh index key, each
    wrapped by ``vault`` for that church, as ``(kek_id, kek_version, seal_wrapped,
    index_wrapped)`` for the database's ``add_first_church_keys``. Pure: no database. Wire
    it as ``Tenancy(..., first_keys=first_church_keys(vault))``."""

    def make(tenant_id: TenantId) -> tuple[str, int, bytes, bytes]:
        seal_key = vault.wrap(new_data_key(), tenant_id)
        index_key = vault.wrap(new_data_key(), tenant_id)
        if (seal_key.kek_id, seal_key.kek_version) != (index_key.kek_id, index_key.kek_version):
            raise InvalidInput("the vault changed its master key between two wraps")
        return seal_key.kek_id, seal_key.kek_version, seal_key.blob, index_key.blob

    return make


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
    # new key is added first and then the older ones retired (contract-gaps 62).
    _insert_key(conn, tenant_id, kind, version, vault=vault, at=at)
    conn.execute(
        "update tenant_keys set retired_at = %s"
        " where tenant_id = %s and kind = %s and retired_at is null and version < %s",
        (at, tenant_id, kind.value, version),
    )
    return version


def rewrap_church_keys(conn: Conn, tenant_id: TenantId, *, vault: KeyVault, at: datetime) -> int:
    """Re-wrap every data key of the church that ``vault`` would now wrap differently (a new
    master key version, or a new key service), so an old master key can be dropped
    (contract-gaps 61; migration 0002 grants exactly ``wrapped_key``, ``kek_id`` and
    ``kek_version``). The data keys themselves do not change, so nothing sealed or indexed
    changes. Holds the church's key lock exclusively. Returns how many keys it re-wrapped;
    run again, it re-wraps none."""
    lock_church_keys(conn, tenant_id)
    done = 0
    for info in list_keys(conn, tenant_id):
        fresh = vault.wrap(vault.unwrap(info.wrapped, tenant_id), tenant_id)
        if (fresh.kek_id, fresh.kek_version) == (info.kek_id, info.kek_version):
            continue
        done += conn.execute(
            "update tenant_keys set wrapped_key = %s, kek_id = %s, kek_version = %s"
            " where tenant_id = %s and kind = %s and version = %s",
            (fresh.blob, fresh.kek_id, fresh.kek_version, tenant_id, info.kind.value, info.version),
        ).rowcount
    log.info("re-wrapped %d data keys for church %s at %s", done, tenant_id, at.isoformat())
    return done
