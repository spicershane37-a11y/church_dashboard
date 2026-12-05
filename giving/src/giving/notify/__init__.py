# SPDX-License-Identifier: AGPL-3.0-or-later
"""Email outbox, receipts, notices and year-end statements (P11).

* ``templates``   every word a person reads, versioned, every one marked DRAFT
* ``outbox``      ``Outbox``: the ``enqueue_email`` every package calls (de-duplicated)
* ``delivery``    ``Delivery`` sends due emails through an ``EmailSender``;
                  ``ConsoleSender`` is the only sender in this build (nothing leaves the
                  machine, decision D21)
* ``statements``  ``Statements`` (``StatementsApi``): year-end statements, corrected
                  versions, re-sends, the sealed copy kept
* ``summary``     the officers' weekly digest and monthly copy of the audit chain head
* ``rotation``    the ``Resealer`` for the outbox's sealed parameters
* ``deps``        what notify is given at start-up (the other packages' APIs, links)
* ``repository``  every SQL statement notify runs

Notify is the only writer of ``outbox_emails`` and ``statements``.
"""

from typing import TYPE_CHECKING

from giving.notify.delivery import ConsoleSender, Delivery, DeliveryReport
from giving.notify.deps import BaseUrlLinks, LinkBuilder, NotifyDeps
from giving.notify.outbox import Outbox
from giving.notify.rotation import (
    OutboxParamsResealer,
    OutboxRecipientResealer,
    outbox_resealers,
)
from giving.notify.statements import PreparedStatement, Statements, YearReport
from giving.notify.summary import iso_week, queue_monthly_summary, queue_weekly_digest

if TYPE_CHECKING:  # mypy --strict proves each class meets its frozen contract
    from giving.contracts.email import EmailSender, EnqueueEmail, StatementsApi
    from giving.contracts.vault import Resealer

    def _meets_the_contracts(
        outbox: Outbox,
        statements: Statements,
        sender: ConsoleSender,
        resealer: OutboxParamsResealer,
        recipients: OutboxRecipientResealer,
    ) -> tuple[EnqueueEmail, StatementsApi, EmailSender, Resealer, Resealer]:
        return outbox, statements, sender, resealer, recipients


__all__ = [
    "BaseUrlLinks",
    "ConsoleSender",
    "Delivery",
    "DeliveryReport",
    "LinkBuilder",
    "NotifyDeps",
    "Outbox",
    "OutboxParamsResealer",
    "OutboxRecipientResealer",
    "PreparedStatement",
    "Statements",
    "YearReport",
    "iso_week",
    "outbox_resealers",
    "queue_monthly_summary",
    "queue_weekly_digest",
]
