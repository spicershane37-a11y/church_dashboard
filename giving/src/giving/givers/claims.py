# SPDX-License-Identifier: AGPL-3.0-or-later
"""Gifts given under someone else's address (R3 F6; ``gift_claims``, migration 0011).

The give page takes any email address, so whoever types an address can attach a gift, a
saved card and a repeating gift to that address's giver. A gift or repeating gift set up on
the give page with no signed-in session of that giver is therefore attached only as
**unconfirmed** (``ClaimStatus``): it is charged (the payer agreed) and receipted to the
address, whose receipt carries a link to confirm it and a plain "This was not me" link.
Until the address's owner confirms it:

* Manage My Giving shows it only as "Is this yours?", with the two answers;
* it cannot be changed from that page (no amount, day, method, pause or stop): its card is
  not offered for the giver's other gifts either;
* it is left off the giver's year-end statement (``ledger`` ``STATEMENT_LINES``).

"Not mine" detaches it from that giver for good: it is never shown on their page or
statement, its repeating gift is stopped, the card saved with it is blocked, and the
officers are told only that it happened (no amount, no name).

A one-time gift has its own claim; a repeating gift's claim is its schedule's, and every gift
of the schedule follows it. A gift or schedule with no claim (made before migration 0011, or
a later charge of a schedule) counts as confirmed. This module reads and writes the table;
the page that answers (``web.routes.claims``) does the rest in the same transaction.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID

from giving.contracts.ledger import ClaimAnswer, ClaimStatus
from giving.core.errors import Conflict, InvalidInput
from giving.core.ids import GiftId, GiverId, ScheduleId, TenantId, parse_id

if TYPE_CHECKING:
    from giving.db.pool import Conn


@dataclass(frozen=True, slots=True)
class Claim:
    """One claim: the gift (one-time) or the schedule (repeating) it is about."""

    id: UUID
    giver_id: GiverId
    gift_id: GiftId | None
    schedule_id: ScheduleId | None
    status: ClaimStatus
    created_at: datetime

    @property
    def subject(self) -> str:
        return "schedule" if self.schedule_id is not None else "gift"


_INSERT = (
    "insert into gift_claims (tenant_id, giver_id, gift_id, schedule_id, status, created_at,"
    " decided_at, decided_by) values (%s, %s, %s, %s, %s, %s, %s, %s)"
    " returning id, giver_id, gift_id, schedule_id, status, created_at"
)
_GET = (
    "select id, giver_id, gift_id, schedule_id, status, created_at from gift_claims where id = %s"
)
_FOR_GIVER = (
    "select id, giver_id, gift_id, schedule_id, status, created_at from gift_claims"
    " where giver_id = %s order by created_at, id"
)
_ANSWER = (
    "update gift_claims set status = %s, decided_at = %s, decided_by = %s"
    " where id = %s and status = 'unconfirmed'"
    " returning id, giver_id, gift_id, schedule_id, status, created_at"
)


def _claim(row: tuple[Any, ...]) -> Claim:
    return Claim(
        id=row[0],
        giver_id=GiverId(row[1]),
        gift_id=None if row[2] is None else GiftId(row[2]),
        schedule_id=None if row[3] is None else ScheduleId(row[3]),
        status=ClaimStatus(row[4]),
        created_at=row[5],
    )


def record(
    conn: Conn,
    *,
    tenant_id: TenantId,
    giver_id: GiverId,
    gift_id: GiftId | None = None,
    schedule_id: ScheduleId | None = None,
    confirmed: bool,
    at: datetime,
) -> Claim:
    """The claim of a gift or schedule just set up on the give page: ``confirmed`` only
    when the giver of the address was signed in when it was set up."""
    if (gift_id is None) == (schedule_id is None):
        raise InvalidInput("a claim is about one gift or one repeating gift")
    status = ClaimStatus.CONFIRMED if confirmed else ClaimStatus.UNCONFIRMED
    row = conn.execute(
        _INSERT,
        (
            tenant_id, giver_id, gift_id, schedule_id, status.value, at,
            at if confirmed else None, ClaimAnswer.SESSION.value if confirmed else None,
        ),
    ).fetchone()  # fmt: skip
    assert row is not None  # noqa: S101 - insert ... returning always returns the row
    return _claim(row)


def parse_claim_id(text: str) -> UUID:
    """A claim id from an address, or ``InvalidInput``."""
    return parse_id(text)


def get(conn: Conn, claim_id: UUID, *, for_update: bool = False) -> Claim | None:
    row = conn.execute(_GET + (" for update" if for_update else ""), (claim_id,)).fetchone()
    return None if row is None else _claim(row)


_OF_SUBJECT = (
    "select id, giver_id, gift_id, schedule_id, status, created_at from gift_claims"
    " where (%(schedule)s::uuid is not null and schedule_id = %(schedule)s::uuid)"
    " or (%(schedule)s::uuid is null and gift_id = %(gift)s::uuid)"
)


def of_subject(
    conn: Conn, *, gift_id: GiftId | None = None, schedule_id: ScheduleId | None = None
) -> Claim | None:
    """The claim a gift follows (its schedule's when it has one, else its own), or a
    schedule's; ``None`` when there is none (it counts as confirmed)."""
    row = conn.execute(_OF_SUBJECT, {"schedule": schedule_id, "gift": gift_id}).fetchone()
    return None if row is None else _claim(row)


def for_giver(conn: Conn, giver_id: GiverId) -> list[Claim]:
    """Every claim attached to this giver, oldest first."""
    rows = conn.execute(_FOR_GIVER, (giver_id,)).fetchall()
    return [_claim(row) for row in rows]


def answer(
    conn: Conn, claim_id: UUID, status: ClaimStatus, *, by: ClaimAnswer, at: datetime
) -> Claim:
    """Record the address owner's answer, once (the database refuses a second). ``Conflict``
    when the claim was already answered."""
    if status is ClaimStatus.UNCONFIRMED:
        raise InvalidInput("an answer confirms a claim or says it is not theirs")
    row = conn.execute(_ANSWER, (status.value, at, by.value, claim_id)).fetchone()
    if row is None:
        raise Conflict("this gift was already confirmed or disowned")
    return _claim(row)


__all__ = ["Claim", "answer", "for_giver", "get", "of_subject", "parse_claim_id", "record"]
