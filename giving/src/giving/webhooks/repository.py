# SPDX-License-Identifier: AGPL-3.0-or-later
"""The SQL of P07: ``provider_events`` and the two catch-up columns of ``provider_accounts``
(decision D4: one repository module per package).

P07 is the only writer of ``provider_events`` and of ``provider_accounts.events_cursor`` /
``events_caught_up_at`` (``docs/dev/package-contracts.md``); it reads an account's status
only to leave pending accounts out of catch-up. It never reads or writes another package's
tables (attempts are read through ``LedgerApi.get_attempt``, review F13). Every function
takes the church's ``tenant_tx`` connection; row-level security limits each to that
church.

**No body is ever stored (decision D15).** A row holds the event id, its type, the kind and
id of the object it is about, its mode, the processor's time for it, when we received it,
when we finished with it, the outcome and how many times we tried to apply it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from giving.contracts.provider import ProviderEvent
from giving.contracts.states import ProviderEventOutcome, ProviderMode
from giving.core.ids import ProviderAccountId, ProviderEventRowId, TenantId
from giving.db.pool import Conn

EVENT_TYPE: Final = re.compile(r"^[a-z0-9_.]{1,200}$")
"""What ``provider_events.type`` accepts (the database checks the same pattern)."""

MAX_REF_LENGTH: Final = 200
"""The longest event id or object id ``provider_events`` (and ``events_cursor``) can hold."""

FINAL_OUTCOMES: Final = frozenset(
    {
        ProviderEventOutcome.APPLIED,
        ProviderEventOutcome.IGNORED,
        ProviderEventOutcome.SKIPPED,
        ProviderEventOutcome.FAILED,
    }
)
"""An event recorded with one of these is finished: a repeat changes nothing. An event left
``retry_later`` (or, never committed, ``received``) is tried again when it comes back."""


def storable(event: ProviderEvent) -> bool:
    """Whether ``event`` fits ``provider_events``: a plain type and ids of at most 200
    characters. A processor event that does not fit is refused, never truncated."""
    return (
        EVENT_TYPE.match(event.type) is not None
        and len(event.event_id) <= MAX_REF_LENGTH
        and len(event.object_ref) <= MAX_REF_LENGTH
    )


@dataclass(frozen=True, slots=True)
class RecordedEvent:
    """Our row for one processor event, locked for the rest of the transaction."""

    row_id: ProviderEventRowId
    outcome: ProviderEventOutcome
    tries: int


_CLAIM = """
insert into provider_events (tenant_id, provider_account_id, event_id, type, object_kind,
                             object_ref, livemode, created_at, received_at, outcome, tries)
values (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'received', 0)
on conflict (tenant_id, event_id) do nothing
"""

_LOCK = "select id, outcome, tries from provider_events where event_id = %s for update"
_LOCK_ROW = "select id, outcome, tries from provider_events where id = %s for update"
_OUTCOME = "select outcome from provider_events where event_id = %s"


def event_outcome(conn: Conn, event_id: str) -> ProviderEventOutcome | None:
    """The recorded outcome of an event, read without locking (``None``: not recorded)."""
    row = conn.execute(_OUTCOME, (event_id,)).fetchone()
    return None if row is None else ProviderEventOutcome(row[0])


def claim_event(
    conn: Conn,
    *,
    tenant_id: TenantId,
    account_id: ProviderAccountId,
    event: ProviderEvent,
    received_at: datetime,
) -> RecordedEvent:
    """Insert the event's row if it is new, then lock and return the row (new or old).

    ``(tenant_id, event_id)`` is unique: a second delivery of the same event, even one
    running at the same moment in another transaction, waits here for the first to commit
    and then finds its row and outcome. This is what stops a repeat (contracts.webhooks).
    """
    conn.execute(
        _CLAIM,
        (
            tenant_id,
            account_id,
            event.event_id,
            event.type,
            event.object_kind.value,
            event.object_ref,
            event.livemode,
            event.created_at,
            received_at,
        ),
    )
    return _recorded(conn.execute(_LOCK, (event.event_id,)).fetchone())


def lock_event(conn: Conn, row_id: ProviderEventRowId) -> RecordedEvent:
    """Lock our row for an event recorded earlier (a new transaction re-locks it before
    applying, review F8) and return its current outcome and tries."""
    return _recorded(conn.execute(_LOCK_ROW, (row_id,)).fetchone())


def _recorded(row: tuple[Any, ...] | None) -> RecordedEvent:
    if row is None:  # pragma: no cover - rows of provider_events are never deleted
        raise RuntimeError("the event row vanished")
    return RecordedEvent(
        row_id=ProviderEventRowId(row[0]), outcome=ProviderEventOutcome(row[1]), tries=row[2]
    )


_FINISH = """
update provider_events
   set outcome = %s,
       tries = tries + 1,
       processed_at = case when %s then %s else processed_at end
 where id = %s
"""


def finish_event(
    conn: Conn, row_id: ProviderEventRowId, outcome: ProviderEventOutcome, *, at: datetime
) -> None:
    """Record one try's outcome. ``processed_at`` is set once the outcome is final."""
    conn.execute(_FINISH, (outcome.value, outcome in FINAL_OUTCOMES, at, row_id))


def account_mode(conn: Conn, account_id: ProviderAccountId) -> ProviderMode | None:
    """The account's mode (``None``: no such account in this church), read only: an event
    of the other mode is refused before the account's key is opened."""
    row = conn.execute("select mode from provider_accounts where id = %s", (account_id,))
    found = row.fetchone()
    return None if found is None else ProviderMode(found[0])


def accounts(conn: Conn) -> list[tuple[ProviderAccountId, str | None]]:
    """Every processor account of the church that is not ``pending`` (active and disabled:
    a replaced account's last events still matter), with its catch-up cursor, oldest
    first."""
    rows = conn.execute(
        "select id, events_cursor from provider_accounts where status <> 'pending'"
        " order by created_at, id"
    ).fetchall()
    return [(ProviderAccountId(row[0]), row[1]) for row in rows]


def set_cursor(
    conn: Conn,
    account_id: ProviderAccountId,
    cursor: str | None,
    *,
    caught_up_at: datetime | None,
) -> None:
    """Move the catch-up job's place for one account; ``caught_up_at`` when it reached the
    end of the processor's list (``None`` keeps the previous value)."""
    conn.execute(
        "update provider_accounts set events_cursor = %s,"
        " events_caught_up_at = coalesce(%s, events_caught_up_at) where id = %s",
        (cursor, caught_up_at, account_id),
    )
