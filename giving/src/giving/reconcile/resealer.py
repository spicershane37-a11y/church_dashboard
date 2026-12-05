# SPDX-License-Identifier: AGPL-3.0-or-later
"""P08's ``contracts.vault.Resealer`` for its two sealed columns: an officer's own words
acknowledging a deposit line (``payout_lines.ack_note_sealed``) or a signed month's payout
that changed status (``payout_status_changes.ack_note_sealed``; decision 8).

**Neither column can be rewritten.** Migration 0002 makes an acknowledgement write-once:
``payout_lines_ack_guard`` and ``payout_status_changes_guard`` refuse any change to a set
``ack_note_sealed``, and ``payout_lines_guard`` refuses any change at all in a signed month.
So, like ``audit_log.reason_sealed`` and the other append-only columns
(``giving.vault.rotation``), a note keeps the seal key version it was written under, and
that key stays needed for as long as the row is kept. This resealer therefore re-seals
nothing and says so by returning 0; ``rotation_status`` still reports how many notes each
key version holds. Making these notes re-sealable needs a schema change (a guard that
allows a re-wrap of the same plaintext, as ``tenant_keys`` has): see the hand-back.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from giving.contracts.vault import KeyVault
    from giving.core.ids import TenantId
    from giving.db.pool import Conn

SEALED_COLUMNS: Final = (
    ("payout_lines", "ack_note_sealed"),
    ("payout_status_changes", "ack_note_sealed"),
)


class AckNoteResealer:
    """``contracts.vault.Resealer`` for ``SEALED_COLUMNS`` (module docstring)."""

    @property
    def name(self) -> str:
        return "reconcile.ack_notes"

    def reseal_batch(
        self, conn: Conn, tenant_id: TenantId, *, vault: KeyVault, version: int, limit: int
    ) -> int:
        del conn, tenant_id, vault, version, limit  # write-once in the database: nothing to do
        return 0
