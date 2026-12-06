# SPDX-License-Identifier: AGPL-3.0-or-later
"""Small in-memory stand-ins for the packages checkout calls (P01, P02, P03, P04, P06, P08,
P11, the shared stuck-items writer), written from their contracts. They keep the rules the
real packages enforce and checkout's outcomes depend on (review checkout, "the fakes leave
out"): P02 refuses a method of another processor customer and a giver who is not active; P03
freezes the method kind and the payment, checks the amount, the reason of each move (with the
real ``check_reason``) and the attempt a success names; P06 cancels idempotently and queues
the schedule confirmation itself; the outbox de-duplicates by the real key; the processor
replays a key only for the identical request. The behaviour that crosses packages is tested on
the real packages too (``tests/integration/checkout``).

**Transactions.** ``World.transactions`` and ``FakeConn.transaction`` keep a copy of every
fake's rows and put it back when the block raises, as a rollback would: what a test sees after
a refusal is what a database would hold. The processor is outside: it never rolls back.
"""

from __future__ import annotations

import copy
import hashlib
import itertools
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from typing import Any

from giving.checkout.repository import AuthorizationRow, ReadySchedule, ScheduleRow
from giving.checkout.service import CheckoutService, HttpsReturnUrls
from giving.contracts.authz import ChurchPolicy
from giving.contracts.email import (
    Recipient,
    RecipientKind,
    TemplateKind,
    check_params,
    dedupe_key_for,
)
from giving.contracts.givers import GiverRecord, PaymentMethodRecord
from giving.contracts.ledger import (
    ATTEMPT_TRANSITIONS,
    OPEN_ATTEMPT_STATUSES,
    AttemptKind,
    AttemptOutcome,
    AttemptRecord,
    AttemptStatus,
    AuthorizationKind,
    FundRecord,
    FundStatus,
    GiftRecord,
    GiftStatus,
    GiverStatus,
    NewGift,
    PaymentFacts,
    PaymentMethodStatus,
    ScheduleStatus,
    gift_transition_allowed,
    idempotency_key_for,
)
from giving.contracts.provider import (
    BoundProvider,
    CardBrand,
    CheckoutMode,
    CheckoutRedirect,
    CheckoutRequest,
    CheckoutResult,
    CheckoutStatus,
    FailureCode,
    Funding,
    MethodKind,
    PaymentMethodState,
    PaymentState,
    PaymentStatus,
    ProviderError,
)
from giving.contracts.reasons import (
    GiftEventReason,
    RevocationReason,
    UnmatchedReason,
)
from giving.contracts.scheduler import NewSchedule
from giving.contracts.settings import (
    ChurchProfile,
    Features,
    FeeRate,
    FeeRates,
    Limits,
    RateCheck,
)
from giving.contracts.states import ProcessorName, ProviderMode, RateState, TenantStatus
from giving.contracts.stuck import SET_ASIDE_AFTER_TRIES, StuckKind, StuckState
from giving.contracts.tenancy import TenantRecord, TenantSettings
from giving.core.errors import Conflict, GivingError, InvalidInput, NotFound, SwitchedOff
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
    UnmatchedPaymentId,
    new_uuid,
)
from giving.core.money import Cents
from giving.ledger.machine import check_reason, check_reason_target
from tests.fixtures.factories import church_profile, giver_email, giver_name

_refs = itertools.count(1)


_TAKING = frozenset({PaymentStatus.SUCCEEDED, PaymentStatus.PROCESSING})


def ref(prefix: str) -> str:
    return f"{prefix}_FAKE{next(_refs):06d}"


class FakeConn:
    """The connection checkout passes through. ``transaction()`` is a savepoint: the world's
    rows are put back if its block raises."""

    def __init__(self, world: World) -> None:
        self._world = world
        self.savepoints = 0
        self.rolled_back = 0

    @contextmanager
    def transaction(self) -> Iterator[None]:
        self.savepoints += 1
        saved = self._world.snapshot()
        try:
            yield
        except BaseException:
            self.rolled_back += 1
            self._world.restore(saved)
            raise


# --- P01 tenancy ------------------------------------------------------------------------------


class FakeTenancy:
    def __init__(self, tenant_id: TenantId, at: datetime) -> None:
        self.tenant = TenantRecord(
            id=tenant_id,
            slug="test-church-001",
            display_name="Test Church 001",
            status=TenantStatus.ACTIVE,
            created_at=at,
        )
        self.settings = TenantSettings(
            tenant_id=tenant_id,
            time_zone="America/New_York",
            profile=church_profile(1),
            policy=ChurchPolicy(),
            features=Features(),
            fee_rates=FeeRates(),
            limits=Limits(),
            giving_enabled=True,
            recurring_paused=False,
            updated_at=at,
        )
        self.all_giving_off = False
        self.calls: list[str] = []

    def get_tenant(self, conn: object) -> TenantRecord:
        return self.tenant

    def get_settings(self, conn: object) -> TenantSettings:
        return self.settings

    def require_giving_enabled(self, conn: object, *, recurring: bool = False) -> TenantSettings:
        self.calls.append(f"require_giving_enabled(recurring={recurring})")
        if self.all_giving_off:
            raise SwitchedOff("all giving is off")
        if self.tenant.status is not TenantStatus.ACTIVE:
            raise SwitchedOff("the church is not active")
        if not self.settings.giving_enabled:
            raise SwitchedOff("the church has switched giving off")
        if recurring and self.settings.recurring_paused:
            raise SwitchedOff("recurring is paused")
        return self.settings

    def set(self, **changes: Any) -> None:
        self.settings = replace(self.settings, **changes)


# --- P08 reconcile ----------------------------------------------------------------------------


class FakeReconcile:
    def __init__(self) -> None:
        self.rate_check = RateCheck(state=RateState.NOT_APPLIED)

    def get_rate_check(self, conn: object) -> RateCheck:
        return self.rate_check


# --- P02 givers -------------------------------------------------------------------------------


class FakeGivers:
    def __init__(self) -> None:
        self.by_email: dict[str, GiverId] = {}
        self.givers: dict[GiverId, GiverRecord] = {}
        self.identities: dict[GiverId, tuple[str, str]] = {}
        self.methods: dict[PaymentMethodId, PaymentMethodRecord] = {}
        self.bank_names: dict[PaymentMethodId, str | None] = {}

    def find_or_create_by_email(
        self, conn: object, *, email: str, name: str, vault: object, at: datetime
    ) -> GiverRecord:
        key = email.strip().lower()
        if key in self.by_email:
            return self.givers[self.by_email[key]]
        giver = GiverRecord(
            id=GiverId(new_uuid()), status=GiverStatus.ACTIVE, processor_customer_ref=None,
            created_at=at,
        )  # fmt: skip
        self.by_email[key] = giver.id
        self.givers[giver.id] = giver
        self.identities[giver.id] = (name, email)
        return giver

    def set_status(self, giver_id: GiverId, status: GiverStatus) -> None:
        self.givers[giver_id] = replace(self.givers[giver_id], status=status)

    def get_giver(self, conn: object, giver_id: GiverId) -> GiverRecord:
        return self.givers[giver_id]

    def set_customer_ref(self, conn: object, giver_id: GiverId, customer_ref: str) -> None:
        giver = self.givers[giver_id]
        if giver.processor_customer_ref not in {None, customer_ref}:
            raise Conflict("the giver already has a processor customer")
        self.givers[giver_id] = replace(giver, processor_customer_ref=customer_ref)

    def save_payment_method(
        self,
        conn: object,
        giver_id: GiverId,
        state: PaymentMethodState,
        *,
        vault: object,
        at: datetime,
    ) -> PaymentMethodRecord:
        # The real P02's two refusals (givers/api.py): not active; another customer's method,
        # including when the giver has no customer yet but the method names one.
        giver = self.givers[giver_id]
        if giver.status is not GiverStatus.ACTIVE:
            raise Conflict("payment methods are saved only for an active giver")
        if state.customer_ref is not None and state.customer_ref != giver.processor_customer_ref:
            raise Conflict("that payment method belongs to another processor customer")
        for method in self.methods.values():
            if method.processor_ref == state.payment_method_ref:
                return method
        if state.kind is MethodKind.BANK and state.verified and not state.mandate_ref:
            raise InvalidInput("an active bank method needs its mandate")
        record = PaymentMethodRecord(
            id=PaymentMethodId(new_uuid()),
            giver_id=giver_id,
            kind=state.kind,
            processor_ref=state.payment_method_ref,
            card_brand=state.card_brand,
            last4=state.last4,
            funding=state.funding,
            mandate_ref=state.mandate_ref,
            status=(
                PaymentMethodStatus.ACTIVE
                if state.verified
                else PaymentMethodStatus.PENDING_VERIFICATION
            ),
        )
        self.methods[record.id] = record
        self.bank_names[record.id] = state.bank_name
        return record

    def get_payment_method(self, conn: object, method_id: PaymentMethodId) -> PaymentMethodRecord:
        if method_id not in self.methods:
            raise NotFound("no such payment method")
        return self.methods[method_id]

    def set_payment_method_status(
        self, conn: object, method_id: PaymentMethodId, status: PaymentMethodStatus, *, at: datetime
    ) -> PaymentMethodRecord:
        self.methods[method_id] = replace(self.methods[method_id], status=status)
        return self.methods[method_id]


# --- P03 ledger -------------------------------------------------------------------------------


@dataclass
class StoredAuthorization:
    id: AuthorizationId
    giver_id: GiverId
    kind: AuthorizationKind
    wording_version: str
    text: str
    text_sha256: bytes
    schedule_id: ScheduleId | None
    payment_method_id: PaymentMethodId | None
    accepted_at: datetime
    revoked: RevocationReason | None = None


@dataclass
class StoredEvent:
    gift_id: GiftId
    from_status: GiftStatus | None
    to_status: GiftStatus
    reason: GiftEventReason
    attempt_id: AttemptId | None


@dataclass
class Unmatched:
    id: UnmatchedPaymentId
    payment_ref: str
    amount_cents: Cents
    claimed_gift_id: GiftId | None
    reason: UnmatchedReason


class FakeLedger:
    def __init__(self, givers: FakeGivers) -> None:
        self._givers = givers
        self.funds: dict[FundId, FundRecord] = {}
        self.gifts: dict[GiftId, GiftRecord] = {}
        self.gift_facts: dict[GiftId, PaymentFacts] = {}
        self.gift_rates: dict[GiftId, FeeRate | None] = {}
        self.attempts: dict[AttemptId, AttemptRecord] = {}
        self.events: list[StoredEvent] = []
        self.authorizations: dict[AuthorizationId, StoredAuthorization] = {}
        self.unmatched: dict[str, Unmatched] = {}
        self.schedules: FakeScheduler | None = None

    # funds
    def add_fund(self, name: str, at: datetime, *, archived: bool = False) -> FundId:
        fund_id = FundId(new_uuid())
        status = FundStatus.ARCHIVED if archived else FundStatus.ACTIVE
        self.funds[fund_id] = FundRecord(fund_id, name, None, status, at)
        return fund_id

    def list_funds(self, conn: object, *, include_archived: bool = False) -> list[FundRecord]:
        return [f for f in self.funds.values() if include_archived or f.status is FundStatus.ACTIVE]

    # gifts
    def create_gift(self, conn: object, gift: NewGift, *, at: datetime) -> GiftRecord:
        if gift.schedule_id is not None:
            assert self.schedules is not None
            sched = self.schedules.rows[gift.schedule_id]
            first = sched.status is ScheduleStatus.PENDING_SETUP and gift.due_date == sched.start
            if not (sched.status is ScheduleStatus.ACTIVE or first):
                raise Conflict("that schedule takes no gift for that date")
            if any(
                g.schedule_id == gift.schedule_id and g.due_date == gift.due_date
                for g in self.gifts.values()
            ):
                raise Conflict("gifts_one_per_schedule_and_date")
        record = GiftRecord(
            id=GiftId(new_uuid()),
            giver_id=gift.giver_id,
            fund_id=gift.fund_id,
            schedule_id=gift.schedule_id,
            due_date=gift.due_date,
            provider_account_id=gift.provider_account_id,
            amount_cents=gift.amount_cents,
            fee_cover_cents=gift.fee_cover_cents,
            total_cents=Cents(gift.amount_cents + gift.fee_cover_cents),
            method_kind=gift.method_kind,
            payment_method_id=gift.payment_method_id,
            status=GiftStatus.CREATED,
            checkout_ref=None,
            payment_ref=None,
            next_attempt_on=None,
            effective_date=None,
            created_at=at,
        )
        self.gifts[record.id] = record
        self.gift_rates[record.id] = gift.fee_rate
        self.events.append(
            StoredEvent(record.id, None, GiftStatus.CREATED, GiftEventReason.GIFT_CREATED, None)
        )
        return record

    def get_gift(self, conn: object, gift_id: GiftId) -> GiftRecord:
        if gift_id not in self.gifts:
            raise NotFound("no such gift")
        return self.gifts[gift_id]

    def get_attempt(
        self, conn: object, attempt_id: AttemptId, *, for_update: bool = False
    ) -> AttemptRecord:
        if attempt_id not in self.attempts:
            raise NotFound("no such attempt")
        return self.attempts[attempt_id]

    def latest_attempt(
        self, conn: object, gift_id: GiftId, *, kind: AttemptKind | None = None
    ) -> AttemptRecord | None:
        mine = [a for a in self.attempts_of(gift_id) if kind is None or a.kind is kind]
        return mine[-1] if mine else None

    def set_checkout_ref(
        self, conn: object, gift_id: GiftId, checkout_ref: str, *, at: datetime
    ) -> None:
        gift = self.gifts[gift_id]
        if gift.checkout_ref not in {None, checkout_ref}:
            raise Conflict("checkout_ref is set once")
        self.gifts[gift_id] = replace(gift, checkout_ref=checkout_ref)
        for attempt in self.attempts_of(gift_id):
            if attempt.status in OPEN_ATTEMPT_STATUSES:
                self.attempts[attempt.id] = replace(attempt, checkout_ref=checkout_ref)

    def move_gift(
        self,
        conn: object,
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
        check_reason_target(reason, to)
        gift = self.gifts[gift_id]
        if gift.status is to:
            return gift
        check_reason(reason, gift.status, to)
        if not gift_transition_allowed(gift.status, to):
            raise Conflict(f"gift cannot move from {gift.status} to {to}")
        if to is GiftStatus.SUCCEEDED and payment is None:
            raise InvalidInput("succeeded needs the payment")
        if payment is not None and to in {GiftStatus.UNKNOWN, GiftStatus.CANCELLED}:
            raise InvalidInput(f"a move to {to.value} carries no payment")
        if attempt_id is not None and self.attempts[attempt_id].gift_id != gift_id:
            raise Conflict("an event names an attempt of its own gift")
        if (
            to is GiftStatus.SUCCEEDED
            and attempt_id is not None
            and self.attempts[attempt_id].status
            not in {AttemptStatus.SUCCEEDED, AttemptStatus.PROCESSING}
        ):
            raise Conflict("a gift succeeds by an attempt that succeeded")
        changes: dict[str, Any] = {"status": to}
        if payment is not None:
            if gift.payment_ref not in {None, payment.payment_ref}:
                raise Conflict("payment_ref is frozen")
            if gift.method_kind is not None and gift.method_kind is not payment.method_kind:
                raise Conflict("the gift was set up for another method")
            if to is GiftStatus.SUCCEEDED and payment.amount_cents != gift.total_cents:
                raise Conflict("the amount taken is not the gift's total")
            changes.update(
                payment_ref=payment.payment_ref,
                method_kind=payment.method_kind,
                payment_method_id=payment.payment_method_id,
            )
            self.gift_facts[gift_id] = payment
        if to is GiftStatus.SUCCEEDED:
            assert payment is not None
            changes["effective_date"] = payment.succeeded_at.date()
        self.events.append(StoredEvent(gift_id, gift.status, to, reason, attempt_id))
        self.gifts[gift_id] = replace(gift, **changes)
        return self.gifts[gift_id]

    # attempts
    def start_attempt(
        self, conn: object, gift_id: GiftId, *, kind: AttemptKind, at: datetime
    ) -> AttemptRecord:
        gift = self.gifts[gift_id]
        if gift.status not in {GiftStatus.CREATED, GiftStatus.PENDING, GiftStatus.FAILED}:
            raise Conflict("that gift takes no new attempt")
        mine = [a for a in self.attempts.values() if a.gift_id == gift_id]
        if any(a.status in OPEN_ATTEMPT_STATUSES for a in mine):
            raise Conflict("an attempt is already open")
        number = len(mine) + 1
        record = AttemptRecord(
            id=AttemptId(new_uuid()),
            gift_id=gift_id,
            attempt_no=number,
            kind=kind,
            provider_account_id=gift.provider_account_id,
            amount_cents=gift.total_cents,
            idempotency_key=idempotency_key_for(gift_id, number),
            status=AttemptStatus.STARTED,
            checkout_ref=None,
            payment_ref=None,
            failure_code=None,
            started_at=at,
            finished_at=None,
            next_check_at=None,
            check_count=0,
            needs_person=False,
        )
        self.attempts[record.id] = record
        return record

    def finish_attempt(
        self,
        conn: object,
        attempt_id: AttemptId,
        outcome: AttemptOutcome,
        *,
        at: datetime,
        expect: AttemptStatus | None = None,
    ) -> AttemptRecord:
        attempt = self.attempts[attempt_id]
        if expect is not None and attempt.status is not expect:
            raise Conflict("the attempt is no longer in the expected status")
        if (attempt.status, outcome.status) == (AttemptStatus.UNKNOWN, AttemptStatus.NOT_SENT) and (
            expect is not AttemptStatus.UNKNOWN
        ):
            raise Conflict("an unknown attempt is set not_sent only by whoever resolved it")
        if (attempt.status, outcome.status) not in ATTEMPT_TRANSITIONS:
            raise Conflict(f"attempt cannot move from {attempt.status} to {outcome.status}")
        if attempt.payment_ref not in {None, outcome.payment_ref}:
            raise Conflict("an attempt's payment never changes")
        done = None if outcome.status in OPEN_ATTEMPT_STATUSES else at
        self.attempts[attempt_id] = replace(
            attempt,
            status=outcome.status,
            payment_ref=outcome.payment_ref or attempt.payment_ref,
            failure_code=outcome.failure_code,
            finished_at=done,
        )
        return self.attempts[attempt_id]

    # unmatched
    def record_unmatched_payment(
        self,
        conn: object,
        *,
        provider_account_id: ProviderAccountId,
        payment_ref: str,
        amount_cents: Cents,
        claimed_gift_id: GiftId | None,
        reason: UnmatchedReason,
        at: datetime,
    ) -> UnmatchedPaymentId | None:
        if payment_ref in self.unmatched:
            return None
        made = Unmatched(
            UnmatchedPaymentId(new_uuid()), payment_ref, amount_cents, claimed_gift_id, reason
        )
        self.unmatched[payment_ref] = made
        return made.id

    # authorizations
    def record_authorization(
        self,
        conn: object,
        giver_id: GiverId,
        *,
        kind: AuthorizationKind,
        wording_version: str,
        text: str,
        schedule_id: ScheduleId | None,
        payment_method_id: PaymentMethodId | None,
        accepted_at: datetime,
        vault: object,
    ) -> AuthorizationId:
        auth = StoredAuthorization(
            id=AuthorizationId(new_uuid()),
            giver_id=giver_id,
            kind=kind,
            wording_version=wording_version,
            text=text,
            text_sha256=hashlib.sha256(text.encode("utf-8")).digest(),
            schedule_id=schedule_id,
            payment_method_id=payment_method_id,
            accepted_at=accepted_at,
        )
        self.authorizations[auth.id] = auth
        return auth.id

    def attach_authorization_method(
        self, conn: object, authorization_id: AuthorizationId, payment_method_id: PaymentMethodId
    ) -> None:
        auth = self.authorizations[authorization_id]
        if auth.payment_method_id is not None:
            raise Conflict("the method is named once")
        method = self._givers.methods[payment_method_id]
        wanted = (
            MethodKind.CARD if auth.kind is AuthorizationKind.RECURRING_CARD else MethodKind.BANK
        )
        if method.kind is not wanted:
            raise Conflict("an authorization of that kind cannot name that method")
        auth.payment_method_id = payment_method_id

    def revoke_authorization(
        self, conn: object, authorization_id: AuthorizationId, *, reason: RevocationReason,
        at: datetime,
    ) -> None:  # fmt: skip
        auth = self.authorizations[authorization_id]
        if auth.revoked is not None:
            raise Conflict("revoked once")
        auth.revoked = reason

    def authorization_text(
        self, conn: object, authorization_id: AuthorizationId, *, vault: object
    ) -> str:
        return self.authorizations[authorization_id].text

    # helpers for tests
    def attempts_of(self, gift_id: GiftId) -> list[AttemptRecord]:
        return sorted(
            (a for a in self.attempts.values() if a.gift_id == gift_id),
            key=lambda a: a.attempt_no,
        )

    def events_of(self, gift_id: GiftId) -> list[StoredEvent]:
        return [e for e in self.events if e.gift_id == gift_id]


# --- P06 scheduler ----------------------------------------------------------------------------


@dataclass
class StoredSchedule:
    id: ScheduleId
    new: NewSchedule
    status: ScheduleStatus
    created_at: datetime
    payment_method_id: PaymentMethodId | None = None
    authorization_id: AuthorizationId | None = None
    first_gift_taken: bool | None = None
    next_due_date: date | None = None
    setup_checkout_ref: str | None = None
    setup_account_id: ProviderAccountId | None = None

    @property
    def start(self) -> date:
        return self.new.start_date


class FakeScheduler:
    def __init__(self, ledger: FakeLedger, givers: FakeGivers, outbox: FakeOutbox) -> None:
        self._ledger = ledger
        self._givers = givers
        self._outbox = outbox
        self.rows: dict[ScheduleId, StoredSchedule] = {}
        ledger.schedules = self

    def create_pending_schedule(
        self, conn: object, schedule: NewSchedule, *, at: datetime
    ) -> ScheduleId:
        schedule_id = ScheduleId(new_uuid())
        self.rows[schedule_id] = StoredSchedule(
            schedule_id, schedule, ScheduleStatus.PENDING_SETUP, at
        )
        return schedule_id

    def set_setup_checkout(
        self,
        conn: object,
        schedule_id: ScheduleId,
        *,
        checkout_ref: str,
        account_id: ProviderAccountId,
        at: datetime,
    ) -> None:
        row = self.rows[schedule_id]
        if row.status is not ScheduleStatus.PENDING_SETUP or row.setup_checkout_ref is not None:
            raise Conflict("only a schedule being set up, once, names its set-up page")
        row.setup_checkout_ref = checkout_ref
        row.setup_account_id = account_id

    def activate_schedule(
        self,
        conn: object,
        schedule_id: ScheduleId,
        *,
        payment_method_id: PaymentMethodId,
        authorization_id: AuthorizationId,
        first_gift_taken: bool,
        at: datetime,
    ) -> None:
        row = self.rows[schedule_id]
        if row.status is not ScheduleStatus.PENDING_SETUP:
            raise Conflict("only a schedule being set up is activated here")
        auth = self._ledger.authorizations[authorization_id]
        method = self._givers.methods[payment_method_id]
        if (
            auth.schedule_id != schedule_id
            or auth.payment_method_id != payment_method_id
            or auth.revoked is not None
            or method.status is not PaymentMethodStatus.ACTIVE
        ):
            raise Conflict(
                "an active schedule needs its own live authorization for an active method"
            )
        row.status = ScheduleStatus.ACTIVE
        row.payment_method_id = payment_method_id
        row.authorization_id = authorization_id
        row.first_gift_taken = first_gift_taken
        # As the real P06 does: the confirmation is the scheduler's to queue.
        self._outbox(
            conn,
            kind=TemplateKind.SCHEDULE_CONFIRMATION,
            recipient=Recipient(kind=RecipientKind.GIVER, giver_id=row.new.giver_id),
            params={"schedule_id": str(schedule_id), "authorization_id": str(authorization_id)},
            vault=None,
            at=at,
        )

    def cancel_schedule(self, conn: object, schedule_id: ScheduleId, *, at: datetime) -> None:
        row = self.rows[schedule_id]
        if row.status is ScheduleStatus.CANCELLED:
            return  # as the real P06: cancelling a cancelled schedule changes nothing
        row.status = ScheduleStatus.CANCELLED
        for auth in self._ledger.authorizations.values():
            if auth.schedule_id == schedule_id and auth.revoked is None:
                auth.revoked = RevocationReason.SCHEDULE_CANCELLED


# --- P11 notify -------------------------------------------------------------------------------


@dataclass
class QueuedEmail:
    kind: TemplateKind
    recipient: object
    params: Mapping[str, object]
    dedupe_key: str


class FakeOutbox:
    def __init__(self) -> None:
        self.emails: list[QueuedEmail] = []

    def __call__(
        self,
        conn: object,
        *,
        kind: TemplateKind,
        recipient: object,
        params: Mapping[str, Any],
        vault: object,
        at: datetime,
        send_after: datetime | None = None,
    ) -> object:
        check_params(kind, params)
        key = dedupe_key_for(kind, params)
        if any(e.dedupe_key == key for e in self.emails):
            return None
        self.emails.append(QueuedEmail(kind, recipient, dict(params), key))
        return new_uuid()

    def of(self, kind: TemplateKind) -> list[QueuedEmail]:
        return [e for e in self.emails if e.kind is kind]

    def alerts(self) -> list[Mapping[str, object]]:
        return [e.params for e in self.of(TemplateKind.OFFICER_ALERT)]


# --- The shared stuck-items writer ------------------------------------------------------------


class FakeStuck:
    """``StuckItemsApi`` with the real rules: counted, set aside at the limit, resolved."""

    def __init__(self) -> None:
        self.items: dict[tuple[StuckKind, str], dict[str, Any]] = {}

    def record_failure(
        self, conn: object, *, kind: StuckKind, subject_id: str, error_code: str, at: datetime
    ) -> StuckState:
        item = self.items.get((kind, subject_id))
        if item is None or item["status"] == "resolved":
            item = {"tries": 0, "status": "failing", "code": error_code}
            self.items[(kind, subject_id)] = item
        item["tries"] += 1
        item["code"] = error_code
        if item["status"] == "failing" and item["tries"] >= SET_ASIDE_AFTER_TRIES:
            item["status"] = "set_aside"
            return StuckState(tries=item["tries"], set_aside=True, newly_set_aside=True)
        return StuckState(
            tries=item["tries"], set_aside=item["status"] == "set_aside", newly_set_aside=False
        )

    def is_set_aside(self, conn: object, *, kind: StuckKind, subject_id: str) -> bool:
        item = self.items.get((kind, subject_id))
        return item is not None and item["status"] == "set_aside"

    def resolve(self, conn: object, *, kind: StuckKind, subject_id: str, at: datetime) -> None:
        item = self.items.get((kind, subject_id))
        if item is not None:
            item["status"] = "resolved"

    def set_aside_now(
        self, conn: object, *, kind: StuckKind, subject_id: str, error_code: str, at: datetime
    ) -> bool:
        item = self.items.get((kind, subject_id))
        newly = item is None or item["status"] != "set_aside"
        tries = 0 if item is None or item["status"] == "resolved" else item["tries"]
        self.items[(kind, subject_id)] = {
            "tries": tries + 1,
            "status": "set_aside",
            "code": error_code,
        }
        return newly

    def set_aside_items(self, conn: object) -> list[Any]:
        return []


# --- P04 provider -----------------------------------------------------------------------------


@dataclass
class Session:
    request: CheckoutRequest
    idempotency_key: str
    redirect: CheckoutRedirect
    status: CheckoutStatus = CheckoutStatus.OPEN
    payment_ref: str | None = None
    payment_method_ref: str | None = None
    customer_ref: str | None = None
    method_kind: MethodKind | None = None
    mandate_ref: str | None = None
    setup_waiting: bool = False


@dataclass
class FakeProvider:
    """Enough of ``PaymentProvider`` for checkout, with a small script: ``pay``, ``expire``.
    Like Stripe, a key is replayed only with the identical request."""

    clock_at: datetime
    url_scheme: str = "https://"
    sessions: dict[str, Session] = field(default_factory=dict)
    payments: dict[str, PaymentState] = field(default_factory=dict)
    methods: dict[str, PaymentMethodState] = field(default_factory=dict)
    detached: list[str] = field(default_factory=list)
    calls: list[str] = field(default_factory=list)
    fail_create: bool = False
    fail_fetch: bool = False
    fail_payment_fetch: bool = False
    fail_method_fetch: bool = False
    fail_detach: bool = False
    fail_customer: bool = False
    fail_cancel: bool = False
    taken_before_cancel: bool = False
    on_cancel: list[Any] = field(default_factory=list)
    on_create: list[Any] = field(default_factory=list)
    customers: dict[str, tuple[str, str]] = field(default_factory=dict)  # key: (ref, cus)

    def create_customer(self, *, reference: str, idempotency_key: str) -> str:
        """Like Stripe: the same key with the same reference is the same customer; with
        another reference, refused."""
        self.calls.append("create_customer")
        if self.fail_customer:
            raise ProviderError("down")
        if idempotency_key in self.customers:
            kept_reference, customer = self.customers[idempotency_key]
            if kept_reference != reference:
                raise ProviderError("the same key with another request")
            return customer
        customer = ref("cus")
        self.customers[idempotency_key] = (reference, customer)
        return customer

    def create_checkout(self, req: CheckoutRequest, *, idempotency_key: str) -> CheckoutRedirect:
        self.calls.append("create_checkout")
        for hook in self.on_create:
            hook(req, idempotency_key)
        if self.fail_create:
            raise ProviderError("down")
        for session in self.sessions.values():
            if session.idempotency_key == idempotency_key:
                if session.request != req:
                    raise ProviderError("the same key with another request")
                return session.redirect
        checkout_ref = ref("cs")
        redirect = CheckoutRedirect(
            checkout_ref=checkout_ref,
            url=f"{self.url_scheme}checkout.example.test/pay/{checkout_ref}",
            expires_at=req.expires_at or self.clock_at + timedelta(hours=24),
        )
        self.sessions[checkout_ref] = Session(req, idempotency_key, redirect)
        return redirect

    def fetch_checkout(self, ref_: str) -> CheckoutResult:
        self.calls.append("fetch_checkout")
        if self.fail_fetch:
            raise ProviderError("down")
        s = self.sessions[ref_]
        complete = s.status is CheckoutStatus.COMPLETE
        # As P04 maps a Stripe session (stripe_shapes.checkout_result), never set by hand: in
        # payment mode ready only while the payment is taking the money (succeeded or
        # processing, read now); in set-up mode once the set-up succeeded.
        if s.request.mode is CheckoutMode.PAYMENT:
            payment = None if s.payment_ref is None else self.payments[s.payment_ref]
            ready = complete and payment is not None and payment.status in _TAKING
        else:
            ready = complete and not s.setup_waiting
        return CheckoutResult(
            checkout_ref=ref_,
            reference=s.request.reference,
            mode=s.request.mode,
            status=s.status,
            amount_cents=s.request.amount_cents,
            payment_ref=s.payment_ref,
            payment_method_ref=s.payment_method_ref,
            customer_ref=s.customer_ref if complete else None,
            method_kind=s.method_kind,
            mandate_ref=s.mandate_ref,
            method_ready=ready,
        )

    def fetch_payment(self, ref_: str) -> PaymentState:
        self.calls.append("fetch_payment")
        if self.fail_payment_fetch:
            raise ProviderError("down")
        return self.payments[ref_]

    def fetch_payment_method(self, ref_: str) -> PaymentMethodState:
        self.calls.append("fetch_payment_method")
        if self.fail_method_fetch:
            raise ProviderError("down")
        return self.methods[ref_]

    def cancel_payment(self, ref_: str) -> PaymentState:
        """Like Stripe: a failed (or waiting) payment becomes ``canceled``; one that took the
        money is returned as it is. ``taken_before_cancel``: the giver's bank or card took it
        just before (the payment comes back succeeded). ``fail_cancel``: no answer."""
        self.calls.append("cancel_payment")
        for hook in self.on_cancel:
            hook(ref_)
        if self.fail_cancel:
            raise ProviderError("down")
        payment = self.payments[ref_]
        if self.taken_before_cancel and payment.status is PaymentStatus.FAILED:
            payment = replace(
                payment,
                status=PaymentStatus.SUCCEEDED,
                failure_code=None,
                succeeded_at=self.clock_at + timedelta(seconds=3),
            )
        elif payment.status in {PaymentStatus.FAILED, PaymentStatus.REQUIRES_ACTION}:
            payment = replace(payment, status=PaymentStatus.CANCELED)
        self.payments[ref_] = payment
        return payment

    def detach_payment_method(self, ref_: str) -> None:
        self.calls.append("detach_payment_method")
        if self.fail_detach:
            raise ProviderError("down")
        self.detached.append(ref_)

    # --- script ---

    def pay(
        self,
        checkout_ref: str,
        *,
        kind: MethodKind = MethodKind.CARD,
        status: PaymentStatus = PaymentStatus.SUCCEEDED,
        amount: int | None = None,
        reference: str | None = "same",
        attempt_reference: str | None = "same",
        verified: bool = True,
        failure_code: FailureCode | None = None,
        customer_ref: str | None = "new",
        mandate_on_method: bool = True,
        setup_waiting: bool = False,
    ) -> Session:
        """The giver finishes the page: a payment (payment mode) and/or a saved method.
        ``verified=False``: the saved method reads unverified. ``setup_waiting``: the set-up
        still waits on the giver (a bank account awaiting micro-deposits), so the page is
        not ready; in payment mode that is a payment ``requires_action``."""
        s = self.sessions[checkout_ref]
        s.status = CheckoutStatus.COMPLETE
        s.method_kind = kind
        s.setup_waiting = setup_waiting
        s.customer_ref = s.request.customer_ref or (ref("cus") if customer_ref == "new" else None)
        if s.request.save_method:
            method_ref = ref("pm")
            s.payment_method_ref = method_ref
            if kind is MethodKind.BANK:
                s.mandate_ref = ref("mandate")
            self.methods[method_ref] = PaymentMethodState(
                payment_method_ref=method_ref,
                customer_ref=s.customer_ref,
                kind=kind,
                card_brand=CardBrand.VISA if kind is MethodKind.CARD else None,
                bank_name="Test Bank" if kind is MethodKind.BANK else None,
                last4="4242",
                funding=Funding.DEBIT if kind is MethodKind.CARD else Funding.UNKNOWN,
                mandate_ref=s.mandate_ref if mandate_on_method else None,
                usable=True,
                verified=verified,
            )
        if s.request.mode is CheckoutMode.PAYMENT:
            assert s.request.amount_cents is not None
            payment_ref = ref("pi")
            s.payment_ref = payment_ref
            self.payments[payment_ref] = self.payment(
                payment_ref,
                status=status,
                amount=s.request.amount_cents if amount is None else amount,
                reference=s.request.reference if reference == "same" else reference,
                attempt_reference=(
                    s.request.attempt_reference
                    if attempt_reference == "same"
                    else attempt_reference
                ),
                kind=kind,
                customer_ref=s.customer_ref,
                method_ref=s.payment_method_ref,
                failure_code=failure_code,
            )
        return s

    def payment(
        self,
        payment_ref: str,
        *,
        status: PaymentStatus,
        amount: int,
        reference: str | None,
        attempt_reference: str | None,
        kind: MethodKind = MethodKind.CARD,
        customer_ref: str | None = None,
        method_ref: str | None = None,
        failure_code: FailureCode | None = None,
    ) -> PaymentState:
        if status in {PaymentStatus.FAILED} and failure_code is None:
            failure_code = FailureCode.GENERIC_DECLINE
        card = kind is MethodKind.CARD
        return PaymentState(
            payment_ref=payment_ref,
            status=status,
            amount_cents=Cents(amount),
            reference=reference,
            attempt_reference=attempt_reference,
            customer_ref=customer_ref,
            payment_method_ref=method_ref,
            method_kind=kind,
            created_at=self.clock_at,
            failure_code=failure_code,
            succeeded_at=(
                self.clock_at + timedelta(seconds=2) if status is PaymentStatus.SUCCEEDED else None
            ),
            card_brand=CardBrand.VISA if card else None,
            funding=Funding.CREDIT if card else None,
        )

    def succeed(self, payment_ref: str, at: datetime) -> None:
        """A bank debit that was processing has succeeded at ``at``."""
        self.payments[payment_ref] = replace(
            self.payments[payment_ref], status=PaymentStatus.SUCCEEDED, succeeded_at=at
        )

    def expire(self, checkout_ref: str) -> None:
        self.sessions[checkout_ref].status = CheckoutStatus.EXPIRED

    def only_session(self) -> Session:
        assert len(self.sessions) == 1
        return next(iter(self.sessions.values()))

    def last_session(self) -> Session:
        return list(self.sessions.values())[-1]


class FakeFactory:
    def __init__(self, provider: FakeProvider, tenant_id: TenantId) -> None:
        self.provider = provider
        self.tenant_id = tenant_id
        self.account_id = ProviderAccountId(new_uuid())
        self.active = True
        self.mode = ProviderMode.TEST
        self.calls: list[str] = []

    def _bound(self) -> BoundProvider:
        return BoundProvider(self.account_id, ProcessorName.FAKE, self.mode, self.provider)

    def provider_for(self, tenant_id: TenantId, conn: object) -> BoundProvider:
        self.calls.append("provider_for")
        assert tenant_id == self.tenant_id
        if not self.active:
            raise SwitchedOff("no active processor account")
        return self._bound()

    def provider_for_account(
        self, tenant_id: TenantId, conn: object, account_id: ProviderAccountId
    ) -> BoundProvider:
        self.calls.append("provider_for_account")
        assert tenant_id == self.tenant_id
        if account_id != self.account_id:
            raise NotFound("no such account")
        return self._bound()


# --- P05's own reads, from the fakes' state ---------------------------------------------------


class FakeReads:
    def __init__(
        self, ledger: FakeLedger, scheduler: FakeScheduler, givers: FakeGivers, stuck: FakeStuck
    ) -> None:
        self._ledger = ledger
        self._scheduler = scheduler
        self._givers = givers
        self._stuck = stuck
        self.locks: list[str] = []

    def _aside(self, subject: object) -> bool:
        return self._stuck.is_set_aside(
            None, kind=StuckKind.CHECKOUT_EXPIRY, subject_id=str(subject)
        )

    def lock_reference(self, conn: object, tenant_id: TenantId, reference: str) -> None:
        self.locks.append(reference)

    def lock_customer(self, conn: object, tenant_id: TenantId, giver_id: GiverId) -> None:
        self.locks.append(f"customer:{giver_id}")

    def schedule(self, conn: object, schedule_id: ScheduleId) -> ScheduleRow | None:
        row = self._scheduler.rows.get(schedule_id)
        if row is None:
            return None
        new = row.new
        return ScheduleRow(
            id=row.id,
            giver_id=new.giver_id,
            fund_id=new.fund_id,
            status=row.status,
            method_kind=new.method_kind,
            amount_cents=new.amount_cents,
            fee_cover_cents=new.fee_cover_cents,
            cadence=new.cadence,
            start_date=new.start_date,
            next_due_date=row.next_due_date,
            anchor_weekday=new.anchor_weekday,
            anchor_day_1=new.anchor_day_1,
            anchor_day_2=new.anchor_day_2,
            setup_checkout_ref=row.setup_checkout_ref,
            setup_provider_account_id=row.setup_account_id,
            created_at=row.created_at,
        )

    def first_gift(self, conn: object, schedule_id: ScheduleId) -> GiftId | None:
        for gift in self._ledger.gifts.values():
            if gift.schedule_id == schedule_id:
                return gift.id
        return None

    def live_authorization(self, conn: object, schedule_id: ScheduleId) -> AuthorizationRow | None:
        live = [
            a
            for a in self._ledger.authorizations.values()
            if a.schedule_id == schedule_id and a.revoked is None
        ]
        if not live:
            return None
        return AuthorizationRow(live[-1].id, live[-1].payment_method_id)

    def open_checkouts(self, conn: object, *, started_before: datetime) -> list[GiftId]:
        found = []
        for gift in self._ledger.gifts.values():
            if gift.status not in {GiftStatus.CREATED, GiftStatus.PENDING}:
                continue
            if self._aside(gift.id):
                continue
            for a in self._ledger.attempts_of(gift.id):
                if (
                    a.kind is AttemptKind.CHECKOUT
                    and a.status is AttemptStatus.STARTED
                    and a.started_at <= started_before
                ):
                    found.append(gift.id)
        return found

    def pending_setups(self, conn: object, *, created_before: datetime) -> list[ScheduleId]:
        found = []
        for row in self._scheduler.rows.values():
            if row.status is not ScheduleStatus.PENDING_SETUP or row.created_at > created_before:
                continue
            if self._aside(row.id):
                continue
            if any(g.schedule_id == row.id for g in self._ledger.gifts.values()):
                continue
            if any(
                a.schedule_id == row.id and a.payment_method_id is not None
                for a in self._ledger.authorizations.values()
            ):
                continue
            found.append(row.id)
        return found

    def ready_schedules(self, conn: object) -> list[ReadySchedule]:
        found = []
        for row in self._scheduler.rows.values():
            if row.status is not ScheduleStatus.PENDING_SETUP or self._aside(row.id):
                continue
            for a in self._ledger.authorizations.values():
                if a.schedule_id != row.id or a.revoked is not None or a.payment_method_id is None:
                    continue
                method = self._givers.methods[a.payment_method_id]
                if (
                    method.status is PaymentMethodStatus.ACTIVE
                    and method.kind is row.new.method_kind
                ):
                    found.append(ReadySchedule(row.id, a.id, a.payment_method_id))
        return found


# --- Everything together ----------------------------------------------------------------------


class World:
    """One church with every fake wired to one ``CheckoutService``."""

    def __init__(self, at: datetime) -> None:
        self.at = at
        self.tenant_id = TenantId(new_uuid())
        self.tenancy = FakeTenancy(self.tenant_id, at)
        self.reconcile = FakeReconcile()
        self.givers = FakeGivers()
        self.ledger = FakeLedger(self.givers)
        self.outbox = FakeOutbox()
        self.scheduler = FakeScheduler(self.ledger, self.givers, self.outbox)
        self.stuck = FakeStuck()
        self.provider = FakeProvider(clock_at=at)
        self.factory = FakeFactory(self.provider, self.tenant_id)
        self.reads = FakeReads(self.ledger, self.scheduler, self.givers, self.stuck)
        self.fund_id = self.ledger.add_fund("General Fund", at)
        self.conn = FakeConn(self)
        self.transactions_opened = 0
        self.open_transactions = 0
        self.service = CheckoutService(
            tenancy=self.tenancy,
            givers=self.givers,
            ledger=self.ledger,
            scheduler=self.scheduler,
            reconcile=self.reconcile,
            providers=self.factory,
            enqueue_email=self.outbox,
            vault=object(),  # type: ignore[arg-type]
            return_urls=HttpsReturnUrls("https://giving.example.test"),
            reads=self.reads,
            transactions=self.transactions,
            stuck=self.stuck,
        )

    @contextmanager
    def transactions(self, tenant_id: TenantId) -> Iterator[Any]:
        """One ``tenant_tx``: rolled back (the rows put back) if the block raises."""
        assert tenant_id == self.tenant_id
        self.transactions_opened += 1
        self.open_transactions += 1
        saved = self.snapshot()
        try:
            yield self.conn
        except BaseException:
            self.restore(saved)
            raise
        finally:
            self.open_transactions -= 1

    _ROWS = (
        ("givers", ("by_email", "givers", "identities", "methods", "bank_names")),
        (
            "ledger",
            (
                "gifts",
                "gift_facts",
                "gift_rates",
                "attempts",
                "events",
                "authorizations",
                "unmatched",
            ),
        ),
        ("scheduler", ("rows",)),
        ("outbox", ("emails",)),
        ("stuck", ("items",)),
    )

    def snapshot(self) -> dict[tuple[str, str], Any]:
        return {
            (owner, name): copy.deepcopy(getattr(getattr(self, owner), name))
            for owner, names in self._ROWS
            for name in names
        }

    def restore(self, saved: dict[tuple[str, str], Any]) -> None:
        for (owner, name), value in saved.items():
            setattr(getattr(self, owner), name, value)

    def shown(self, request: Any) -> Any:
        """``request`` as our page posts it: with the hash of the text it showed (unchanged
        if our page could not show any: ``start`` then refuses it on its own)."""
        try:
            text = self.service.authorization_text(self.conn, request, at=self.at)
        except GivingError:
            return request
        if text is None:
            return request
        return replace(request, shown_text_sha256=hashlib.sha256(text.encode()).digest())

    def nothing_written(self) -> bool:
        return not (
            self.givers.givers
            or self.ledger.gifts
            or self.ledger.attempts
            or self.ledger.authorizations
            or self.scheduler.rows
            or self.provider.sessions
            or self.outbox.emails
        )


def person(n: int = 1) -> dict[str, str]:
    return {"name": giver_name(n), "email": giver_email(n)}


def set_rate(world: World, state: RateState, rate: FeeRate | None = None) -> None:
    world.reconcile.rate_check = RateCheck(state=state, entered_card_rate=rate)


def flatten(items: Iterable[Iterable[str]]) -> list[str]:
    return [x for group in items for x in group]


def profile_without_phone() -> ChurchProfile:
    return replace(church_profile(1), phone=None, legal_name=None)
