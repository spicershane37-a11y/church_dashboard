# SPDX-License-Identifier: AGPL-3.0-or-later
"""P02's part of key rotation: re-sealing ``givers.identity_sealed`` and
``payment_methods.bank_name_sealed``, and re-indexing ``givers.email_bidx``
(``giving.vault.rotation`` runs them; the protocols are ``contracts.vault.Resealer`` and
``Reindexer``).

A value is opened only to be sealed again inside this module; it is never returned or
logged. Each call unwraps every key version it needs once (``KeyRing``, review F7).

* **Compare and swap (review F4).** A re-sealed value replaces the stored one only if the
  stored one is still the bytes that were read, so a writer that changed it in between is
  never overwritten with the old plaintext. (P02's writers also hold the church's key lock
  in shared mode, but ``save_payment_method`` does not need to, and the contract asks every
  resealer to be safe without it.)
* **One bad value never stops a rotation (review F11).** A value that will not open (not a
  sealed value, a key version the church lacks, tampered, another purpose) is skipped and
  logged by row id; the rest of the batch goes on. ``rotation_status`` keeps showing it
  under its old version until someone looks at it.
"""

from __future__ import annotations

import logging
import secrets
import uuid
from typing import Final

from psycopg import sql

from giving.contracts.states import DataKeyKind
from giving.contracts.vault import (
    IndexPurpose,
    KeyVault,
    Reindexer,
    Resealer,
    RowBinding,
    Sealed,
    SealPurpose,
    bind,
)
from giving.core.errors import InvalidInput
from giving.core.ids import TenantId
from giving.db.pool import Conn
from giving.givers.identity import parse_identity
from giving.vault.crypto import index_with_key, open_with_key, seal_with_key
from giving.vault.keys import KeyRing, NoDataKey
from giving.vault.sealing import check_place

log = logging.getLogger(__name__)


def _open(
    conn: Conn,
    ring: KeyRing,
    stored: bytes,
    *,
    tenant_id: TenantId,
    purpose: SealPurpose,
    bind: RowBinding,
) -> bytes:
    """Open a stored value with the key it names, in its own row and column only
    (``vault.sealing.check_place``). ``InvalidInput`` (including ``SealedValueDoesNotOpen``)
    or ``NoDataKey`` when it will not open."""
    sealed = Sealed.decode(stored)
    check_place(conn, tenant_id, sealed, bind, vault=ring.vault, ring=ring)
    key = ring.key(DataKeyKind.SEAL, sealed.key_version)
    return open_with_key(key, sealed, tenant_id=tenant_id, purpose=purpose, bind=bind)


class ColumnResealer:
    """Re-seals one sealed column of a P02 table (a ``contracts.vault.Resealer``)."""

    def __init__(self, table: str, column: str, purpose: SealPurpose) -> None:
        self._table = table
        self._column = column
        self._purpose = purpose

    @property
    def name(self) -> str:
        return f"{self._table}.{self._column}"

    def reseal_batch(
        self, conn: Conn, tenant_id: TenantId, *, vault: KeyVault, version: int, limit: int
    ) -> int:
        names = {"t": sql.Identifier(self._table), "c": sql.Identifier(self._column)}
        select = sql.SQL(
            # A stored value that is not a sealed value at all has no version: it is
            # visited (and skipped) too, never silently passed over.
            "select id, {c} from {t} where tenant_id = %s and {c} is not null"
            " and (coalesce(sealed_key_version({c}), 0) < %s or get_byte({c}, 0) = 1)"
            " and id > %s order by id limit %s"
        ).format(**names)
        # Compare and swap: only if the value is still the one that was read.
        update = sql.SQL(
            "update {t} set {c} = %s where tenant_id = %s and id = %s and {c} = %s"
        ).format(**names)
        ring = KeyRing(conn, tenant_id, vault=vault)
        done, skipped = 0, []
        after = uuid.UUID(int=0)
        while done < limit:
            batch = conn.execute(select, (tenant_id, version, after, limit - done)).fetchall()
            if not batch:
                break
            for row_id, stored in batch:
                old = bytes(stored)
                place = bind(self._table, self._column, row_id)
                try:
                    plaintext = _open(
                        conn, ring, old, tenant_id=tenant_id, purpose=self._purpose, bind=place
                    )
                except (InvalidInput, NoDataKey):
                    skipped.append(str(row_id))
                    continue
                new = seal_with_key(
                    ring.key(DataKeyKind.SEAL, version),
                    version,
                    plaintext,
                    tenant_id=tenant_id,
                    purpose=self._purpose,
                    bind=place,
                ).encode()
                done += conn.execute(update, (new, tenant_id, row_id, old)).rowcount
            after = batch[-1][0]
        if skipped:
            log.warning(
                "re-seal of %s in church %s skipped %d values that will not open: rows %s",
                self.name,
                tenant_id,
                len(skipped),
                ", ".join(skipped),
            )
        return done


class GiverEmailReindexer:
    """Recomputes every giver's email index under the new index key. An erased giver's
    index is random bytes and stays random (never the index of an empty address, which
    two erased givers would share)."""

    name: Final = "givers.email_bidx"

    def reindex(self, conn: Conn, tenant_id: TenantId, *, vault: KeyVault, version: int) -> int:
        ring = KeyRing(conn, tenant_id, vault=vault)
        rows = conn.execute(
            "select id, identity_sealed from givers"
            " where tenant_id = %s and email_bidx_key_version <> %s",
            (tenant_id, version),
        ).fetchall()
        for giver_id, sealed in rows:
            identity = parse_identity(
                _open(
                    conn,
                    ring,
                    bytes(sealed),
                    tenant_id=tenant_id,
                    purpose=SealPurpose.GIVER_IDENTITY,
                    bind=bind("givers", "identity_sealed", giver_id),
                )
            )
            bidx = (
                secrets.token_bytes(32)
                if identity is None
                else index_with_key(
                    ring.key(DataKeyKind.INDEX, version),
                    identity.email,
                    purpose=IndexPurpose.GIVER_EMAIL,
                )
            )
            conn.execute(
                "update givers set email_bidx = %s, email_bidx_key_version = %s"
                " where tenant_id = %s and id = %s",
                (bidx, version, tenant_id, giver_id),
            )
        return len(rows)


GIVER_RESEALERS: Final[tuple[Resealer, ...]] = (
    ColumnResealer("givers", "identity_sealed", SealPurpose.GIVER_IDENTITY),
    ColumnResealer("payment_methods", "bank_name_sealed", SealPurpose.BANK_NAME),
)
"""P02's resealers, for ``vault.rotation.reseal_all``."""

GIVER_REINDEXERS: Final[tuple[Reindexer, ...]] = (GiverEmailReindexer(),)
"""P02's reindexers, for ``vault.rotation.rotate_index_key``."""
