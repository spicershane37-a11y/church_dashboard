# SPDX-License-Identifier: AGPL-3.0-or-later
"""A world to run the scheduler in, built from the **real** neighbouring packages
(DECISIONS-AFTER-REVIEW R6): P01 ``Tenancy``, P02 ``Givers``, P03 ``Ledger`` and P11
``Outbox``, wired by ``tests.fixtures.real_stack`` on a church made by ``ready_church``.

Only the processor is a stand-in. ``ScriptedProvider`` stands in for Stripe for the calls the
scheduler makes, so a test can script what Stripe does at each step (time out after taking
the money, answer a day late, die mid-call):

* ``charge_saved`` keeps each idempotency key's first result and returns it again for an
  identical request, as Stripe documents (decision D32), and refuses a different request with
  the same key;
* ``fetch_payment`` returns the payment as the processor sees it, with the processor's own
  times;
* ``find_payment_for_attempt`` honours ``created_after`` against **the processor's clock**
  (``StripeProvider`` filters on Stripe's ``created``), and the processor's clock can be set
  apart from ours (``processor_skew``), so a lookup window too narrow for clock skew is
  caught (review scheduler B1).

``FakeFactory`` hands it out for the church's one account and refuses any other. The real
P04 ``FakeProvider`` through the real factory is exercised in ``test_scheduler_real_stack``.

``SimulatedCrash`` is a ``BaseException``: like a killed process, nothing in the program
catches it, every open transaction rolls back, and the pool takes the connection back.
"""

from __future__ import annotations

import itertools
import json
import threading
from collections import deque
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from typing import Any, Final
from zoneinfo import ZoneInfo

import pytest

from giving.contracts.email import Recipient, RecipientKind, TemplateKind, dedupe_key_for
from giving.contracts.ledger import (
    AttemptKind,
    AttemptOutcome,
    AttemptRecord,
    AuthorizationKind,
    Cadence,
    GiftRecord,
    GiftStatus,
    NewGift,
    PaymentFacts,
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
    PaymentMethodState,
    PaymentState,
    PaymentStatus,
    ProviderError,
    ProviderUnavailable,
    SavedChargeRequest,
)
from giving.contracts.scheduler import NewSchedule
from giving.contracts.settings import STANDARD_CARD_RATE, Limits
from giving.contracts.states import ProcessorName, ProviderMode
from giving.contracts.vault import SealPurpose
from giving.core.clock import FakeClock, local_date
from giving.core.errors import Conflict, InvalidInput, NotFound, PermissionDenied, SwitchedOff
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
from giving.givers import Givers
from giving.ledger import Ledger
from giving.notify import Outbox
from giving.notify.outbox import validate_params
from giving.scheduler import Scheduler, SchedulerDeps
from giving.tenancy import Tenancy
from giving.vault import seal
from tests.fixtures.factories import fake_ref, giver_email, giver_name
from tests.fixtures.real_stack import RealStack, build_real_stack, ready_church

ZONE = "America/New_York"


class SimulatedCrash(BaseException):
    """The process died here."""


# --- P03 and P11: the real packages, with kill points and a record ---------------------------


class CrashingLedger:
    """The real P03 ``Ledger`` with kill points. A test can make one of the scheduler's
    ledger calls die (``crash_on``, a ``SimulatedCrash``) or refuse (``fail_on``, a
    ``Conflict``) at its n-th call; everything else goes to the real ledger, so its rules
    (status machines, reasons, one open attempt) are the real ones.

    ``create_gift`` dies **after** the gift is written, inside its transaction (review L7);
    ``start_attempt`` before the attempt (``start_attempt``) or just after it
    (``after_start_attempt``); ``finish_attempt``, ``move_gift`` and ``set_next_attempt``
    before they write."""

    def __init__(self, real: Ledger) -> None:
        self.real = real
        self.crash_on: dict[str, int] = {}
        self.fail_on: dict[str, int] = {}
        self.facts: list[PaymentFacts] = []  # every PaymentFacts the scheduler passed

    def __getattr__(self, name: str) -> Any:
        return getattr(self.real, name)

    def _maybe_crash(self, name: str) -> None:
        for table, error in ((self.crash_on, SimulatedCrash), (self.fail_on, Conflict)):
            if name in table:
                table[name] -= 1
                if table[name] <= 0:
                    del table[name]
                    raise error(f"simulated at {name}")

    def create_gift(self, conn: Conn, gift: NewGift, *, at: datetime) -> GiftRecord:
        made = self.real.create_gift(conn, gift, at=at)
        self._maybe_crash("create_gift")
        return made

    def get_gift(self, conn: Conn, gift_id: GiftId) -> GiftRecord:
        self._maybe_crash("get_gift")
        return self.real.get_gift(conn, gift_id)

    def move_gift(self, conn: Conn, gift_id: GiftId, to: GiftStatus, **kwargs: Any) -> GiftRecord:
        self._maybe_crash("move_gift")
        if kwargs.get("payment") is not None:
            self.facts.append(kwargs["payment"])
        return self.real.move_gift(conn, gift_id, to, **kwargs)

    def start_attempt(
        self, conn: Conn, gift_id: GiftId, *, kind: AttemptKind, at: datetime
    ) -> AttemptRecord:
        self._maybe_crash("start_attempt")
        made = self.real.start_attempt(conn, gift_id, kind=kind, at=at)
        self._maybe_crash("after_start_attempt")
        return made

    def finish_attempt(
        self, conn: Conn, attempt_id: AttemptId, outcome: AttemptOutcome, *, at: datetime
    ) -> AttemptRecord:
        self._maybe_crash("finish_attempt")
        return self.real.finish_attempt(conn, attempt_id, outcome, at=at)

    def set_next_attempt(
        self, conn: Conn, gift_id: GiftId, on: date | None, *, at: datetime
    ) -> None:
        self._maybe_crash("set_next_attempt")
        self.real.set_next_attempt(conn, gift_id, on, at=at)


NOTIFY_NOT_YET: Final = frozenset({TemplateKind.GIFT_SKIPPED, TemplateKind.GIFT_NOT_CONFIRMED})
"""Kinds the real ``Outbox`` cannot queue yet (``notify/outbox.py``: FIX-PHASE(notify))."""


@dataclass(frozen=True)
class Queued:
    kind: TemplateKind
    recipient: Recipient
    params: Mapping[str, object]


@dataclass
class RecordingOutbox:
    """The real P11 ``Outbox`` (it checks the parameters, the recipient kind, that a giver is
    sent only their own records, and de-duplicates by key in the database), remembering the
    parameters of each email it queued so a test can read what was asked for. ``of`` lists
    only emails whose outbox row exists (committed), once each."""

    real: Outbox
    pool: Pool
    tenant_id: TenantId | None = None
    sent: list[Queued] = field(default_factory=list)
    stand_in_keys: set[str] = field(default_factory=set)

    def __call__(
        self,
        conn: Conn,
        *,
        kind: TemplateKind,
        recipient: Recipient,
        params: Mapping[str, Any],
        vault: Any,
        at: datetime,
        send_after: datetime | None = None,
    ) -> object:
        if kind in NOTIFY_NOT_YET:
            made: object = self._stand_in(conn, kind, recipient, params)
        else:
            made = self.real(
                conn, kind=kind, recipient=recipient, params=params, vault=vault, at=at,
                send_after=send_after,
            )  # fmt: skip
        if made is not None:
            self.sent.append(Queued(kind, recipient, dict(params)))
        return made

    def _stand_in(
        self, conn: Conn, kind: TemplateKind, recipient: Recipient, params: Mapping[str, Any]
    ) -> str | None:
        """``EnqueueEmail``'s rules for the two kinds P11 has not built yet (fix-phase rule
        5): exactly the kind's ids, a giver recipient, the giver's own record, once per key.
        The real-stack tests for them are marked ``xfail(strict=True)`` until P11's fix."""
        validate_params(kind, params)
        if recipient.kind is not RecipientKind.GIVER:
            raise InvalidInput(f"{kind.value} goes to a giver")
        if kind is TemplateKind.GIFT_SKIPPED:
            owner = conn.execute(
                "select giver_id from schedules where id = %s", (params["schedule_id"],)
            ).fetchone()
        else:
            owner = conn.execute(
                "select giver_id from gifts where id = %s", (params["gift_id"],)
            ).fetchone()
        if owner is None or owner[0] != recipient.giver_id:
            raise PermissionDenied("a giver is only ever sent their own records")
        key = dedupe_key_for(kind, params)
        if key in self.stand_in_keys:
            return None
        self.stand_in_keys.add(key)
        return key

    def _keys(self) -> set[str]:
        assert self.tenant_id is not None
        with tenant_tx(self.pool, self.tenant_id) as conn:
            rows = conn.execute("select dedupe_key from outbox_emails").fetchall()
        keys = {str(r[0]) for r in rows} | self.stand_in_keys
        # An officers' alert is one row per officer, its key ending ":<user id>".
        return keys | {k.rsplit(":", 1)[0] for k in keys if k.startswith("officer_alert:")}

    def of(self, kind: TemplateKind) -> list[Queued]:
        keys, seen, out = self._keys(), set[str](), []
        for q in self.sent:
            key = dedupe_key_for(q.kind, q.params)
            if q.kind is kind and key in keys and key not in seen:
                seen.add(key)
                out.append(q)
        return out

    def alerts(self) -> list[str]:
        return [str(q.params["alert"]) for q in self.of(TemplateKind.OFFICER_ALERT)]


# --- P04: the processor stand-in ---------------------------------------------------------------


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
    created_at: datetime  # by the processor's clock
    visible_from: datetime  # by our clock: when its search shows it
    failure_code: FailureCode | None = None
    amount_cents: int | None = None  # what it took, if not what was asked

    @property
    def taken(self) -> int:
        return self.request.amount_cents if self.amount_cents is None else self.amount_cents

    def state(self) -> PaymentState:
        card = self.request.method_kind is MethodKind.CARD
        succeeded = self.status is PaymentStatus.SUCCEEDED
        return PaymentState(
            payment_ref=self.ref,
            status=self.status,
            amount_cents=Cents(self.taken),
            reference=self.request.reference,
            attempt_reference=self.request.attempt_reference,
            customer_ref=self.request.customer_ref,
            payment_method_ref=self.request.payment_method_ref,
            method_kind=self.request.method_kind,
            created_at=self.created_at,
            failure_code=self.failure_code,
            succeeded_at=self.created_at + timedelta(seconds=2) if succeeded else None,
            card_brand=CardBrand.VISA if card else None,
            funding=Funding.CREDIT if card else None,
        )


@dataclass
class ScriptedProvider:
    """A minimal processor for the scheduler's calls (module docstring)."""

    clock: FakeClock
    script: deque[Scripted] = field(default_factory=deque)
    script_for: dict[str, deque[Scripted]] = field(default_factory=dict)  # by customer
    lookups: deque[LookupResult | type[ProviderError]] = field(default_factory=deque)
    fetches: deque[type[ProviderError] | Callable[[PaymentState], PaymentState]] = field(
        default_factory=deque
    )
    payments: list[Payment] = field(default_factory=list)
    calls: list[str] = field(default_factory=list)
    lookups_asked: list[datetime] = field(default_factory=list)
    before_call: Callable[[], None] | None = None
    processor_skew: timedelta = timedelta(0)  # the processor's clock minus ours
    _answers: dict[str, tuple[SavedChargeRequest, ChargeResult]] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _numbers: Iterator[int] = field(default_factory=lambda: itertools.count(1))

    def queue(self, *steps: Scripted | Step) -> None:
        for step in steps:
            self.script.append(step if isinstance(step, Scripted) else Scripted(step))

    def processor_now(self) -> datetime:
        return self.clock.now() + self.processor_skew

    def _pay(self, req: SavedChargeRequest, status: PaymentStatus, *, visible: datetime,
             code: FailureCode | None = None) -> Payment:  # fmt: skip
        payment = Payment(
            f"pi_FAKE{next(self._numbers):06d}", req, status, self.processor_now(), visible, code
        )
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
            own = self.script_for.get(req.customer_ref)
            if own:
                scripted = own.popleft()
            else:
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

    def fetch_payment(self, ref: str) -> PaymentState:
        if self.before_call is not None:
            self.before_call()
        self.calls.append(f"fetch_payment:{ref}")
        (payment,) = [p for p in self.payments if p.ref == ref]
        state = payment.state()
        if self.fetches:
            scripted = self.fetches.popleft()
            if isinstance(scripted, type):
                raise scripted("fetch failed")
            return scripted(state)
        return state

    def find_payment_for_attempt(
        self, attempt_reference: str, *, customer_ref: str | None, created_after: datetime
    ) -> PaymentLookup:
        """As ``StripeProvider`` does: the customer's payments created at or after
        ``created_after`` **by the processor's clock**, carrying this attempt reference."""
        if self.before_call is not None:
            self.before_call()
        self.calls.append(f"find_payment_for_attempt:{attempt_reference}")
        self.lookups_asked.append(created_after)
        if self.lookups:
            scripted = self.lookups.popleft()
            if isinstance(scripted, LookupResult):
                return PaymentLookup(scripted)
            raise scripted("lookup failed")
        now = self.clock.now()
        for p in self.payments:
            if (
                p.request.attempt_reference == attempt_reference
                and p.visible_from <= now
                and p.created_at >= created_after
                and (customer_ref is None or p.request.customer_ref == customer_ref)
            ):
                return PaymentLookup(LookupResult.FOUND, p.state())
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


# --- The world ---------------------------------------------------------------------------------

_people = itertools.count(1)


@dataclass
class World:
    pool: Pool
    clock: FakeClock
    stack: RealStack
    tenant_id: TenantId
    account_id: ProviderAccountId
    fund_id: FundId
    provider: ScriptedProvider
    factory: FakeFactory
    ledger: CrashingLedger
    givers: Givers
    tenancy: Tenancy
    outbox: RecordingOutbox
    scheduler: Scheduler

    # Time and days.
    def today(self) -> date:
        return local_date(self.clock.now(), ZONE)

    def at_local(self, day: date, hour: int = 9) -> datetime:
        """``hour`` o'clock on ``day`` in the church's zone, as UTC."""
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

    # Set-up, through the real packages.
    def new_giver(self, *, kind: str = "card") -> tuple[GiverId, PaymentMethodId]:
        n = next(_people)
        with self.tx() as conn:
            giver = self.givers.find_or_create_by_email(
                conn, email=giver_email(10_000 + n), name=giver_name(n),
                vault=self.stack.vault, at=self.clock.now(),
            )  # fmt: skip
            self.givers.set_customer_ref(conn, giver.id, fake_ref("cus"))
        return giver.id, self.new_method(giver.id, kind=kind)

    def new_method(self, giver_id: GiverId, *, kind: str = "card") -> PaymentMethodId:
        card = kind == "card"
        with self.tx() as conn:
            customer = self.givers.get_giver(conn, giver_id).processor_customer_ref
            method = self.givers.save_payment_method(
                conn,
                giver_id,
                PaymentMethodState(
                    payment_method_ref=fake_ref("pm"),
                    customer_ref=customer,
                    kind=MethodKind(kind),
                    card_brand=CardBrand.VISA if card else None,
                    bank_name=None,
                    last4="4242" if card else "6789",
                    funding=Funding.CREDIT if card else Funding.UNKNOWN,
                    mandate_ref=None if card else fake_ref("mandate"),
                    usable=True,
                ),
                vault=self.stack.vault,
                at=self.clock.now(),
            )
        return method.id

    def authorize(
        self, giver_id: GiverId, pm: PaymentMethodId, schedule_id: ScheduleId, kind: str = "card"
    ) -> AuthorizationId:
        with self.tx() as conn:
            return self.ledger.record_authorization(  # type: ignore[no-any-return]
                conn, giver_id, kind=AuthorizationKind(f"recurring_{kind}"),
                wording_version="draft-1", text="I agree to give every period (test wording).",
                schedule_id=schedule_id, payment_method_id=pm, accepted_at=self.clock.now(),
                vault=self.stack.vault,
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

    def script(self, schedule_id: ScheduleId, *steps: Scripted | Step) -> None:
        """What this schedule's giver's next charges do, whatever order the run takes."""
        customer = self.one(
            "select v.processor_customer_ref from schedules s join givers v"
            " on v.id = s.giver_id where s.id = %s",
            schedule_id,
        )
        queue = self.provider.script_for.setdefault(str(customer), deque())
        queue.extend(s if isinstance(s, Scripted) else Scripted(s) for s in steps)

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

    def last_reason(self, gift_id: GiftId) -> str:
        return str(
            self.one(
                "select reason_code from gift_events where gift_id = %s order by seq desc limit 1",
                gift_id,
            )
        )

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
    stack = build_real_stack(pool, clock)
    church = ready_church(stack, time_zone=ZONE)
    tid = church.tenant_id
    with tenant_tx(pool, tid) as conn:
        # ready_church's officer has a placeholder identity the real outbox cannot open
        # (fix-scheduler.md, shared problems): give it a real one, sealed as P09 would.
        identity = json.dumps({"name": "Test Officer", "email": "officer@example.test"})
        sealed = seal(
            identity.encode(), tenant_id=tid, purpose=SealPurpose.USER_IDENTITY,
            vault=stack.vault, conn=conn,
        )  # fmt: skip
        conn.execute(
            "update users set identity_sealed = %s where id = %s", (sealed.encode(), church.officer)
        )
        fund = stack.ledger.create_fund(conn, name="General", description=None, at=clock.now())
        if ceiling_cents is not None:
            limits = Limits(daily_run_ceiling_cents=Cents(ceiling_cents))
            conn.execute(
                "update tenant_settings set limits = %s, updated_at = %s",
                (json.dumps(limits.to_json()), clock.now()),
            )
    provider = ScriptedProvider(clock)
    factory = FakeFactory(church.account_id, provider)
    ledger = CrashingLedger(stack.ledger)
    outbox = RecordingOutbox(stack.outbox, pool, tid)
    deps = SchedulerDeps(
        pool=pool,
        clock=clock,
        vault=stack.vault,
        tenancy=stack.tenancy,
        ledger=ledger,  # type: ignore[arg-type]
        givers=stack.givers,
        providers=factory,  # type: ignore[arg-type]
        enqueue_email=outbox,  # type: ignore[arg-type]
    )
    return World(
        pool, clock, stack, tid, church.account_id, fund, provider, factory, ledger,
        stack.givers, stack.tenancy, outbox, Scheduler(deps),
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
