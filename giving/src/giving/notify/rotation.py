# SPDX-License-Identifier: AGPL-3.0-or-later
"""Notify's ``Resealer`` (``contracts.vault``; contract-gaps 40, review N16).

``outbox_emails.params_sealed`` is the one sealed column notify rewrites (a sign-in link's
token is wiped once the email is settled), so it is re-sealed under the church's current
seal key like any other column a package owns: in batches, each value replaced only if it
has not changed since it was read (compare and swap), a value that will not open skipped and
counted, never stopping the run.

``outbox_emails.recipient_sealed`` and ``statements.content_sealed`` are kept as written
(the record of which address an email went to, and the exact statement sent): the program's
login may not update them, so their old seal keys stay needed while those rows are kept
(``vault.rotation`` module docstring).
"""

from __future__ import annotations

from typing import Final

from giving.contracts.vault import KeyVault, OpenFunction, Sealed, SealFunction, SealPurpose
from giving.core.errors import GivingError
from giving.core.ids import OutboxEmailId, TenantId
from giving.db.pool import Conn
from giving.notify import repository as repo


class OutboxParamsResealer:
    """Re-seals ``outbox_emails.params_sealed``. Built with P02's ``seal`` and
    ``open_sealed``; handed to ``vault.rotation.reseal_all`` by I1."""

    name: Final = "outbox_emails.params_sealed"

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
        for outbox_id, old in repo.params_below_version(conn, version, limit, sorted(skipped)):
            dealt += 1
            try:
                plain = self._open(
                    Sealed.decode(old),
                    tenant_id=tenant_id,
                    purpose=SealPurpose.OUTBOX_PARAMS,
                    vault=vault,
                    conn=conn,
                )
            except GivingError:
                skipped.add(outbox_id)
                continue
            new = self._seal(
                plain,
                tenant_id=tenant_id,
                purpose=SealPurpose.OUTBOX_PARAMS,
                vault=vault,
                conn=conn,
            ).encode()
            repo.swap_params(conn, outbox_id, old, new)  # a value changed meanwhile is newer
        return dealt
