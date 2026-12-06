# SPDX-License-Identifier: AGPL-3.0-or-later
"""The officers' list of past alerts (build-notes/screens.md, item 4).

Every officer alert is an ``officer_alert`` row in the outbox, one per officer (or one to
the church's contact address), keyed ``officer_alert:<code>:<subject>:<day>[:<who>]``
(``contracts.email.dedupe_key_for``). The list is read from those keys and statuses alone:
**nothing sealed is opened** (no address, no parameter), and the subject id is not shown, so
the list carries what an alert was about, when, and whether it went out, and nothing about
any giver. Copies of one alert (one per officer) are counted together.

``officer_alerts`` takes the ``Decision`` that ``authz`` made for ``VIEW_ALERTS`` on this
church's ``ALERTS`` resource and refuses any other (decision 14's binding).
"""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING, Final

from giving.contracts.authz import Action, ResourceKind, require_decision_for
from giving.contracts.email import AlertCode, AlertState, OutboxStatus, PastAlert
from giving.notify import repository as repo

if TYPE_CHECKING:
    from datetime import datetime

    from giving.contracts.authz import Decision
    from giving.db.pool import Conn

ROWS_READ: Final = 1000
"""At most this many outbox rows are read for one list (copies included)."""


def _state(statuses: list[OutboxStatus]) -> AlertState:
    if OutboxStatus.QUEUED in statuses:
        return AlertState.WAITING
    if OutboxStatus.FAILED in statuses:
        return AlertState.NOT_SENT
    if all(s is OutboxStatus.CANCELLED for s in statuses):
        return AlertState.CANCELLED
    return AlertState.SENT


def officer_alerts(conn: Conn, *, decision: Decision, limit: int = 100) -> list[PastAlert]:
    """The church's newest alerts, newest first, at most ``limit`` (module docstring)."""
    require_decision_for(
        decision,
        tenant_id=repo.current_church(conn),
        actions=frozenset({Action.VIEW_ALERTS}),
        kind=ResourceKind.ALERTS,
    )
    grouped: dict[str, tuple[AlertCode, date, list[OutboxStatus], list[datetime]]] = {}
    for key, status, created_at in repo.officer_alert_rows(conn, limit=ROWS_READ):
        parts = key.split(":")
        base = ":".join(parts[:4])
        try:
            code = AlertCode(parts[1])
            day = date.fromisoformat(parts[3])
        except (IndexError, ValueError):
            continue  # not an alert key this build writes: never shown, never guessed at
        entry = grouped.setdefault(base, (code, day, [], []))
        entry[2].append(status)
        entry[3].append(created_at)
    alerts = [
        PastAlert(code=code, day=day, queued_at=min(times), state=_state(statuses),
                  copies=len(statuses))  # fmt: skip
        for code, day, statuses, times in grouped.values()
    ]
    alerts.sort(key=lambda a: a.queued_at, reverse=True)
    return alerts[:limit]
