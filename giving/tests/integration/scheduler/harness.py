# SPDX-License-Identifier: AGPL-3.0-or-later
"""Small in-test stand-ins for the packages the scheduler calls (P01, P02, P03, P04, P11),
and a world to run it in.

The other packages are being built at the same time, so the scheduler's tests use these.
They follow the contracts' docstrings and write through ``giving_app`` with the real schema,
so the database's own rules (one gift per schedule and date, one open attempt per gift, the
status machines, an active schedule needs its authorization) are exercised for real.

``ScriptedProvider`` is a minimal processor following the ``PaymentProvider`` contract for
the two calls the scheduler makes: ``charge_saved`` keeps each idempotency key's first
result and returns it again for an identical request, as Stripe documents (decision D32),
and raises ``OutcomeUnknown`` when scripted to; ``find_payment_for_attempt`` searches the
payments it made by attempt reference.

``SimulatedCrash`` is a ``BaseException``: like a killed process, nothing in the program
catches it, every open transaction rolls back, and the pool takes the connection back.
"""

from __future__ import annotations

import itertools
import threading
from collections import deque
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from typing import Any

import pytest
from psycopg import errors as pg_errors

from giving.contracts.authz import ChurchPolicy
from giving.contracts.email import (
    Recipient,
    TemplateKind,
    check_params,
    dedupe_key_for,
)
from giving.contracts.givers import GiverRecord, PaymentMethodRecord
from giving.contracts.ledger import (
    AttemptKind,
    AttemptOutcome,
    AttemptRecord,
    AttemptStatus,
    Cadence,
    GiftRecord,
    GiftStatus,
    GiverStatus,
    NewGift,
    PaymentFacts,
    PaymentMethodStatus,
    effective_date_for,
    gift_transition_allowed,
    idempotency_key_for,
)
from giving.contracts.provider import (
    BoundProvider,
    CardBrand,
    ChargeResult,
    ChargeStatus,
    FailureCode,
    Funding,
    LookupResult,
    MethodKind,
    OutcomeUnknown,
    PaymentLookup,
    PaymentState,
    PaymentStatus,
    ProviderError,
    ProviderUnavailable,
    SavedChargeRequest,
)
from giving.contracts.reasons import GiftEventReason, RevocationReason
from giving.contracts.scheduler import NewSchedule
from giving.contracts.settings import (
    STANDARD_CARD_RATE,
    ChurchProfile,
    Features,
    FeeRates,
    Limits,
)
from giving.contracts.states import ProcessorName, ProviderMode, TenantStatus
from giving.contracts.tenancy import Switches, TenantRecord, TenantSettings
from giving.core.clock import FakeClock, local_date
from giving.core.errors import Conflict, NotFound, SwitchedOff
from giving.core.ids import (
    AttemptId,
    AuthorizationId,
    FundId,
    GiftId,
    GiverId,
    PaymentMethodId,
    ProviderAccountId,
    ScheduleId,
    TenantId,
)
from giving.core.money import Cents
from giving.db.pool import Conn, Pool
from giving.db.tx import service_tx, tenant_tx
from giving.scheduler import Scheduler, SchedulerDeps
from tests.fixtures.factories import (
    account_for,
    insert_authorization,
    insert_fund,
    insert_giver,
    insert_payment_method,
    make_church,
    prepare_for_activation,
)

ZONE = "America/New_York"


class SimulatedCrash(BaseException):
    """The process died here."""


# --- P01 ---------------------------------------------------------------------------------------


class FakeTenancy:
    def get_tenant(self, conn: Conn) -> TenantRecord:
        row = conn.execute(
            "select id, slug, display_name, status, created_at from tenants"
        ).fetchone()
        assert row is not None
        return TenantRecord(row[0], row[1], row[2], TenantStatus(row[3]), row[4])

    def get_settings(self, conn: Conn) -> TenantSettings:
        row = conn.execute(
            "select tenant_id, time_zone, profile, policy, features, fee_rates, limits,"
            " giving_enabled, recurring_paused, updated_at from tenant_settings"
        ).fetchone()
        assert row is not None
        return TenantSettings(
            tenant_id=row[0],
            time_zone=row[1],
            profile=ChurchProfile.from_json(row[2]),
            policy=ChurchPolicy.from_json(row[3]),
            features=Features.from_json(row[4]),
            fee_rates=FeeRates.from_json(row[5]),
            limits=Limits.from_json(row[6]),
            giving_enabled=row[7],
            recurring_paused=row[8],
            updated_at=row[9],
        )

    def switches(self, conn: Conn) -> Switches:
        rows = dict(conn.execute("select name, is_off from service_switches").fetchall())
        return Switches(
            all_giving_off=rows["all_giving"], recurring_runs_off=rows["recurring_runs"]
        )

    def require_giving_enabled(self, conn: Conn, *, recurring: bool = False) -> TenantSettings:
        switches = self.switches(conn)
        settings = self.get_settings(conn)
        if (
            switches.all_giving_off
            or self.get_tenant(conn).status is not TenantStatus.ACTIVE
            or not settings.giving_enabled
            or (recurring and (switches.recurring_runs_off or settings.recurring_paused))
        ):
            raise SwitchedOff("giving is switched off")
        return settings


# --- P02 ---------------------------------------------------------------------------------------


class FakeGivers:
    def get_giver(self, conn: Conn, giver_id: GiverId) -> GiverRecord:
        row = conn.execute(
            "select id, status, processor_customer_ref, created_at from givers where id = %s",
            (giver_id,),
        ).fetchone()
        if row is None:
            raise NotFound("no such giver")
        return GiverRecord(row[0], GiverStatus(row[1]), row[2], row[3])

    def get_payment_method(self, conn: Conn, method_id: PaymentMethodId) -> PaymentMethodRecord:
        row = conn.execute(
            "select id, giver_id, kind, processor_ref, card_brand, last4, funding, mandate_ref,"
            " status from payment_methods where id = %s",
            (method_id,),
        ).fetchone()
        if row is None:
            raise NotFound("no such payment method")
        return PaymentMethodRecord(
            id=row[0],
            giver_id=row[1],
            kind=MethodKind(row[2]),
            processor_ref=row[3],
            card_brand=None if row[4] is None else CardBrand(row[4]),
            last4=row[5],
            funding=Funding(row[6]),
            mandate_ref=row[7],
            status=PaymentMethodStatus(row[8]),
        )

    def set_payment_method_status(
        self, conn: Conn, method_id: PaymentMethodId, status: PaymentMethodStatus, *, at: datetime
    ) -> PaymentMethodRecord:
        conn.execute(
            "update payment_methods set status = %s, updated_at = %s where id = %s",
            (status.value, at, method_id),
        )
        return self.get_payment_method(conn, method_id)


# --- P03 ---------------------------------------------------------------------------------------

_GIFT_COLUMNS = (
    "id, giver_id, fund_id, schedule_id, due_date, provider_account_id, amount_cents,"
    " fee_cover_cents, total_cents, method_kind, payment_method_id, status, checkout_ref,"
    " payment_ref, next_attempt_on, effective_date, created_at"
)
_ATTEMPT_COLUMNS = (
    "id, gift_id, attempt_no, kind, provider_account_id, amount_cents, idempotency_key, status,"
    " checkout_ref, payment_ref, failure_code, started_at, finished_at, next_check_at,"
    " check_count, needs_person"
)
_GIFT_BY_ID = "select " + _GIFT_COLUMNS + " from gifts where id = %s"  # noqa: S608
_ATTEMPT_BY_ID = "select " + _ATTEMPT_COLUMNS + " from gift_attempts where id = %s"  # noqa: S608
_UNKNOWN_DUE = (
    "select " + _ATTEMPT_COLUMNS + " from gift_attempts"  # noqa: S608
    " where status = 'unknown' and next_check_at <= %s order by next_check_at, id"
)
_OPEN = {AttemptStatus.STARTED, AttemptStatus.UNKNOWN, AttemptStatus.PROCESSING}


def _gift(row: tuple[Any, ...]) -> GiftRecord:
    values = list(row)
    values[9] = None if values[9] is None else MethodKind(values[9])
    values[11] = GiftStatus(values[11])
    return GiftRecord(*values)


def _attempt(row: tuple[Any, ...]) -> AttemptRecord:
    values = list(row)
    values[3] = AttemptKind(values[3])
    values[7] = AttemptStatus(values[7])
    values[10] = None if values[10] is None else FailureCode(values[10])
    return AttemptRecord(*values)


class FakeLedger:
    """The ledger functions the scheduler calls, written as P03's contract describes. A test
    can make any of them die with ``crash_on`` (once, at the n-th call)."""

    def __init__(self) -> None:
        self.crash_on: dict[str, int] = {}
        self.fail_on: dict[str, int] = {}

    def _maybe_crash(self, name: str) -> None:
        for table, error in ((self.crash_on, SimulatedCrash), (self.fail_on, Conflict)):
            if name in table:
                table[name] -= 1
                if table[name] <= 0:
                    del table[name]
                    raise error(f"simulated at {name}")

    def create_gift(self, conn: Conn, gift: NewGift, *, at: datetime) -> GiftRecord:
        self._maybe_crash("create_gift")
        rate = gift.fee_rate
        row = conn.execute(
            "insert into gifts (tenant_id, giver_id, fund_id, schedule_id, due_date,"
            " provider_account_id, amount_cents, fee_cover_cents, fee_rate_pct_bp,"
            " fee_rate_fixed_cents, fee_rate_cap_cents, payment_method_id, method_kind,"
            " created_at, updated_at)"
            " select tenant_id, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s"
            " from provider_accounts where id = %s returning id",
            (
                gift.giver_id, gift.fund_id, gift.schedule_id, gift.due_date,
                gift.provider_account_id, gift.amount_cents, gift.fee_cover_cents,
                None if rate is None else rate.pct, None if rate is None else rate.fixed,
                None if rate is None else rate.cap, gift.payment_method_id,
                None if gift.method_kind is None else gift.method_kind.value, at, at,
                gift.provider_account_id,
            ),
        ).fetchone()  # fmt: skip
        assert row is not None
        self._event(conn, row[0], None, GiftStatus.CREATED, GiftEventReason.GIFT_CREATED, at)
        return self.get_gift(conn, row[0])

    def _event(
        self,
        conn: Conn,
        gift_id: GiftId,
        from_status: GiftStatus | None,
        to: GiftStatus,
        reason: GiftEventReason,
        at: datetime,
        attempt_id: AttemptId | None = None,
    ) -> None:
        conn.execute(
            "insert into gift_events (tenant_id, gift_id, from_status, to_status, occurred_at,"
            " reason_code, attempt_id) select tenant_id, id, %s, %s, %s, %s, %s from gifts"
            " where id = %s",
            (
                None if from_status is None else from_status.value,
                to.value,
                at,
                reason.value,
                attempt_id,
                gift_id,
            ),
        )

    def get_gift(self, conn: Conn, gift_id: GiftId) -> GiftRecord:
        row = conn.execute(
            _GIFT_BY_ID,
            (gift_id,),
        ).fetchone()
        if row is None:
            raise NotFound("no such gift")
        return _gift(row)

    def move_gift(
        self,
        conn: Conn,
        gift_id: GiftId,
        to: GiftStatus,
        *,
        reason: GiftEventReason,
        at: datetime,
        zone: str,
        attempt_id: AttemptId | None = None,
        provider_event_id: str | None = None,
        payment: PaymentFacts | None = None,
    ) -> GiftRecord:
        self._maybe_crash("move_gift")
        conn.execute("select 1 from gifts where id = %s for update", (gift_id,))
        gift = self.get_gift(conn, gift_id)
        if gift.status is to:
            return gift
        if not gift_transition_allowed(gift.status, to):
            raise Conflict(f"gift cannot move from {gift.status} to {to}")
        self._event(conn, gift_id, gift.status, to, reason, at, attempt_id)
        if to is GiftStatus.SUCCEEDED:
            assert payment is not None
            conn.execute(
                "update gifts set status = 'succeeded', succeeded_at = %s, effective_date = %s,"
                " payment_ref = %s, method_kind = %s, payment_method_id = %s, funding = %s,"
                " card_brand = %s, updated_at = %s where id = %s",
                (
                    at,
                    effective_date_for(payment.method_kind, payment.payment_created_at, at, zone),
                    payment.payment_ref,
                    payment.method_kind.value,
                    payment.payment_method_id,
                    None if payment.funding is None else payment.funding.value,
                    None if payment.card_brand is None else payment.card_brand.value,
                    at,
                    gift_id,
                ),
            )
        else:
            conn.execute(
                "update gifts set status = %s, updated_at = %s where id = %s",
                (to.value, at, gift_id),
            )
        return self.get_gift(conn, gift_id)

    def set_next_attempt(
        self, conn: Conn, gift_id: GiftId, on: date | None, *, at: object = None
    ) -> None:
        conn.execute("update gifts set next_attempt_on = %s where id = %s", (on, gift_id))

    def start_attempt(
        self, conn: Conn, gift_id: GiftId, *, kind: AttemptKind, at: datetime
    ) -> AttemptRecord:
        self._maybe_crash("start_attempt")
        gift = self.get_gift(conn, gift_id)
        row = conn.execute(
            "select coalesce(max(attempt_no), 0) + 1 from gift_attempts where gift_id = %s",
            (gift_id,),
        ).fetchone()
        assert row is not None
        number = int(row[0])
        try:
            with conn.transaction():
                made = conn.execute(
                    "insert into gift_attempts (tenant_id, gift_id, attempt_no, kind,"
                    " provider_account_id, amount_cents, idempotency_key, started_at)"
                    " select tenant_id, id, %s, %s, provider_account_id, total_cents, %s, %s"
                    " from gifts where id = %s returning id",
                    (number, kind.value, idempotency_key_for(gift.id, number), at, gift_id),
                ).fetchone()
        except pg_errors.UniqueViolation as exc:
            raise Conflict("an attempt is already open") from exc
        assert made is not None
        self._maybe_crash("after_start_attempt")
        return self.get_attempt(conn, made[0])

    def get_attempt(self, conn: Conn, attempt_id: AttemptId) -> AttemptRecord:
        row = conn.execute(
            _ATTEMPT_BY_ID,
            (attempt_id,),
        ).fetchone()
        assert row is not None
        return _attempt(row)

    def finish_attempt(
        self, conn: Conn, attempt_id: AttemptId, outcome: AttemptOutcome, *, at: datetime
    ) -> AttemptRecord:
        self._maybe_crash("finish_attempt")
        open_ = outcome.status in _OPEN
        conn.execute(
            "update gift_attempts set status = %s, payment_ref = coalesce(%s, payment_ref),"
            " failure_code = %s, processor_code = %s, finished_at = %s,"
            " next_check_at = case when %s = 'unknown' then next_check_at end"
            " where id = %s",
            (
                outcome.status.value,
                outcome.payment_ref,
                None if outcome.failure_code is None else outcome.failure_code.value,
                outcome.processor_code,
                None if open_ else at,
                outcome.status.value,
                attempt_id,
            ),
        )
        return self.get_attempt(conn, attempt_id)

    def record_unknown_check(
        self,
        conn: Conn,
        attempt_id: AttemptId,
        *,
        next_check_at: datetime | None,
        needs_person: bool,
    ) -> AttemptRecord:
        conn.execute(
            "update gift_attempts set check_count = check_count + 1, next_check_at = %s,"
            " needs_person = %s where id = %s",
            (next_check_at, needs_person, attempt_id),
        )
        return self.get_attempt(conn, attempt_id)

    def unknown_attempts_due(self, conn: Conn, *, now: datetime) -> list[AttemptRecord]:
        rows = conn.execute(
            _UNKNOWN_DUE,
            (now,),
        ).fetchall()
        return [_attempt(r) for r in rows]

    def revoke_authorization(
        self,
        conn: Conn,
        authorization_id: AuthorizationId,
        *,
        reason: RevocationReason,
        at: datetime,
    ) -> None:
        conn.execute(
            "update authorizations set revoked_at = %s, revoked_reason_code = %s where id = %s",
            (at, reason.value, authorization_id),
        )


# --- P04 ---------------------------------------------------------------------------------------


class Step(StrEnum):
    """What the next new charge does."""

    SUCCEED = "succeed"
    PROCESSING = "processing"  # a bank debit accepted
    DECLINE = "decline"
    REQUIRES_ACTION = "requires_action"
    UNAVAILABLE = "unavailable"  # ProviderUnavailable: certainly not received
    REFUSED = "refused"  # ProviderError: answered "did nothing"
    TIMEOUT_AFTER_CHARGE = "timeout_after_charge"  # OutcomeUnknown; it DID happen
    TIMEOUT_NO_CHARGE = "timeout_no_charge"  # OutcomeUnknown; it did NOT happen
    SLOW = "slow"  # OutcomeUnknown; it happened, but the search shows it a day later
    CRASH_BEFORE_SEND = "crash_before_send"  # the program dies before the request leaves
    CRASH_DURING_CALL = "crash_during_call"  # dies while waiting; the charge DID happen


@dataclass(frozen=True)
class Scripted:
    step: Step = Step.SUCCEED
    code: FailureCode | None = None


@dataclass
class Payment:
    ref: str
    request: SavedChargeRequest
    status: PaymentStatus
    created_at: datetime
    visible_from: datetime
    failure_code: FailureCode | None = None


@dataclass
class ScriptedProvider:
    """A minimal processor for the scheduler's two calls."""

    clock: FakeClock
    script: deque[Scripted] = field(default_factory=deque)
    lookups: deque[LookupResult | type[ProviderError]] = field(default_factory=deque)
    payments: list[Payment] = field(default_factory=list)
    calls: list[str] = field(default_factory=list)
    before_call: Callable[[], None] | None = None
    _answers: dict[str, tuple[SavedChargeRequest, ChargeResult]] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _numbers: Iterator[int] = field(default_factory=lambda: itertools.count(1))

    def queue(self, *steps: Scripted | Step) -> None:
        for step in steps:
            self.script.append(step if isinstance(step, Scripted) else Scripted(step))

    def _pay(self, req: SavedChargeRequest, status: PaymentStatus, *, visible: datetime,
             code: FailureCode | None = None) -> Payment:  # fmt: skip
        now = self.clock.now()
        payment = Payment(f"pi_FAKE{next(self._numbers):06d}", req, status, now, visible, code)
        self.payments.append(payment)
        return payment

    def charge_saved(self, req: SavedChargeRequest, *, idempotency_key: str) -> ChargeResult:
        if self.before_call is not None:
            self.before_call()
        with self._lock:
            self.calls.append(f"charge_saved:{idempotency_key}")
            if idempotency_key in self._answers:
                first, answer = self._answers[idempotency_key]
                if first != req:
                    raise ProviderError("the request differs from the first with this key")
                return answer
            scripted = self.script.popleft() if self.script else Scripted()
            now = self.clock.now()
            step = scripted.step
            if step is Step.UNAVAILABLE:
                raise ProviderUnavailable("not reached")
            if step is Step.REFUSED:
                raise ProviderError("refused")
            if step is Step.TIMEOUT_NO_CHARGE:
                raise OutcomeUnknown(idempotency_key, "timed out before it arrived")
            if step is Step.CRASH_BEFORE_SEND:
                raise SimulatedCrash("before the request left")
            if step is Step.DECLINE:
                code = scripted.code or FailureCode.GENERIC_DECLINE
                p = self._pay(req, PaymentStatus.FAILED, visible=now, code=code)
                result = ChargeResult(ChargeStatus.FAILED, p.ref, code, "card_declined")
            elif step is Step.REQUIRES_ACTION:
                p = self._pay(req, PaymentStatus.REQUIRES_ACTION, visible=now)
                result = ChargeResult(
                    ChargeStatus.REQUIRES_ACTION, p.ref, FailureCode.AUTHENTICATION_REQUIRED
                )
            elif step is Step.PROCESSING:
                p = self._pay(req, PaymentStatus.PROCESSING, visible=now)
                result = ChargeResult(ChargeStatus.PROCESSING, p.ref)
            else:
                visible = now + timedelta(days=1) if step is Step.SLOW else now
                p = self._pay(req, PaymentStatus.SUCCEEDED, visible=visible)
                result = ChargeResult(ChargeStatus.SUCCEEDED, p.ref)
            self._answers[idempotency_key] = (req, result)
            if step in {Step.TIMEOUT_AFTER_CHARGE, Step.SLOW}:
                raise OutcomeUnknown(idempotency_key, "no answer came back")
            if step is Step.CRASH_DURING_CALL:
                raise SimulatedCrash("while waiting for the answer")
            return result

    def find_payment_for_attempt(
        self, attempt_reference: str, *, customer_ref: str | None, created_after: datetime
    ) -> PaymentLookup:
        if self.before_call is not None:
            self.before_call()
        self.calls.append(f"find_payment_for_attempt:{attempt_reference}")
        if self.lookups:
            scripted = self.lookups.popleft()
            if isinstance(scripted, LookupResult):
                return PaymentLookup(scripted)
            raise scripted("lookup failed")
        now = self.clock.now()
        for p in self.payments:
            if p.request.attempt_reference == attempt_reference and p.visible_from <= now:
                state = PaymentState(
                    payment_ref=p.ref,
                    status=p.status,
                    amount_cents=p.request.amount_cents,
                    reference=p.request.reference,
                    attempt_reference=p.request.attempt_reference,
                    customer_ref=p.request.customer_ref,
                    payment_method_ref=p.request.payment_method_ref,
                    method_kind=p.request.method_kind,
                    created_at=p.created_at,
                    failure_code=p.failure_code,
                    card_brand=CardBrand.VISA if p.request.method_kind is MethodKind.CARD else None,
                    funding=Funding.CREDIT if p.request.method_kind is MethodKind.CARD else None,
                )
                return PaymentLookup(LookupResult.FOUND, state)
        return PaymentLookup(LookupResult.NOT_FOUND)

    def money_taken(self, gift_id: object) -> list[Payment]:
        """Payments for this gift that take (or will take) money."""
        return [
            p
            for p in self.payments
            if p.request.reference == str(gift_id)
            and p.status in {PaymentStatus.SUCCEEDED, PaymentStatus.PROCESSING}
        ]


@dataclass
class FakeFactory:
    account_id: ProviderAccountId
    provider: ScriptedProvider
    opened: list[str] = field(default_factory=list)

    def _bound(self) -> BoundProvider:
        return BoundProvider(
            self.account_id,
            ProcessorName.FAKE,
            ProviderMode.TEST,
            self.provider,  # type: ignore[arg-type]
        )

    def provider_for(self, tenant_id: TenantId, conn: Conn) -> BoundProvider:
        self.opened.append("active")
        row = conn.execute("select 1 from provider_accounts where status = 'active'").fetchone()
        if row is None:
            raise SwitchedOff("no active processor account")
        return self._bound()

    def provider_for_account(
        self, tenant_id: TenantId, conn: Conn, account_id: ProviderAccountId
    ) -> BoundProvider:
        self.opened.append("named")
        if account_id != self.account_id:
            raise NotFound("no such account")
        return self._bound()


# --- P11 ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Queued:
    kind: TemplateKind
    recipient: Recipient
    params: Mapping[str, object]


@dataclass
class FakeOutbox:
    """``enqueue_email``: checks the parameters and de-duplicates by key, as P11 will."""

    sent: list[Queued] = field(default_factory=list)
    keys: set[str] = field(default_factory=set)

    def __call__(
        self,
        conn: Conn,
        *,
        kind: TemplateKind,
        recipient: Recipient,
        params: Mapping[str, Any],
        vault: object,
        at: datetime,
        send_after: datetime | None = None,
    ) -> object:
        check_params(kind, params)
        key = dedupe_key_for(kind, params)
        if key in self.keys:
            return None
        self.keys.add(key)
        self.sent.append(Queued(kind, recipient, dict(params)))
        return key

    def of(self, kind: TemplateKind) -> list[Queued]:
        return [q for q in self.sent if q.kind is kind]


# --- The world ---------------------------------------------------------------------------------


@dataclass
class World:
    pool: Pool
    clock: FakeClock
    tenant_id: TenantId
    account_id: ProviderAccountId
    fund_id: FundId
    provider: ScriptedProvider
    factory: FakeFactory
    ledger: FakeLedger
    givers: FakeGivers
    tenancy: FakeTenancy
    outbox: FakeOutbox
    scheduler: Scheduler

    # Time and days.
    def today(self) -> date:
        return local_date(self.clock.now(), ZONE)

    def at_local(self, day: date, hour: int = 9) -> datetime:
        """``hour`` o'clock on ``day`` in the church's zone, as UTC."""
        from zoneinfo import ZoneInfo

        return datetime(day.year, day.month, day.day, hour, tzinfo=ZoneInfo(ZONE)).astimezone(UTC)

    def go_to(self, day: date, hour: int = 9) -> None:
        self.clock.set(self.at_local(day, hour))

    def run(self, day: date | None = None) -> Any:
        return self.scheduler.run(self.tenant_id, run_date=day or self.today())

    def resolve(self) -> Any:
        return self.scheduler.resolve(self.tenant_id)

    # Database access.
    def tx(self) -> Any:
        return tenant_tx(self.pool, self.tenant_id)

    def rows(self, sql: str, *args: object) -> list[tuple[Any, ...]]:
        with self.tx() as conn:
            return conn.execute(sql, args).fetchall()

    def one(self, sql: str, *args: object) -> Any:
        rows = self.rows(sql, *args)
        assert len(rows) == 1, rows
        return rows[0][0] if len(rows[0]) == 1 else rows[0]

    # Set-up.
    def new_giver(self, *, kind: str = "card") -> tuple[GiverId, PaymentMethodId]:
        with self.tx() as conn:
            giver_id = insert_giver(conn, self.tenant_id, self.clock)
            pm = insert_payment_method(conn, self.tenant_id, giver_id, self.clock, kind=kind)
        return giver_id, pm

    def new_method(self, giver_id: GiverId, *, kind: str = "card") -> PaymentMethodId:
        with self.tx() as conn:
            return insert_payment_method(conn, self.tenant_id, giver_id, self.clock, kind=kind)

    def authorize(
        self, giver_id: GiverId, pm: PaymentMethodId, schedule_id: ScheduleId, kind: str = "card"
    ) -> AuthorizationId:
        with self.tx() as conn:
            return insert_authorization(
                conn, self.tenant_id, giver_id, pm, self.clock, schedule_id=schedule_id,
                kind=f"recurring_{kind}",
            )  # fmt: skip

    def schedule(
        self,
        *,
        cadence: Cadence = Cadence.MONTHLY,
        start: date | None = None,
        amount: int = 5000,
        day_1: int | None = None,
        day_2: int | None = None,
        kind: str = "card",
        giver: tuple[GiverId, PaymentMethodId] | None = None,
        first_gift_taken: bool = False,
        fee_cover: int = 0,
    ) -> ScheduleId:
        """A schedule set up as checkout does it: pending, method, authorization, active."""
        start = start or self.today()
        giver_id, pm = giver or self.new_giver(kind=kind)
        weekly = cadence in {Cadence.WEEKLY, Cadence.BIWEEKLY}
        if not weekly and day_1 is None:
            day_1 = start.day
        new = NewSchedule(
            giver_id=giver_id,
            fund_id=self.fund_id,
            amount_cents=Cents(amount),
            cadence=cadence,
            start_date=start,
            anchor_weekday=start.isoweekday() if weekly else None,
            anchor_day_1=None if weekly else day_1,
            anchor_day_2=day_2,
            fee_cover_cents=Cents(fee_cover),
            fee_rate=STANDARD_CARD_RATE if fee_cover else None,
            method_kind=MethodKind(kind) if fee_cover else None,
        )
        at = self.clock.now()
        with self.tx() as conn:
            sid = self.scheduler.create_pending_schedule(conn, new, at=at)
        auth = self.authorize(giver_id, pm, sid, kind)
        with self.tx() as conn:
            self.scheduler.activate_schedule(
                conn, sid, payment_method_id=pm, authorization_id=auth,
                first_gift_taken=first_gift_taken, at=at,
            )  # fmt: skip
        return sid

    # What happened.
    def gifts(self, schedule_id: ScheduleId) -> list[tuple[date, str]]:
        return [
            (r[0], r[1])
            for r in self.rows(
                "select due_date, status from gifts where schedule_id = %s order by due_date",
                schedule_id,
            )
        ]

    def gift_ids(self, schedule_id: ScheduleId) -> list[GiftId]:
        return [
            r[0]
            for r in self.rows(
                "select id from gifts where schedule_id = %s order by due_date", schedule_id
            )
        ]

    def assert_never_charged_twice(self) -> None:
        """No gift has more than one payment that takes money, and every schedule has at
        most one gift per date (the database also refuses a second)."""
        for (gift_id,) in self.rows("select id from gifts"):
            assert len(self.provider.money_taken(gift_id)) <= 1, f"gift {gift_id} charged twice"
        taking = {PaymentStatus.SUCCEEDED, PaymentStatus.PROCESSING}
        references = [p.request.reference for p in self.provider.payments if p.status in taking]
        assert len(references) == len(set(references))

    def set_switch(self, *, all_giving: bool | None = None, recurring: bool | None = None) -> None:
        with service_tx(self.pool) as conn:
            for name, off in (("all_giving", all_giving), ("recurring_runs", recurring)):
                if off is not None:
                    conn.execute(
                        "update service_switches set is_off = %s, changed_at = %s,"
                        " changed_by = 'tests', reason_code = 'test' where name = %s",
                        (off, self.clock.now(), name),
                    )

    def set_church(self, **values: object) -> None:
        with self.tx() as conn:
            for name, value in values.items():
                conn.execute(
                    f"update tenant_settings set {name} = %s, updated_at = %s",  # noqa: S608
                    (value, self.clock.now()),
                )


def make_world(pool: Pool, clock: FakeClock, *, ceiling_cents: int | None = None) -> World:
    church = make_church(pool, clock, time_zone=ZONE)
    tid = church.tenant_id
    with tenant_tx(pool, tid) as conn:
        account = account_for(conn, tid, clock)
        fund = insert_fund(conn, tid, clock)
        prepare_for_activation(conn, tid, clock)
        conn.execute("select set_tenant_status(%s, 'active', %s)", (tid, clock.now()))
        limits = Limits() if ceiling_cents is None else Limits(
            daily_run_ceiling_cents=Cents(ceiling_cents)
        )  # fmt: skip
        import json

        conn.execute(
            "update tenant_settings set giving_enabled = true, limits = %s, updated_at = %s",
            (json.dumps(limits.to_json()), clock.now()),
        )
    provider = ScriptedProvider(clock)
    factory = FakeFactory(account, provider)
    ledger, givers, tenancy, outbox = FakeLedger(), FakeGivers(), FakeTenancy(), FakeOutbox()
    deps = SchedulerDeps(
        pool=pool,
        clock=clock,
        vault=object(),  # type: ignore[arg-type] - only handed on to enqueue_email
        tenancy=tenancy,  # type: ignore[arg-type]
        ledger=ledger,  # type: ignore[arg-type]
        givers=givers,  # type: ignore[arg-type]
        providers=factory,  # type: ignore[arg-type]
        enqueue_email=outbox,  # type: ignore[arg-type]
    )
    return World(
        pool, clock, tid, account, fund, provider, factory, ledger, givers, tenancy, outbox,
        Scheduler(deps),
    )  # fmt: skip


@pytest.fixture
def world(app_pool: Pool, clock: FakeClock) -> World:
    with service_tx(app_pool) as conn:  # every test starts with both switches on
        conn.execute(
            "update service_switches set is_off = false, changed_at = %s,"
            " changed_by = 'tests', reason_code = 'resolved'",
            (clock.now(),),
        )
    return make_world(app_pool, clock)
