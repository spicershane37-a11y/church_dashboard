# SPDX-License-Identifier: AGPL-3.0-or-later
"""The SQL checkout reads (decision D4: explicit SQL, in one module per package).

P05 **writes no table** (``docs/dev/package-contracts.md``): every change goes through the
owners' APIs. It reads a few rows that those APIs do not return (a schedule being set up, its
authorization, and the checkouts a sweep must look at) and takes the transaction-level
advisory locks of ``contracts.scheduler.LockName``: ``CHECKOUT`` so that the giver's return and
the processor's event, arriving together, complete a checkout one after the other, and
``CUSTOMER`` so that one giver's two tabs never start two pages at once (decision 5).
Attempts are read through ``LedgerApi.get_attempt``/``latest_attempt``, never here
(contract-gaps 25).

Every query runs in the caller's ``tenant_tx``: row-level security shows only that church's
rows, and none of these queries reads the database clock.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import TYPE_CHECKING, Final, Protocol

from giving.contracts.ledger import Cadence, ScheduleStatus
from giving.contracts.provider import MethodKind
from giving.contracts.scheduler import ADVISORY_XACT_LOCK, LockName, lock_text_for_ref
from giving.core.ids import (
    AuthorizationId,
    FundId,
    GiftId,
    GiverId,
    PaymentMethodId,
    ProviderAccountId,
    ScheduleId,
)
from giving.core.money import Cents

if TYPE_CHECKING:
    from giving.core.ids import TenantId
    from giving.db.pool import Conn

BATCH: Final = 500
"""At most this many rows of each kind per sweep of ``expire_abandoned``; the next sweep
takes the rest. Rows set aside (``stuck_items``) are left out in SQL, so they never starve
the others (review checkout F12)."""


@dataclass(frozen=True, slots=True)
class ScheduleRow:
    """A schedule as checkout needs it."""

    id: ScheduleId
    giver_id: GiverId
    fund_id: FundId
    status: ScheduleStatus
    method_kind: MethodKind | None
    amount_cents: Cents
    fee_cover_cents: Cents
    cadence: Cadence
    start_date: date
    next_due_date: date | None
    anchor_weekday: int | None
    anchor_day_1: int | None
    anchor_day_2: int | None
    setup_checkout_ref: str | None
    setup_provider_account_id: ProviderAccountId | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class AuthorizationRow:
    """The schedule's unrevoked authorization, and the method named on it (if yet)."""

    id: AuthorizationId
    payment_method_id: PaymentMethodId | None


@dataclass(frozen=True, slots=True)
class ReadySchedule:
    """A schedule still being set up whose method has become usable."""

    schedule_id: ScheduleId
    authorization_id: AuthorizationId
    payment_method_id: PaymentMethodId


class CheckoutReads(Protocol):
    """What checkout reads directly. ``PgCheckoutReads`` is the real one; tests may stub it."""

    def lock_reference(self, conn: Conn, tenant_id: TenantId, reference: str) -> None: ...
    def lock_customer(self, conn: Conn, tenant_id: TenantId, giver_id: GiverId) -> None: ...
    def schedule(self, conn: Conn, schedule_id: ScheduleId) -> ScheduleRow | None: ...
    def first_gift(self, conn: Conn, schedule_id: ScheduleId) -> GiftId | None: ...
    def live_authorization(
        self, conn: Conn, schedule_id: ScheduleId
    ) -> AuthorizationRow | None: ...
    def open_checkouts(self, conn: Conn, *, started_before: datetime) -> list[GiftId]: ...
    def pending_setups(self, conn: Conn, *, created_before: datetime) -> list[ScheduleId]: ...
    def ready_schedules(self, conn: Conn) -> list[ReadySchedule]: ...


_SCHEDULE = """
select id, giver_id, fund_id, status, method_kind, amount_cents, fee_cover_cents, cadence,
       start_date, next_due_date, anchor_weekday, anchor_day_1, anchor_day_2,
       setup_checkout_ref, setup_provider_account_id, created_at
from schedules
where id = %s
"""

# Only a pending_setup schedule is ever asked for its first gift (P03 refuses any gift but the
# one due on the start date while a schedule is being set up), so any gift is the first one.
_FIRST_GIFT = """
select id from gifts where schedule_id = %s order by created_at, id limit 1
"""

_LIVE_AUTHORIZATION = """
select id, payment_method_id
from authorizations
where schedule_id = %s and revoked_at is null
order by accepted_at desc, id
limit 1
"""

# Each sweep query leaves out the items set aside in stuck_items (kind checkout_expiry).

# A gift waiting on a hosted page (pending), or whose start stopped before the page was
# named (created: the crash between the processor call and the second transaction, R5).
_OPEN_CHECKOUTS = """
select g.id
from gifts g
join gift_attempts a on a.tenant_id = g.tenant_id and a.gift_id = g.id
where g.status in ('created', 'pending')
  and a.kind = 'checkout'
  and a.status = 'started'
  and a.started_at <= %s
  and not exists (
    select 1 from stuck_items k
    where k.tenant_id = g.tenant_id and k.kind = 'checkout_expiry'
      and k.subject_id = g.id::text and k.status = 'set_aside')
order by a.started_at, g.id
limit %s
"""

# A schedule being set up on a set-up page (no first gift) that the giver has not finished:
# its authorization names no method yet.
_PENDING_SETUPS = """
select s.id
from schedules s
where s.status = 'pending_setup'
  and s.created_at <= %s
  and not exists (
    select 1 from gifts g where g.tenant_id = s.tenant_id and g.schedule_id = s.id)
  and not exists (
    select 1 from authorizations a
    where a.tenant_id = s.tenant_id and a.schedule_id = s.id and a.payment_method_id is not null)
  and not exists (
    select 1 from stuck_items k
    where k.tenant_id = s.tenant_id and k.kind = 'checkout_expiry'
      and k.subject_id = s.id::text and k.status = 'set_aside')
order by s.created_at, s.id
limit %s
"""

# A schedule being set up whose live authorization names an active method of the schedule's
# own kind (review checkout F12: a method of another kind would never activate it).
_READY_SCHEDULES = """
select s.id, a.id, a.payment_method_id
from schedules s
join authorizations a
  on a.tenant_id = s.tenant_id and a.schedule_id = s.id and a.revoked_at is null
join payment_methods m on m.tenant_id = a.tenant_id and m.id = a.payment_method_id
where s.status = 'pending_setup' and m.status = 'active' and m.kind = s.method_kind
  and not exists (
    select 1 from stuck_items k
    where k.tenant_id = s.tenant_id and k.kind = 'checkout_expiry'
      and k.subject_id = s.id::text and k.status = 'set_aside')
order by s.created_at, s.id
limit %s
"""


class PgCheckoutReads:
    """``CheckoutReads`` in SQL."""

    def lock_reference(self, conn: Conn, tenant_id: TenantId, reference: str) -> None:
        """Hold ``LockName.CHECKOUT`` on one checkout reference (a gift or schedule id) of
        the church until the transaction ends, so two completions of one checkout run one
        after the other."""
        conn.execute(
            ADVISORY_XACT_LOCK, (lock_text_for_ref(LockName.CHECKOUT, tenant_id, reference),)
        )

    def lock_customer(self, conn: Conn, tenant_id: TenantId, giver_id: GiverId) -> None:
        """Hold ``LockName.CUSTOMER`` on one giver until the transaction ends (decision 5)."""
        conn.execute(
            ADVISORY_XACT_LOCK, (lock_text_for_ref(LockName.CUSTOMER, tenant_id, str(giver_id)),)
        )

    def schedule(self, conn: Conn, schedule_id: ScheduleId) -> ScheduleRow | None:
        row = conn.execute(_SCHEDULE, (schedule_id,)).fetchone()
        if row is None:
            return None
        return ScheduleRow(
            id=ScheduleId(row[0]),
            giver_id=GiverId(row[1]),
            fund_id=FundId(row[2]),
            status=ScheduleStatus(row[3]),
            method_kind=None if row[4] is None else MethodKind(row[4]),
            amount_cents=Cents(row[5]),
            fee_cover_cents=Cents(row[6]),
            cadence=Cadence(row[7]),
            start_date=row[8],
            next_due_date=row[9],
            anchor_weekday=row[10],
            anchor_day_1=row[11],
            anchor_day_2=row[12],
            setup_checkout_ref=row[13],
            setup_provider_account_id=None if row[14] is None else ProviderAccountId(row[14]),
            created_at=row[15],
        )

    def first_gift(self, conn: Conn, schedule_id: ScheduleId) -> GiftId | None:
        row = conn.execute(_FIRST_GIFT, (schedule_id,)).fetchone()
        return None if row is None else GiftId(row[0])

    def live_authorization(self, conn: Conn, schedule_id: ScheduleId) -> AuthorizationRow | None:
        row = conn.execute(_LIVE_AUTHORIZATION, (schedule_id,)).fetchone()
        if row is None:
            return None
        method = None if row[1] is None else PaymentMethodId(row[1])
        return AuthorizationRow(id=AuthorizationId(row[0]), payment_method_id=method)

    def open_checkouts(self, conn: Conn, *, started_before: datetime) -> list[GiftId]:
        rows = conn.execute(_OPEN_CHECKOUTS, (started_before, BATCH)).fetchall()
        return [GiftId(r[0]) for r in rows]

    def pending_setups(self, conn: Conn, *, created_before: datetime) -> list[ScheduleId]:
        rows = conn.execute(_PENDING_SETUPS, (created_before, BATCH)).fetchall()
        return [ScheduleId(r[0]) for r in rows]

    def ready_schedules(self, conn: Conn) -> list[ReadySchedule]:
        rows = conn.execute(_READY_SCHEDULES, (BATCH,)).fetchall()
        return [
            ReadySchedule(
                schedule_id=ScheduleId(r[0]),
                authorization_id=AuthorizationId(r[1]),
                payment_method_id=PaymentMethodId(r[2]),
            )
            for r in rows
        ]
