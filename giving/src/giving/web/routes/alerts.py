# SPDX-License-Identifier: AGPL-3.0-or-later
"""The officers' list of past alerts (``.../church/alerts``; build-notes/screens.md item 4).

Behind ``VIEW_ALERTS`` (officers). ``Guard.view_alerts`` decides and logs the viewing,
committed, before anything is read (decision 15); ``notify.alerts.officer_alerts`` then reads
the outbox's keys and statuses only, with that decision. Each row says what the alert was
about (its plain title), the day it is about, when it was queued and whether it went out.
No subject id, no address and nothing sealed is shown or opened.
"""

from __future__ import annotations

from typing import Final

from fastapi import APIRouter, Request
from fastapi.responses import Response

from giving.notify.alerts import officer_alerts
from giving.notify.templates import ALERT_WORDS
from giving.web import wording
from giving.web.context import church_tx, page, web_of
from giving.web.routes.officer import user

router = APIRouter()
SHOWN: Final = 100


@router.get("/c/{slug}/church/alerts")
def alerts(request: Request, slug: str) -> Response:
    services = web_of(request).services
    with church_tx(request, slug) as church:
        decision = services.guard.view_alerts(
            church.conn, user(church), services.tenancy.get_policy(church.conn),
            at=church.at, limit=SHOWN,
        )  # fmt: skip
        rows = [
            {
                "what": ALERT_WORDS[alert.code][0],
                "day": alert.day,
                "queued": alert.queued_at.date(),
                "outcome": wording.ALERT_STATE[alert.state.value],
                "copies": alert.copies,
            }
            for alert in officer_alerts(church.conn, decision=decision, limit=SHOWN)
        ]
        return page(
            request, "church_alerts.html", title="Past alerts",
            church_name=church.tenant.display_name, base=church.base, alerts=rows,
        )  # fmt: skip
