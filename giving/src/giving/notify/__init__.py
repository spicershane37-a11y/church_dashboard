# SPDX-License-Identifier: AGPL-3.0-or-later
"""Email outbox, receipts, notices and year-end statements (P11).

* ``templates``   every word a person reads, versioned, every one marked DRAFT
* ``outbox``      ``Outbox``: the ``enqueue_email`` every package calls (de-duplicated)
* ``delivery``    ``Delivery`` sends due emails through an ``EmailSender``;
                  ``ConsoleSender`` is the only sender in this build (nothing leaves the
                  machine, decision D21)
* ``statements``  year-end statements, corrected versions, the sealed copy kept
* ``summary``     the officers' monthly copy of the audit chain head
* ``deps``        what notify is given at start-up (the other packages' APIs, links)
* ``repository``  every SQL statement notify runs

Notify is the only writer of ``outbox_emails`` and ``statements``.
"""

from giving.notify.delivery import ConsoleSender, Delivery, DeliveryReport
from giving.notify.deps import BaseUrlLinks, LinkBuilder, NotifyDeps
from giving.notify.outbox import Outbox
from giving.notify.statements import PreparedStatement, Statements, YearReport
from giving.notify.summary import queue_monthly_summary

__all__ = [
    "BaseUrlLinks",
    "ConsoleSender",
    "Delivery",
    "DeliveryReport",
    "LinkBuilder",
    "NotifyDeps",
    "Outbox",
    "PreparedStatement",
    "Statements",
    "YearReport",
    "queue_monthly_summary",
]
