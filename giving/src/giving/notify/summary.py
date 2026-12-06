# SPDX-License-Identifier: AGPL-3.0-or-later
"""The officers' copies of the record of who did what (review L7, decision 17).

A copy of the latest entry number of the church's audit chain and its hash, held outside the
database, is what makes the chain worth having: if anyone rewrites past entries and
recomputes the hashes, or cuts the newest ones off, the head no longer matches the copy the
officers hold.

* ``queue_weekly_digest`` (decision 17): every week, ``AUDIT_DIGEST`` with ``week``,
  ``head_seq`` and ``head_hash`` to every active officer, so a cut is noticed within a week.
  The sending is itself recorded (``audit.head_sent``), so the next head covers it.
* ``queue_monthly_summary``: the same once a month (``AUDIT_MONTHLY_SUMMARY``).
* Every other email to officers also shows the head as it is when the email is sent
  (``templates.head_line``).

I1's jobs call these in the church's ``tenant_tx``: the digest each week for the week just
ended (``iso_week``), the summary each month for the month just ended.
"""

from __future__ import annotations

from datetime import date, datetime

from giving.contracts.audit import ZERO_HASH, AuditFunction, SubjectRef
from giving.contracts.email import Recipient, RecipientKind, TemplateKind
from giving.contracts.vault import KeyVault
from giving.core.ids import OutboxEmailId
from giving.db.pool import Conn
from giving.integrity import manifest
from giving.notify import repository as repo
from giving.notify.deps import system_principal
from giving.notify.outbox import Outbox

HEAD_SENT = "audit.head_sent"  # contracts.audit.AUDIT_ACTIONS, written by notify


def iso_week(day: date) -> str:
    """``YYYY-Www``, the ISO week of ``day`` (the digest's ``week`` parameter)."""
    year, week, _ = day.isocalendar()
    return f"{year}-W{week:02d}"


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


def queue_weekly_digest(
    outbox: Outbox,
    conn: Conn,
    week: str,
    *,
    audit: AuditFunction,
    vault: KeyVault,
    at: datetime,
) -> OutboxEmailId | None:
    """Queue this week's digest with the chain head as it stands now, once per week, and
    record that it was sent (``audit.head_sent`` with ``head_seq``). ``week`` is
    ``YYYY-Www``. ``None`` (and nothing recorded) if this week's digest was queued already."""
    seq, head = repo.audit_head(conn) or (0, ZERO_HASH)
    sealed = repo.audit_sealed_count(conn)
    # The church's manifest as signed now (fix-integrity-2 item 5): kept off the server, the
    # one check of the whole protected state put back to an older consistent point.
    signed = manifest.last_known(conn, repo.current_church(conn), vault=vault)
    fingerprint = "none" if signed is None else signed.fingerprint
    made = outbox(
        conn,
        kind=TemplateKind.AUDIT_DIGEST,
        # CONFIRM N4: the contact address keeps a copy too, outside the officers.
        recipient=Recipient(RecipientKind.OFFICERS_AND_CONTACT),
        params={
            "week": week,
            "head_seq": seq,
            "head_hash": head.hex(),
            "sealed_count": sealed,
            "manifest": fingerprint,
        },
        vault=vault,
        at=at,
    )
    if made is not None:
        audit(
            conn,
            actor=system_principal(repo.current_church(conn)),
            action=HEAD_SENT,
            subject=SubjectRef(kind="audit_log", id=str(seq)),
            data={"head_seq": seq},
            occurred_at=at,
            vault=vault,
        )
    return made
