# SPDX-License-Identifier: AGPL-3.0-or-later
"""P02's part of key rotation: re-sealing ``givers.identity_sealed`` and
``payment_methods.bank_name_sealed``, and re-indexing ``givers.email_bidx``
(``giving.vault.rotation`` runs them).

A value is opened only to be sealed again inside this module; it is never returned or
logged. ``vault.rotation`` runs these under the church's key lock, held exclusively, and
every P02 write of these columns (a new giver, an erasure, a saved bank name) holds the
same lock in shared mode, so no value can change between being read and being re-sealed.
"""

from __future__ import annotations

import secrets
from typing import Final

from psycopg import sql

from giving.contracts.states import DataKeyKind
from giving.contracts.vault import IndexPurpose, KeyVault, Sealed, SealPurpose
from giving.core.ids import TenantId
from giving.db.pool import Conn
from giving.givers.identity import parse_identity
from giving.vault.crypto import index_with_key
from giving.vault.keys import load_key
from giving.vault.rotation import Reindexer, Resealer
from giving.vault.sealing import open_sealed, seal


class ColumnResealer:
    """Re-seals one sealed column of a P02 table."""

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
        rows = conn.execute(
            sql.SQL(
                "select id, {c} from {t} where tenant_id = %s and {c} is not null"
                " and sealed_key_version({c}) < %s order by id limit %s"
            ).format(**names),
            (tenant_id, version, limit),
        ).fetchall()
        update = sql.SQL("update {t} set {c} = %s where tenant_id = %s and id = %s").format(**names)
        for row_id, old in rows:
            plaintext = open_sealed(
                Sealed.decode(bytes(old)),
                tenant_id=tenant_id,
                purpose=self._purpose,
                vault=vault,
                conn=conn,
            )
            new = seal(
                plaintext, tenant_id=tenant_id, purpose=self._purpose, vault=vault, conn=conn
            )
            conn.execute(update, (new.encode(), tenant_id, row_id))
        return len(rows)


class GiverEmailReindexer:
    """Recomputes every giver's email index under the new index key. An erased giver's
    index is random bytes and stays random."""

    name: Final = "givers.email_bidx"

    def reindex(self, conn: Conn, tenant_id: TenantId, *, vault: KeyVault, version: int) -> int:
        key = load_key(conn, tenant_id, DataKeyKind.INDEX, version, vault=vault)
        rows = conn.execute(
            "select id, identity_sealed from givers"
            " where tenant_id = %s and email_bidx_key_version <> %s",
            (tenant_id, version),
        ).fetchall()
        for giver_id, sealed in rows:
            identity = parse_identity(
                open_sealed(
                    Sealed.decode(bytes(sealed)),
                    tenant_id=tenant_id,
                    purpose=SealPurpose.GIVER_IDENTITY,
                    vault=vault,
                    conn=conn,
                )
            )
            bidx = (
                secrets.token_bytes(32)
                if identity is None
                else index_with_key(key, identity.email, purpose=IndexPurpose.GIVER_EMAIL)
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
