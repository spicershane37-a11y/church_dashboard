# SPDX-License-Identifier: AGPL-3.0-or-later
"""P08's ``contracts.vault.Resealer`` for its two sealed columns: an officer's own words
acknowledging a deposit line (``payout_lines.ack_note_sealed``) or a signed month's payout
that changed status (``payout_status_changes.ack_note_sealed``; decision 8).

An acknowledgement is written once and never otherwise changes. Migration 0003 lets exactly
one more change through the database's guards, in a signed month too: the same row with its
note sealed under the church's **current** seal key, newer than the one it had
(``sealed_value_upgrade``). That is what this resealer writes, in batches, each value
replaced only if it is still the one that was read (compare and swap). A note that will not
open is skipped, counted and left out of later batches, never stopping the run (as
``givers.rotation`` and ``notify.rotation`` do).

Built with P02's ``seal`` and ``open_sealed``; I1 hands it to ``vault.rotation.reseal_all``
with every other package's resealers.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Final

from psycopg import sql

from giving.contracts.vault import Sealed, SealPurpose, bind
from giving.core.errors import GivingError

if TYPE_CHECKING:
    from giving.contracts.vault import KeyVault, OpenFunction, SealFunction
    from giving.core.ids import TenantId
    from giving.db.pool import Conn

SEALED_COLUMNS: Final = (
    ("payout_lines", "ack_note_sealed"),
    ("payout_status_changes", "ack_note_sealed"),
)

_PURPOSE: Final = SealPurpose.AUDIT_REASON_NOTE
"""The note is sealed as an audit reason note (``contracts.reconcile``)."""


class AckNoteResealer:
    """``contracts.vault.Resealer`` for ``SEALED_COLUMNS`` (module docstring)."""

    def __init__(self, *, seal: SealFunction, open_sealed: OpenFunction) -> None:
        self._seal = seal
        self._open = open_sealed
        self.skipped: dict[TenantId, set[uuid.UUID]] = {}
        """Notes that would not open, by church: left out of later batches."""

    @property
    def name(self) -> str:
        return "reconcile.ack_notes"

    def reseal_batch(
        self, conn: Conn, tenant_id: TenantId, *, vault: KeyVault, version: int, limit: int
    ) -> int:
        """Returns how many notes this batch dealt with (re-sealed, or skipped for the first
        time), so ``reseal_all`` carries on and stops once nothing is left."""
        skipped = self.skipped.setdefault(tenant_id, set())
        dealt = 0
        for table, column in SEALED_COLUMNS:
            names = {"t": sql.Identifier(table), "c": sql.Identifier(column)}
            found = conn.execute(
                sql.SQL(
                    "select id, {c} from {t} where tenant_id = %s and {c} is not null"
                    " and (coalesce(sealed_key_version({c}), 0) < %s or get_byte({c}, 0) = 1)"
                    " and not (id = any(%s))"
                    " order by id limit %s"
                ).format(**names),
                (tenant_id, version, sorted(skipped), limit - dealt),
            ).fetchall()
            swap = sql.SQL(
                "update {t} set {c} = %s where tenant_id = %s and id = %s and {c} = %s"
            ).format(**names)
            for row_id, stored in found:
                dealt += 1
                old = bytes(stored)
                try:
                    plain = self._open(
                        Sealed.decode(old),
                        tenant_id=tenant_id,
                        purpose=_PURPOSE,
                        vault=vault,
                        conn=conn,
                        bind=bind(table, column, row_id),
                    )
                except GivingError:
                    skipped.add(row_id)
                    continue
                new = self._seal(
                    plain, tenant_id=tenant_id, purpose=_PURPOSE, vault=vault, conn=conn,
                    bind=bind(table, column, row_id),
                ).encode()  # fmt: skip
                conn.execute(swap, (new, tenant_id, row_id, old))  # changed meanwhile: left
        return dealt
