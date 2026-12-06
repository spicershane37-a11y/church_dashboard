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
"""

from __future__ import annotations

import hmac
from datetime import datetime
from typing import TYPE_CHECKING, Protocol

from giving.contracts.audit import audit_mac
from giving.contracts.states import DataKeyKind
from giving.core.ids import TenantId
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
