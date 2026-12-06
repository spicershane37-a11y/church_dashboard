# SPDX-License-Identifier: AGPL-3.0-or-later
"""The few lists the screens need that no package's API offers yet (hand-back note, shared
problem 1). Read-only ``select`` statements, each run in the request's own ``tenant_tx`` (row
security shows only this church's rows), each called only **after** ``authz.decide`` allowed
the screen it serves, and none returning a name, an email or any sealed value.

* ``schedules_for_giver``: a giver's own repeating gifts (Manage My Giving; ``SchedulerApi``
  has no list);
* ``payouts``: the church's deposits, newest first (the deposits screen; ``ReconcileApi`` has
  no list). A deposit's amount is the church's bank deposit, not anyone's gift;
* ``lines_to_explain`` and ``changes_to_explain``: processor lines that are no gift's
  (reserves, the processor's adjustments, re-sent payouts, lump fees) and payout status
  changes after a signed month, still waiting for an officer (decision 8). A charge, refund,
  dispute or return line is never listed here: it is one giver's money (decision 13);
* ``people``: the church's users with their roles (the roles screen; ``AuthApi`` has no list
  and their names are sealed, so the screen shows ids);
* ``processor_accounts``: status only (the set-up checklist);
* ``fund_has_live_schedules``: decision 34 says a fund with live repeating gifts cannot be
  closed, and ``LedgerApi.archive_fund`` does not refuse it yet (shared problem 2): the fund
  screen asks first, the safer side.

Each should move to its owner's API (P06, P08, P09, P04) in a later change.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import TYPE_CHECKING, Final

from giving.contracts.provider import PayoutLineCategory

if TYPE_CHECKING:
    from giving.core.ids import FundId, GiverId
    from giving.db.pool import Conn

NOT_A_GIFT: Final = (
    PayoutLineCategory.ADJUSTMENT,
    PayoutLineCategory.RESERVE,
    PayoutLineCategory.PAYOUT_REVERSAL,
    PayoutLineCategory.FEE,
    PayoutLineCategory.OTHER,
)
"""Line categories that are the processor's own, never one giver's gift or correction."""


@dataclass(frozen=True, slots=True)
class ScheduleView:
    id: str
    fund_id: str
    amount_cents: int
    fee_cover_cents: int
    cadence: str
    next_due_date: date | None
    status: str
    payment_method_id: str | None
    method_kind: str | None


def schedules_for_giver(conn: Conn, giver_id: GiverId) -> list[ScheduleView]:
    rows = conn.execute(
        "select id, fund_id, amount_cents, fee_cover_cents, cadence, next_due_date, status,"
        " payment_method_id, method_kind from schedules where giver_id = %s"
        " and status <> 'pending_setup' order by created_at desc, id",
        (giver_id,),
    ).fetchall()
    return [
        ScheduleView(
            id=str(r[0]),
            fund_id=str(r[1]),
            amount_cents=int(r[2]),
            fee_cover_cents=int(r[3]),
            cadence=str(r[4]),
            next_due_date=r[5],
            status=str(r[6]),
            payment_method_id=None if r[7] is None else str(r[7]),
            method_kind=None if r[8] is None else str(r[8]),
        )
        for r in rows
    ]


@dataclass(frozen=True, slots=True)
class PayoutView:
    id: str
    arrival_date: date
    amount_cents: int
    processor_status: str
    reconcile_status: str


def payouts(conn: Conn, *, limit: int = 100) -> list[PayoutView]:
    rows = conn.execute(
        "select id, arrival_date, amount_cents, processor_status, reconcile_status"
        " from payouts order by arrival_date desc, id limit %s",
        (limit,),
    ).fetchall()
    return [PayoutView(str(r[0]), r[1], int(r[2]), str(r[3]), str(r[4])) for r in rows]


@dataclass(frozen=True, slots=True)
class LineToExplain:
    id: str
    payout_id: str
    category: str
    net_cents: int


def lines_to_explain(conn: Conn) -> list[LineToExplain]:
    rows = conn.execute(
        "select l.id, l.payout_id, l.category, l.net_cents from payout_lines l"
        " join payouts p on p.id = l.payout_id"
        " where l.ack_code is null and l.gift_id is null and l.adjustment_id is null"
        " and l.category = any(%s) and p.reconcile_status = 'mismatch'"
        " order by l.created_at, l.id",
        ([c.value for c in NOT_A_GIFT],),
    ).fetchall()
    return [LineToExplain(str(r[0]), str(r[1]), str(r[2]), int(r[3])) for r in rows]


@dataclass(frozen=True, slots=True)
class ChangeToExplain:
    id: str
    payout_id: str
    from_status: str
    to_status: str


def changes_to_explain(conn: Conn) -> list[ChangeToExplain]:
    rows = conn.execute(
        "select id, payout_id, from_status, to_status from payout_status_changes"
        " where ack_code is null order by seen_at, id"
    ).fetchall()
    return [ChangeToExplain(str(r[0]), str(r[1]), str(r[2]), str(r[3])) for r in rows]


@dataclass(frozen=True, slots=True)
class Person:
    id: str
    status: str
    roles: tuple[str, ...]
    pending: tuple[tuple[str, datetime], ...]


def people(conn: Conn, *, at: datetime) -> list[Person]:
    users = conn.execute("select id, status from users order by created_at, id").fetchall()
    grants = conn.execute(
        "select user_id, role, effective_at from user_roles order by role"
    ).fetchall()
    found: list[Person] = []
    for user_id, status in users:
        mine = [(str(g[1]), g[2]) for g in grants if g[0] == user_id]
        found.append(
            Person(
                id=str(user_id),
                status=str(status),
                roles=tuple(role for role, when in mine if when <= at),
                pending=tuple((role, when) for role, when in mine if when > at),
            )
        )
    return found


@dataclass(frozen=True, slots=True)
class AccountView:
    id: str
    processor: str
    mode: str
    status: str
    has_secret: bool


def processor_accounts(conn: Conn) -> list[AccountView]:
    rows = conn.execute(
        "select id, processor, mode, status, webhook_secret_sealed is not null"
        " from provider_accounts order by created_at, id"
    ).fetchall()
    return [AccountView(str(r[0]), str(r[1]), str(r[2]), str(r[3]), bool(r[4])) for r in rows]


def fund_has_live_schedules(conn: Conn, fund_id: FundId) -> bool:
    row = conn.execute(
        "select exists (select 1 from schedules where fund_id = %s"
        " and status in ('pending_setup', 'active', 'paused'))",
        (fund_id,),
    ).fetchone()
    return bool(row and row[0])
