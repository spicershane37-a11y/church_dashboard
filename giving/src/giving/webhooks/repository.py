# SPDX-License-Identifier: AGPL-3.0-or-later
"""The SQL of P07: ``provider_events`` and the two catch-up columns of ``provider_accounts``
(decision D4: one repository module per package).

P07 is the only writer of ``provider_events`` and of ``provider_accounts.events_cursor`` /
``events_caught_up_at`` (``docs/dev/package-contracts.md``). It also **reads** one fact the
ledger's API does not offer, an attempt's gift and status (``attempt_state``); it never
writes the ledger's tables. Every function takes the church's ``tenant_tx`` connection;
row-level security limits each to that church.

**No body is ever stored (decision D15).** A row holds the event id, its type, the kind and
id of the object it is about, its mode, the processor's time for it, when we received it,
when we finished with it, the outcome and how many times we tried to apply it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Final

from giving.contracts.ledger import AttemptStatus
from giving.contracts.provider import ProviderEvent
from giving.contracts.states import ProviderEventOutcome
from giving.core.ids import AttemptId, GiftId, ProviderAccountId, ProviderEventRowId, TenantId
from giving.db.pool import Conn

EVENT_TYPE: Final = re.compile(r"^[a-z0-9_.]{1,200}$")
"""What ``provider_events.type`` accepts (the database checks the same pattern)."""

MAX_REF_LENGTH: Final = 200
"""The longest event id or object id ``provider_events`` (and ``events_cursor``) can hold."""

FINAL_OUTCOMES: Final = frozenset(
    {ProviderEventOutcome.APPLIED, ProviderEventOutcome.IGNORED, ProviderEventOutcome.FAILED}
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
    row = conn.execute(_LOCK, (event.event_id,)).fetchone()
    if row is None:  # pragma: no cover - the row was just inserted or already existed
        raise RuntimeError("the event row vanished inside its own transaction")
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


def accounts(conn: Conn) -> list[tuple[ProviderAccountId, str | None]]:
    """Every processor account of the church, whatever its status, with its catch-up
    cursor, oldest first."""
    rows = conn.execute(
        "select id, events_cursor from provider_accounts order by created_at, id"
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


def attempt_state(conn: Conn, attempt_id: AttemptId) -> tuple[GiftId, AttemptStatus] | None:
    """Read-only: which gift an attempt belongs to and its status (``None``: no such
    attempt in this church). ``LedgerApi`` has no getter for one attempt."""
    row = conn.execute(
        "select gift_id, status from gift_attempts where id = %s", (attempt_id,)
    ).fetchone()
    return None if row is None else (GiftId(row[0]), AttemptStatus(row[1]))
