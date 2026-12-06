# SPDX-License-Identifier: AGPL-3.0-or-later
"""Key rotation for one church (decision D13, ENGINEERING-STANDARDS S6).

**Seal keys** rotate in two stages, and can be stopped and resumed at any point:

1. ``rotate_seal_key`` makes a new current seal key and retires the old one, in one short
   transaction. From its commit, everything new is sealed under the new key; the old key
   still opens what it sealed.
2. ``reseal_all`` re-seals old values in small batches, one transaction per batch, through
   the ``Resealer`` each owning package supplies for its own columns (one writer per table;
   the protocols live in ``contracts.vault``). Progress is the data itself: a value still
   under an old key version is simply picked up by the next batch. A batch that fails rolls
   back whole, so nothing is ever half-written; running it again carries on. P02's
   resealers replace each value only if it has not changed since it was read (compare and
   swap, review F4), so a concurrent writer is never overwritten even if it does not hold
   the shared key lock; every other package's resealer must do the same or its writers must
   hold ``share_church_keys`` (the ``Resealer`` contract). A value that will not open is
   skipped and logged by row id, never stops the run (review F11); ``rotation_status``
   keeps showing it under its old version.

A new **master** key does not touch sealed values: ``vault.keys.rewrap_church_keys``
re-wraps the church's data keys (contract-gaps 61).

Columns in append-only tables (``authorizations.text_sealed``, ``audit_log.reason_sealed``,
``statements.content_sealed``) can never be rewritten, so their old seal keys stay needed for
as long as those rows are kept. ``outbox_emails.recipient_sealed`` and the two
acknowledgement notes (``payout_lines.ack_note_sealed``,
``payout_status_changes.ack_note_sealed``) are otherwise unchangeable too, but migration 0003
lets the database accept exactly one more change to them: the same value sealed under the
church's current, newer seal key (``sealed_value_upgrade``), so notify's and reconcile's
resealers move them forward. ``rotation_status`` reports, for every sealed column in the
schema, how many values each key version holds.

The resealers I1 passes to ``reseal_all``: P02's ``givers.rotation.GIVER_RESEALERS``,
P09's ``AuthService.resealers()``, P04's (``provider_accounts``), P11's
``notify.outbox_resealers(...)`` and P08's ``reconcile.resealer.AckNoteResealer(...)``.

**Index keys** rotate in one transaction (review Q3): a new index key, every blind index
recomputed through the ``Reindexer`` of each owning package, the old key retired. Sign-in
uses only the current version, so the index must never be half-rotated. If, at the end, any
indexed row still names an old version (an owning package supplied no reindexer), the
rotation raises ``Conflict`` and the caller's transaction must roll back.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final

from psycopg import sql

from giving.contracts.states import DataKeyKind
from giving.contracts.vault import KeyVault, Reindexer, Resealer
from giving.core.errors import Conflict
from giving.core.ids import TenantId
from giving.db.pool import Conn, Pool
from giving.db.tx import tenant_tx
from giving.vault.keys import add_key_version, current_version, lock_church_keys

log = logging.getLogger(__name__)

SEALED_COLUMNS: Final[tuple[tuple[str, str], ...]] = (
    ("provider_accounts", "key_sealed"),
    ("provider_accounts", "webhook_secret_sealed"),
    ("givers", "identity_sealed"),
    ("payment_methods", "bank_name_sealed"),
    ("authorizations", "text_sealed"),
    ("users", "identity_sealed"),
    ("users", "totp_secret_sealed"),
    ("audit_log", "reason_sealed"),
    ("outbox_emails", "recipient_sealed"),
    ("outbox_emails", "params_sealed"),
    ("statements", "content_sealed"),
    # Migration 0002: an officer's own words acknowledging a deposit line (decision 8),
    # re-sealed by reconcile.resealer.AckNoteResealer (migration 0003 allows exactly that).
    ("payout_lines", "ack_note_sealed"),
    ("payout_status_changes", "ack_note_sealed"),
)
"""Every sealed column in the schema. A test keeps this equal to the database."""

INDEXED_COLUMNS: Final[tuple[tuple[str, str], ...]] = (
    ("givers", "email_bidx_key_version"),
    ("users", "email_bidx_key_version"),
    # Migration 0011 (R3 F5): a church user's address indexed as a giver's, re-indexed by
    # P09's Reindexer with ``users.email_bidx``. ``gifts.payer_key_version`` is not here: a
    # fingerprint is not kept, so it cannot be indexed again (threat-model.md T23).
    ("users", "giver_email_bidx_key_version"),
    # Migration 0002 (decision 22). P09's Reindexer cannot recompute an index without the
    # address, so it deletes the requests made under the old version (the person asks
    # again): giving_app may update only their status and time, not the index.
    ("sign_in_requests", "email_bidx_key_version"),
)
"""Every column recording which index key version made a stored blind index.
(``rate_buckets.bucket_key`` is also a keyed hash, but its rows last one window: after an
index rotation the old buckets simply stop matching and expire.)"""

DEFAULT_BATCH: Final = 100


__all__ = [
    "DEFAULT_BATCH",
    "INDEXED_COLUMNS",
    "SEALED_COLUMNS",
    "ColumnStatus",
    "Reindexer",  # contracts.vault (contract-gaps 40), re-exported for old imports
    "Resealer",
    "reseal_all",
    "reseal_step",
    "rotate_index_key",
    "rotate_seal_key",
    "rotation_status",
]


@dataclass(frozen=True, slots=True)
class ColumnStatus:
    """How many values of one column each seal (or index) key version holds."""

    table: str
    column: str
    by_version: dict[int, int]


def _column_counts(
    conn: Conn, tenant_id: TenantId, table: str, column: str, *, sealed: bool
) -> dict[int, int]:
    expr: sql.Composable = sql.Identifier(column)
    if sealed:
        # Version 0: a stored value that is not a sealed value at all (review F11).
        expr = sql.SQL("coalesce(sealed_key_version({}), 0)").format(expr)
    query = sql.SQL(
        "select {expr} as v, count(*) from {table}"
        " where tenant_id = %s and {column} is not null group by v order by v"
    ).format(expr=expr, table=sql.Identifier(table), column=sql.Identifier(column))
    rows = conn.execute(query, (tenant_id,)).fetchall()
    return {int(version): int(count) for version, count in rows}


def rotation_status(conn: Conn, tenant_id: TenantId) -> list[ColumnStatus]:
    """For every sealed and indexed column, how many values each key version holds (version
    0: stored bytes that are not a sealed value)."""
    sealed = [
        ColumnStatus(t, c, _column_counts(conn, tenant_id, t, c, sealed=True))
        for t, c in SEALED_COLUMNS
    ]
    indexed = [
        ColumnStatus(t, c, _column_counts(conn, tenant_id, t, c, sealed=False))
        for t, c in INDEXED_COLUMNS
    ]
    return sealed + indexed


def rotate_seal_key(conn: Conn, tenant_id: TenantId, *, vault: KeyVault, at: datetime) -> int:
    """Stage 1: a new current seal key. Returns its version. Commit, then ``reseal_all``."""
    version = add_key_version(conn, tenant_id, DataKeyKind.SEAL, vault=vault, at=at)
    log.info("new seal key version %d for church %s", version, tenant_id)
    return version


def reseal_step(
    conn: Conn,
    tenant_id: TenantId,
    *,
    vault: KeyVault,
    resealers: Sequence[Resealer],
    limit: int = DEFAULT_BATCH,
) -> int:
    """One batch of stage 2 in the caller's transaction: up to ``limit`` values per
    resealer. Returns how many were re-sealed (0: nothing left for these resealers)."""
    lock_church_keys(conn, tenant_id)
    version = current_version(conn, tenant_id, DataKeyKind.SEAL)
    if version is None:
        return 0
    done = 0
    for resealer in resealers:
        count = resealer.reseal_batch(conn, tenant_id, vault=vault, version=version, limit=limit)
        if count:
            log.info("re-sealed %d values (%s) for church %s", count, resealer.name, tenant_id)
        done += count
    return done


def reseal_all(
    pool: Pool,
    tenant_id: TenantId,
    *,
    vault: KeyVault,
    resealers: Sequence[Resealer],
    limit: int = DEFAULT_BATCH,
) -> list[ColumnStatus]:
    """Stage 2: batches, each in its own ``tenant_tx``, until nothing is left. Safe to run
    again after any interruption. Returns ``rotation_status`` at the end, which shows the
    values left under old keys in columns no resealer covers."""
    while True:
        with tenant_tx(pool, tenant_id) as conn:
            if reseal_step(conn, tenant_id, vault=vault, resealers=resealers, limit=limit) == 0:
                return rotation_status(conn, tenant_id)


def rotate_index_key(
    conn: Conn,
    tenant_id: TenantId,
    *,
    vault: KeyVault,
    reindexers: Sequence[Reindexer],
    at: datetime,
) -> int:
    """A new index key, every blind index recomputed, in the caller's one transaction.
    Raises ``Conflict`` (roll back) if any indexed row is left under an old version."""
    version = add_key_version(conn, tenant_id, DataKeyKind.INDEX, vault=vault, at=at)
    for reindexer in reindexers:
        count = reindexer.reindex(conn, tenant_id, vault=vault, version=version)
        log.info("re-indexed %d rows (%s) for church %s", count, reindexer.name, tenant_id)
    for table, column in INDEXED_COLUMNS:
        if set(_column_counts(conn, tenant_id, table, column, sealed=False)) - {version}:
            raise Conflict(f"{table}.{column} still has rows under an old index key")
    log.info("new index key version %d for church %s", version, tenant_id)
    return version
