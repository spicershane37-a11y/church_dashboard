# SPDX-License-Identifier: AGPL-3.0-or-later
"""Keyed MACs on audit entries (hardening fix A item 7, review R3 F7).

The hash chain shows a changed, removed or reordered entry, but someone who can write the
database directly (its owner, a restored and edited backup) could rebuild the whole chain with
good hashes; before this, only the head sent out by email could show that. Now each entry the
program writes through ``AuditWriter`` also gets a row in ``audit_macs``: HMAC-SHA256 of the
entry's church, number and hash under the church's own ``audit`` data key, which lives only
wrapped by the key vault (``contracts.audit.audit_mac``). Because each hash covers every
entry before it, a right MAC on entry ``n`` vouches for entries 1 to ``n``.

Entries written inside the database's own functions (a role grant, a policy or account
change) get no MAC of their own; the next entry the program writes covers them. The verifier
(``verify.verify_chain`` with the vault) refuses a MAC that does not check and a MAC naming
an entry the chain does not have (entries cut off the end), and reports how far the chain is
sealed. What it cannot show: entries after the last MAC (the newest, until the next write),
and the MACs table emptied along with a rebuilt chain (the sealed-through number then falls
back, which the head in every officer email and the weekly digest still shows).

**The anchor (migration 0012; CONFIRM N4).** Cutting entries from the end *together with*
their MACs left a shorter chain that still checked, and the next entry re-sealed it. Now every
MAC the program writes also moves the church's anchor (``audit_anchors``): the newest MACed
entry's number and hash and the count of MACed entries, under a MAC of the audit key. The
verifier refuses an anchor that does not check, a chain that no longer holds the anchor's
entry with its hash (a tail cut), fewer MACs than the anchor counts, an entry the program
writes (any action not written by the database's own functions) with no MAC, and a church
with MACs but no anchor. What it cannot see: someone with the database who kept an old
anchor row (and the MACs and entries up to it) and puts them all back, cutting everything
after: only the head and count mailed in the weekly digest show that
(``verify-audit --expect-head --expect-count``).
"""

from __future__ import annotations

import hmac
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Protocol

from giving.contracts.audit import audit_mac
from giving.contracts.states import DataKeyKind
from giving.core.ids import TenantId
from giving.integrity import rows as integrity_rows
from giving.vault import NoDataKey, audit_key
from giving.vault.keys import KeyRing

if TYPE_CHECKING:
    from giving.contracts.vault import KeyVault
    from giving.db.pool import Conn


class EntrySealer(Protocol):
    """What ``AuditWriter`` calls after each entry it writes (``seal_entry`` in production)."""

    def __call__(
        self,
        conn: Conn,
        *,
        tenant_id: TenantId,
        seq: int,
        entry_hash: bytes,
        vault: KeyVault,
        at: datetime,
    ) -> None: ...


def seal_entry(
    conn: Conn,
    *,
    tenant_id: TenantId,
    seq: int,
    entry_hash: bytes,
    vault: KeyVault,
    at: datetime,
) -> None:
    """Store the MAC of one entry, in the caller's transaction (``EntrySealer``)."""
    version, key = audit_key(conn, tenant_id, vault=vault, at=at)
    conn.execute(
        "insert into audit_macs (tenant_id, seq, key_version, mac) values (%s, %s, %s, %s)",
        (
            tenant_id,
            seq,
            version,
            audit_mac(key, tenant_id=tenant_id, seq=seq, entry_hash=entry_hash),
        ),
    )
    _move_anchor(conn, tenant_id, seq, entry_hash, vault=vault, at=at)


def _move_anchor(
    conn: Conn, tenant_id: TenantId, seq: int, entry_hash: bytes, *, vault: KeyVault, at: datetime
) -> None:
    """The church's anchor (migration 0012 ``audit_anchors``; CONFIRM N4): this entry, its
    hash and how many entries now carry a MAC, under a MAC of the audit key. The caller holds
    the church's audit lock (``append_audit``), so anchors move one at a time."""
    row = conn.execute(
        "select mac_count from audit_anchors where tenant_id = %s for update", (tenant_id,)
    ).fetchone()
    if row is None:
        ((count,),) = conn.execute("select count(*) from audit_macs").fetchall()
    else:
        count = int(row[0]) + 1
    bound = integrity_rows.anchor(tenant_id, seq=seq, entry_hash=entry_hash, mac_count=count)
    mac = integrity_rows.mac(conn, tenant_id, bound, vault=vault, at=at)
    conn.execute(
        "insert into audit_anchors (tenant_id, seq, entry_hash, mac_count, row_mac, updated_at)"
        " values (%s, %s, %s, %s, %s, %s) on conflict (tenant_id) do update set"
        " seq = excluded.seq, entry_hash = excluded.entry_hash, mac_count = excluded.mac_count,"
        " key_version = null, mac = null, row_mac = excluded.row_mac,"
        " updated_at = excluded.updated_at",
        (tenant_id, seq, entry_hash, count, mac, at),
    )


@dataclass(frozen=True, slots=True)
class Anchor:
    """The church's anchor as stored, and whether its MAC checks (``None``: no anchor)."""

    seq: int
    entry_hash: bytes
    mac_count: int
    right: bool


def read_anchor(conn: Conn, tenant_id: TenantId, *, vault: KeyVault) -> Anchor | None:
    row = conn.execute("select seq, entry_hash, mac_count, row_mac from audit_anchors").fetchone()
    if row is None:
        return None
    seq, entry_hash, count = int(row[0]), bytes(row[1]), int(row[2])
    bound = integrity_rows.anchor(tenant_id, seq=seq, entry_hash=entry_hash, mac_count=count)
    right = integrity_rows.checks(conn, tenant_id, bound, row[3], vault=vault)
    return Anchor(seq, entry_hash, count, right)


def _from(conn: Conn, tenant_id: TenantId, table: str, *, vault: KeyVault) -> int:
    """A church's row of ``table`` when its MAC checks (migration 0015: ``upgrade-integrity``
    writes it); otherwise 1, the strictest: a row the owner added or moved does not exempt
    any entry."""
    row = conn.execute(f"select from_seq, row_mac from {table}").fetchone()  # noqa: S608  # nosec B608 - two fixed names
    if row is None:
        return 1
    bound = integrity_rows.record_rules(tenant_id, table=table, from_seq=int(row[0]))
    return int(row[0]) if integrity_rows.checks(conn, tenant_id, bound, row[1], vault=vault) else 1


def all_from(conn: Conn, tenant_id: TenantId, *, vault: KeyVault) -> int:
    """The first entry of the church that must carry a MAC whoever wrote it (migration 0013
    ``audit_all_macs_from``; 1 for a church made since)."""
    return _from(conn, tenant_id, "audit_all_macs_from", vault=vault)


def rules_from(conn: Conn, tenant_id: TenantId, *, vault: KeyVault) -> int:
    """The first entry of the church that must carry a MAC when the program wrote it
    (migration 0012 ``audit_rules_from``; 1 for a church made since)."""
    return _from(conn, tenant_id, "audit_rules_from", vault=vault)


class MacChecker:
    """The church's stored MACs, checked one entry at a time as the verifier walks the
    chain (``verify.verify_rows``'s ``macs``)."""

    def __init__(self, conn: Conn, tenant_id: TenantId, *, vault: KeyVault) -> None:
        rows = conn.execute("select seq, key_version, mac from audit_macs order by seq").fetchall()
        self._macs = {int(seq): (int(version), bytes(mac)) for seq, version, mac in rows}
        self._ring = KeyRing(conn, tenant_id, vault=vault)
        self._tenant_id = tenant_id

    def check(self, seq: int, entry_hash: bytes) -> bool | None:
        """``None``: the entry has no MAC; else whether its MAC is right."""
        found = self._macs.get(seq)
        if found is None:
            return None
        version, mac = found
        try:
            key = self._ring.key(DataKeyKind.AUDIT, version)
        except NoDataKey:
            return False  # a MAC under a key the church never had does not check
        right = audit_mac(key, tenant_id=self._tenant_id, seq=seq, entry_hash=entry_hash)
        return hmac.compare_digest(right, mac)

    def highest(self) -> int | None:
        """The highest entry number with a MAC (``None``: none)."""
        return max(self._macs, default=None)

    def count_through(self, seq: int) -> int:
        """How many entries up to ``seq`` carry a MAC."""
        return sum(1 for n in self._macs if n <= seq)


# --- Entries the database's own functions write (CONFIRM-2 X6; migration 0013) -----------

_AUDIT_LOCK = "select pg_advisory_xact_lock(hashtextextended(%s, 0))"
_HEAD = "select coalesce(max(seq), 0) from audit_log"
_UNSEALED = (
    "select a.seq, a.hash from audit_log a where a.seq > %s"
    " and not exists (select 1 from audit_macs m where m.tenant_id = a.tenant_id"
    " and m.seq = a.seq) order by a.seq"
)


@contextmanager
def sealing_database_entries(
    conn: Conn, tenant_id: TenantId, *, vault: KeyVault, at: datetime
) -> Iterator[None]:
    """Around a call of a database function that writes audit entries itself (a role grant,
    a change and each of its steps): the church's audit lock is taken first (the lock
    ``append_audit`` takes, held to the end of the transaction), so every entry after the
    head read here is this call's own; once it returns, each gets its MAC in the same
    transaction, and the anchor moves. An entry anyone else writes (``append_audit`` called
    directly) has no MAC, and the verifier refuses it (``Problem.MAC_MISSING``)."""
    conn.execute(_AUDIT_LOCK, (f"giving.audit_log:{tenant_id}",))
    ((before,),) = conn.execute(_HEAD).fetchall()
    yield
    for seq, entry_hash in conn.execute(_UNSEALED, (before,)).fetchall():
        seal_entry(
            conn, tenant_id=tenant_id, seq=int(seq), entry_hash=bytes(entry_hash), vault=vault,
            at=at,
        )  # fmt: skip
