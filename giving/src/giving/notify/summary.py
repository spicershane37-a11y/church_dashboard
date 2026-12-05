# SPDX-License-Identifier: AGPL-3.0-or-later
"""The monthly summary of the record of who did what (review L7).

Each month the church's officers are emailed the latest entry number of the church's audit
chain and its hash. A copy outside the database is what makes the chain worth having: if
anyone rewrites past entries and recomputes the hashes, the head no longer matches the copy
the officers hold. ``AUDIT_MONTHLY_SUMMARY`` carries ``month``, ``head_seq`` and
``head_hash``; the email goes to every active officer, once per month each.

The monthly job (I1's command line or scheduler) calls ``queue_monthly_summary`` in the
church's ``tenant_tx`` once a month for the month just ended.
"""

from __future__ import annotations

from datetime import datetime

from giving.contracts.audit import ZERO_HASH
from giving.contracts.email import Recipient, RecipientKind, TemplateKind
from giving.contracts.vault import KeyVault
from giving.core.ids import OutboxEmailId
from giving.db.pool import Conn
from giving.notify import repository as repo
from giving.notify.outbox import Outbox


def queue_monthly_summary(
    outbox: Outbox, conn: Conn, month: str, *, vault: KeyVault, at: datetime
) -> OutboxEmailId | None:
    """Queue this month's summary with the chain head as it stands now (``0`` and 64 zeros
    when the record is still empty). ``month`` is ``YYYY-MM``."""
    seq, head = repo.audit_head(conn) or (0, ZERO_HASH)
    return outbox(
        conn,
        kind=TemplateKind.AUDIT_MONTHLY_SUMMARY,
        recipient=Recipient(RecipientKind.OFFICERS),
        params={"month": month, "head_seq": seq, "head_hash": head.hex()},
        vault=vault,
        at=at,
    )
