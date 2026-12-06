# SPDX-License-Identifier: AGPL-3.0-or-later
"""Notify's ``Resealer``s (``contracts.vault``; contract-gaps 40, review N16).

``outbox_emails.params_sealed`` and ``recipient_sealed`` are re-sealed under the church's
current seal key like any other column a package owns: in batches, each value replaced only
if it has not changed since it was read (compare and swap), a value that will not open
skipped and counted, never stopping the run. The address may be rewritten only this way (a
re-seal under the newer key, which the database checks) or to wipe a cancelled email of an
erased giver (migration 0003).

``statements.content_sealed`` is kept as written (the exact statement sent): the program's
login may not update it, so its old seal keys stay needed while those rows are kept
(``vault.rotation`` module docstring).
"""

from __future__ import annotations

from typing import Final

from giving.contracts.vault import (
    KeyVault,
    OpenFunction,
    Sealed,
    SealFunction,
    SealPurpose,
    place,
)
from giving.core.errors import GivingError
from giving.core.ids import OutboxEmailId, TenantId
from giving.db.pool import Conn
from giving.notify import repository as repo


class OutboxColumnResealer:
    """Re-seals one sealed column of ``outbox_emails``. Built with P02's ``seal`` and
    ``open_sealed``; handed to ``vault.rotation.reseal_all`` by I1 (both columns:
    ``outbox_resealers``)."""

    _column: str = "params_sealed"
    _purpose: SealPurpose = SealPurpose.OUTBOX_PARAMS

    def __init__(self, *, seal: SealFunction, open_sealed: OpenFunction) -> None:
        self._seal = seal
        self._open = open_sealed
        self.skipped: dict[TenantId, set[OutboxEmailId]] = {}
        """Values that would not open, by church: counted, left out of later batches, never
        stopping the run."""

    def reseal_batch(
        self, conn: Conn, tenant_id: TenantId, *, vault: KeyVault, version: int, limit: int
    ) -> int:
        """Returns how many values this batch dealt with (re-sealed, or skipped for the first
        time), so ``reseal_all`` carries on past a batch of values that will not open and
        stops once nothing is left."""
        skipped = self.skipped.setdefault(tenant_id, set())
        dealt = 0
        found = repo.sealed_below_version(conn, self._column, version, limit, sorted(skipped))
        for outbox_id, old in found:
            dealt += 1
            try:
                plain = self._open(
                    Sealed.decode(old),
                    tenant_id=tenant_id,
                    purpose=self._purpose,
                    vault=vault,
                    conn=conn,
                    bind=place(self._purpose, outbox_id),
                )
            except GivingError:
                skipped.add(outbox_id)
                continue
            new = self._seal(
                plain,
                tenant_id=tenant_id,
                purpose=self._purpose,
                vault=vault,
                conn=conn,
                bind=place(self._purpose, outbox_id),
            ).encode()
            # A value changed meanwhile is newer: the swap leaves it.
            repo.swap_sealed(conn, self._column, outbox_id, old, new)
        return dealt


class OutboxParamsResealer(OutboxColumnResealer):
    """``outbox_emails.params_sealed``."""

    name: Final = "outbox_emails.params_sealed"


class OutboxRecipientResealer(OutboxColumnResealer):
    """``outbox_emails.recipient_sealed`` (migration 0003 lets the program re-seal it)."""

    name: Final = "outbox_emails.recipient_sealed"
    _column = "recipient_sealed"
    _purpose = SealPurpose.OUTBOX_RECIPIENT


def outbox_resealers(
    *, seal: SealFunction, open_sealed: OpenFunction
) -> tuple[OutboxParamsResealer, OutboxRecipientResealer]:
    """Notify's resealers, for ``vault.rotation.reseal_all``."""
    return (
        OutboxParamsResealer(seal=seal, open_sealed=open_sealed),
        OutboxRecipientResealer(seal=seal, open_sealed=open_sealed),
    )
