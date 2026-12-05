# SPDX-License-Identifier: AGPL-3.0-or-later
"""The SQL checkout reads (decision D4: explicit SQL, in one module per package).

P05 **writes no table** (``docs/dev/package-contracts.md``): every change goes through the
owners' APIs. It reads a few rows that those APIs do not return (the latest checkout
attempt of a gift, a schedule being set up, its authorization, and the checkouts that may
have been abandoned) and takes a transaction-level advisory lock so that the giver's return
and the processor's event, arriving together, complete a checkout one after the other.

Every query runs in the caller's ``tenant_tx``: row-level security shows only that church's
rows, and none of these queries reads the database clock.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Final, Protocol

from giving.contracts.ledger import AttemptStatus, ScheduleStatus
from giving.contracts.provider import MethodKind
from giving.core.ids import (
    AttemptId,
    AuthorizationId,
    FundId,
    GiftId,
    GiverId,
    PaymentMethodId,
    ProviderAccountId,
    ScheduleId,
)

if TYPE_CHECKING:
    from giving.db.pool import Conn

BATCH: Final = 500
"""At most this many rows per sweep of ``expire_abandoned``; the next sweep takes the rest."""

LOCK_PREFIX: Final = "giving.checkout:"


@dataclass(frozen=True, slots=True)
class AttemptRow:
    """The latest checkout attempt of a gift."""

    id: AttemptId
    status: AttemptStatus
    payment_ref: str | None


@dataclass(frozen=True, slots=True)
class ScheduleRow:
    """A schedule as checkout needs it."""

    id: ScheduleId
    giver_id: GiverId
    fund_id: FundId
    status: ScheduleStatus
    method_kind: MethodKind | None


@dataclass(frozen=True, slots=True)
class AuthorizationRow:
    """The schedule's unrevoked authorization, and the method named on it (if yet)."""

    id: AuthorizationId
    payment_method_id: PaymentMethodId | None


@dataclass(frozen=True, slots=True)
class OpenCheckout:
    """A gift waiting on a hosted page that should have closed by now."""

    gift_id: GiftId
    checkout_ref: str
    provider_account_id: ProviderAccountId


@dataclass(frozen=True, slots=True)
class ReadySchedule:
    """A schedule still being set up whose method has become usable."""

    schedule_id: ScheduleId
    authorization_id: AuthorizationId
    payment_method_id: PaymentMethodId


class CheckoutReads(Protocol):
    """What checkout reads directly. ``PgCheckoutReads`` is the real one; tests may stub it."""

    def lock_reference(self, conn: Conn, reference: str) -> None: ...
    def latest_checkout_attempt(self, conn: Conn, gift_id: GiftId) -> AttemptRow | None: ...
    def schedule(self, conn: Conn, schedule_id: ScheduleId) -> ScheduleRow | None: ...
    def first_gift(self, conn: Conn, schedule_id: ScheduleId) -> GiftId | None: ...
    def live_authorization(
        self, conn: Conn, schedule_id: ScheduleId
    ) -> AuthorizationRow | None: ...
    def open_checkouts(self, conn: Conn, *, started_before: datetime) -> list[OpenCheckout]: ...
    def abandoned_setups(self, conn: Conn, *, created_before: datetime) -> list[ScheduleId]: ...
    def ready_schedules(self, conn: Conn) -> list[ReadySchedule]: ...


_LOCK = "select pg_advisory_xact_lock(hashtextextended(%s, 0))"

_LATEST_ATTEMPT = """
select id, status, payment_ref
from gift_attempts
where gift_id = %s and kind = 'checkout'
order by attempt_no desc
limit 1
"""

_SCHEDULE = """
select id, giver_id, fund_id, status, method_kind
from schedules
where id = %s
"""

_FIRST_GIFT = """
select g.id
from gifts g
join schedules s on s.tenant_id = g.tenant_id and s.id = g.schedule_id
where g.schedule_id = %s and g.due_date = s.start_date
"""

_LIVE_AUTHORIZATION = """
select id, payment_method_id
from authorizations
where schedule_id = %s and revoked_at is null
order by accepted_at desc, id
limit 1
"""

_OPEN_CHECKOUTS = """
select g.id, g.checkout_ref, g.provider_account_id
from gifts g
join gift_attempts a on a.tenant_id = g.tenant_id and a.gift_id = g.id
where g.status = 'pending'
  and g.checkout_ref is not null
  and a.kind = 'checkout'
  and a.status = 'started'
  and a.started_at <= %s
order by a.started_at, g.id
limit %s
"""

_ABANDONED_SETUPS = """
select s.id
from schedules s
where s.status = 'pending_setup'
  and s.created_at <= %s
  and not exists (
    select 1 from gifts g where g.tenant_id = s.tenant_id and g.schedule_id = s.id)
  and not exists (
    select 1 from authorizations a
    where a.tenant_id = s.tenant_id and a.schedule_id = s.id and a.payment_method_id is not null)
order by s.created_at, s.id
limit %s
"""

_READY_SCHEDULES = """
select s.id, a.id, a.payment_method_id
from schedules s
join authorizations a
  on a.tenant_id = s.tenant_id and a.schedule_id = s.id and a.revoked_at is null
join payment_methods m on m.tenant_id = a.tenant_id and m.id = a.payment_method_id
where s.status = 'pending_setup' and m.status = 'active'
order by s.created_at, s.id
limit %s
"""


class PgCheckoutReads:
    """``CheckoutReads`` in SQL."""

    def lock_reference(self, conn: Conn, reference: str) -> None:
        """Hold a lock on one checkout reference (a gift or schedule id) until the
        transaction ends, so two completions of one checkout run one after the other."""
        conn.execute(_LOCK, (LOCK_PREFIX + reference,))

    def latest_checkout_attempt(self, conn: Conn, gift_id: GiftId) -> AttemptRow | None:
        row = conn.execute(_LATEST_ATTEMPT, (gift_id,)).fetchone()
        if row is None:
            return None
        return AttemptRow(id=AttemptId(row[0]), status=AttemptStatus(row[1]), payment_ref=row[2])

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

    def open_checkouts(self, conn: Conn, *, started_before: datetime) -> list[OpenCheckout]:
        rows = conn.execute(_OPEN_CHECKOUTS, (started_before, BATCH)).fetchall()
        return [
            OpenCheckout(
                gift_id=GiftId(r[0]), checkout_ref=r[1], provider_account_id=ProviderAccountId(r[2])
            )
            for r in rows
        ]

    def abandoned_setups(self, conn: Conn, *, created_before: datetime) -> list[ScheduleId]:
        rows = conn.execute(_ABANDONED_SETUPS, (created_before, BATCH)).fetchall()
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
