# SPDX-License-Identifier: AGPL-3.0-or-later
"""P04's ``contracts.vault.Resealer`` for its two sealed columns: a processor account's
restricted key (``provider_accounts.key_sealed``) and its webhook signing secret
(``provider_accounts.webhook_secret_sealed``).

Found missing at the integration: ``vault.rotation.SEALED_COLUMNS`` lists both, but no
package re-sealed them, so a church's old seal key could never be retired while it had a
processor account. Same rules as every other resealer: in batches, each value replaced only
if it is still the one that was read (compare and swap), a value that will not open skipped,
counted and left out of later batches, never stopping the run. The opened key is never
logged, returned or kept.

Built with P02's ``seal`` and ``open_sealed``; I1 hands ``provider_resealers(...)`` to
``vault.rotation.reseal_all``.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Final

from psycopg import sql

from giving.contracts.vault import Sealed, SealPurpose, place
from giving.core.errors import GivingError

if TYPE_CHECKING:
    from giving.contracts.vault import KeyVault, OpenFunction, SealFunction
    from giving.core.ids import TenantId
    from giving.db.pool import Conn

_COLUMNS: Final = (
    ("key_sealed", SealPurpose.PROVIDER_API_KEY),
    ("webhook_secret_sealed", SealPurpose.PROVIDER_WEBHOOK_SIGNING_KEY),
)


class ProviderAccountResealer:
    """Re-seals one sealed column of ``provider_accounts`` (module docstring)."""

    def __init__(
        self, column: str, purpose: SealPurpose, *, seal: SealFunction, open_sealed: OpenFunction
    ) -> None:
        self._names = {"c": sql.Identifier(column)}
        self._purpose = purpose
        self._seal = seal
        self._open = open_sealed
        self.name: Final = f"provider_accounts.{column}"
        self.skipped: dict[TenantId, set[uuid.UUID]] = {}

    def reseal_batch(
        self, conn: Conn, tenant_id: TenantId, *, vault: KeyVault, version: int, limit: int
    ) -> int:
        """Returns how many values this batch dealt with (re-sealed, or skipped for the first
        time), so ``reseal_all`` carries on and stops once nothing is left."""
        skipped = self.skipped.setdefault(tenant_id, set())
        found = conn.execute(
            sql.SQL(
                "select id, {c} from provider_accounts where tenant_id = %s and {c} is not null"
                " and (coalesce(sealed_key_version({c}), 0) < %s or get_byte({c}, 0) = 1)"
                " and not (id = any(%s))"
                " order by id limit %s"
            ).format(**self._names),
            (tenant_id, version, sorted(skipped), limit),
        ).fetchall()
        swap = sql.SQL(
            "update provider_accounts set {c} = %s where tenant_id = %s and id = %s and {c} = %s"
        ).format(**self._names)
        for row_id, stored in found:
            old = bytes(stored)
            try:
                plain = self._open(
                    Sealed.decode(old),
                    tenant_id=tenant_id,
                    purpose=self._purpose,
                    vault=vault,
                    conn=conn,
                    bind=place(self._purpose, row_id),
                )
            except GivingError:
                skipped.add(row_id)
                continue
            new = self._seal(
                plain, tenant_id=tenant_id, purpose=self._purpose, vault=vault, conn=conn,
                bind=place(self._purpose, row_id),
            ).encode()  # fmt: skip
            conn.execute(swap, (new, tenant_id, row_id, old))  # changed meanwhile: left
        return len(found)


def provider_resealers(
    *, seal: SealFunction, open_sealed: OpenFunction
) -> tuple[ProviderAccountResealer, ...]:
    """P04's resealers, for ``vault.rotation.reseal_all``."""
    return tuple(
        ProviderAccountResealer(column, purpose, seal=seal, open_sealed=open_sealed)
        for column, purpose in _COLUMNS
    )
