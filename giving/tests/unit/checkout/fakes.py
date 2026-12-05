# SPDX-License-Identifier: AGPL-3.0-or-later
"""Small in-memory stand-ins for the packages checkout calls (P01, P02, P03, P04, P06, P08,
P11), written from their contracts only. They keep the rules checkout relies on (status
machines, one open attempt, set-once fields, de-duplicated email) so a checkout bug shows up
as a refused call, as it would against the real packages and the database.
"""

from __future__ import annotations

import hashlib
import itertools
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from typing import Any

from giving.checkout.repository import (
    AttemptRow,
    AuthorizationRow,
    OpenCheckout,
    ReadySchedule,
    ScheduleRow,
)
from giving.checkout.service import CheckoutService, HttpsReturnUrls
from giving.contracts.authz import ChurchPolicy
from giving.contracts.email import TemplateKind, check_params, dedupe_key_for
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
    ProviderEvent,
    ProviderObject,
    ProviderObjectKind,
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
from giving.contracts.tenancy import TenantRecord, TenantSettings
from giving.core.errors import Conflict, InvalidInput, NotFound, SwitchedOff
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
    new_uuid,
)
from giving.core.money import Cents
from tests.fixtures.factories import church_profile, giver_email, giver_name

_refs = itertools.count(1)


def ref(prefix: str) -> str:
    return f"{prefix}_FAKE{next(_refs):06d}"


CONN: Any = object()
"""Checkout passes the connection through; the fakes do not use it."""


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
        self.gift_rates = getattr(self, "gift_rates", {})
        self.gift_rates[record.id] = gift.fee_rate
        self.events.append(
            StoredEvent(record.id, None, GiftStatus.CREATED, GiftEventReason.GIFT_CREATED, None)
        )
        return record

    def get_gift(self, conn: object, gift_id: GiftId) -> GiftRecord:
        if gift_id not in self.gifts:
            raise NotFound("no such gift")
        return self.gifts[gift_id]

    def set_checkout_ref(
        self, conn: object, gift_id: GiftId, checkout_ref: str, *, at: object = None
    ) -> None:
        gift = self.gifts[gift_id]
        if gift.checkout_ref not in {None, checkout_ref}:
            raise Conflict("checkout_ref is set once")
        self.gifts[gift_id] = replace(gift, checkout_ref=checkout_ref)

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
        gift = self.gifts[gift_id]
        if gift.status is to:
            return gift
        if not gift_transition_allowed(gift.status, to):
            raise Conflict(f"gift cannot move from {gift.status} to {to}")
        if to is GiftStatus.SUCCEEDED and payment is None:
            raise InvalidInput("succeeded needs the payment")
        if attempt_id is not None and self.attempts[attempt_id].gift_id != gift_id:
            raise Conflict("an event names an attempt of its own gift")
        changes: dict[str, Any] = {"status": to}
        if payment is not None:
            if gift.payment_ref not in {None, payment.payment_ref}:
                raise Conflict("payment_ref is frozen")
            changes.update(
                payment_ref=payment.payment_ref,
                method_kind=payment.method_kind,
                payment_method_id=payment.payment_method_id,
            )
            self.gift_facts[gift_id] = payment
        if to is GiftStatus.SUCCEEDED:
            changes["effective_date"] = at.date()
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
        self, conn: object, attempt_id: AttemptId, outcome: AttemptOutcome, *, at: datetime
    ) -> AttemptRecord:
        attempt = self.attempts[attempt_id]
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
    ) -> bool:
        if payment_ref in self.unmatched:
            return False
        self.unmatched[payment_ref] = Unmatched(payment_ref, amount_cents, claimed_gift_id, reason)
        return True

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

    @property
    def start(self) -> date:
        return self.new.start_date


class FakeScheduler:
    def __init__(self, ledger: FakeLedger, givers: FakeGivers) -> None:
        self._ledger = ledger
        self._givers = givers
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

    def cancel_schedule(self, conn: object, schedule_id: ScheduleId, *, at: datetime) -> None:
        row = self.rows[schedule_id]
        if row.status is ScheduleStatus.CANCELLED:
            raise Conflict("a cancelled schedule never changes")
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


@dataclass
class FakeProvider:
    """Enough of ``PaymentProvider`` for checkout, with a small script: ``pay``, ``expire``."""

    clock_at: datetime
    url_scheme: str = "https://"
    sessions: dict[str, Session] = field(default_factory=dict)
    payments: dict[str, PaymentState] = field(default_factory=dict)
    methods: dict[str, PaymentMethodState] = field(default_factory=dict)
    detached: list[str] = field(default_factory=list)
    calls: list[str] = field(default_factory=list)
    fail_fetch: bool = False
    fail_detach: bool = False
    on_create: list[Any] = field(default_factory=list)

    def create_checkout(self, req: CheckoutRequest, *, idempotency_key: str) -> CheckoutRedirect:
        self.calls.append("create_checkout")
        for hook in self.on_create:
            hook(req, idempotency_key)
        for session in self.sessions.values():
            if session.idempotency_key == idempotency_key:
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
        )

    def fetch_payment(self, ref_: str) -> PaymentState:
        self.calls.append("fetch_payment")
        return self.payments[ref_]

    def fetch_event_object(self, event: ProviderEvent) -> ProviderObject:
        self.calls.append("fetch_event_object")
        assert event.object_kind is ProviderObjectKind.PAYMENT_METHOD
        return ProviderObject(
            kind=ProviderObjectKind.PAYMENT_METHOD,
            ref=event.object_ref,
            payment_method=self.methods[event.object_ref],
        )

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
    ) -> Session:
        """The giver finishes the page: a payment (payment mode) and/or a saved method."""
        s = self.sessions[checkout_ref]
        s.status = CheckoutStatus.COMPLETE
        s.method_kind = kind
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
                mandate_ref=s.mandate_ref,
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
            card_brand=CardBrand.VISA if card else None,
            funding=Funding.CREDIT if card else None,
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
    def __init__(self, ledger: FakeLedger, scheduler: FakeScheduler, givers: FakeGivers) -> None:
        self._ledger = ledger
        self._scheduler = scheduler
        self._givers = givers
        self.locks: list[str] = []

    def lock_reference(self, conn: object, reference: str) -> None:
        self.locks.append(reference)

    def latest_checkout_attempt(self, conn: object, gift_id: GiftId) -> AttemptRow | None:
        mine = [a for a in self._ledger.attempts_of(gift_id) if a.kind is AttemptKind.CHECKOUT]
        if not mine:
            return None
        a = mine[-1]
        return AttemptRow(a.id, a.status, a.payment_ref)

    def schedule(self, conn: object, schedule_id: ScheduleId) -> ScheduleRow | None:
        row = self._scheduler.rows.get(schedule_id)
        if row is None:
            return None
        return ScheduleRow(
            row.id, row.new.giver_id, row.new.fund_id, row.status, row.new.method_kind
        )

    def first_gift(self, conn: object, schedule_id: ScheduleId) -> GiftId | None:
        row = self._scheduler.rows[schedule_id]
        for gift in self._ledger.gifts.values():
            if gift.schedule_id == schedule_id and gift.due_date == row.start:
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

    def open_checkouts(self, conn: object, *, started_before: datetime) -> list[OpenCheckout]:
        found = []
        for gift in self._ledger.gifts.values():
            if gift.status is not GiftStatus.PENDING or gift.checkout_ref is None:
                continue
            for a in self._ledger.attempts_of(gift.id):
                if (
                    a.kind is AttemptKind.CHECKOUT
                    and a.status is AttemptStatus.STARTED
                    and a.started_at <= started_before
                ):
                    found.append(OpenCheckout(gift.id, gift.checkout_ref, gift.provider_account_id))
        return found

    def abandoned_setups(self, conn: object, *, created_before: datetime) -> list[ScheduleId]:
        found = []
        for row in self._scheduler.rows.values():
            if row.status is not ScheduleStatus.PENDING_SETUP or row.created_at > created_before:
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
            if row.status is not ScheduleStatus.PENDING_SETUP:
                continue
            for a in self._ledger.authorizations.values():
                if a.schedule_id != row.id or a.revoked is not None or a.payment_method_id is None:
                    continue
                if self._givers.methods[a.payment_method_id].status is PaymentMethodStatus.ACTIVE:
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
        self.scheduler = FakeScheduler(self.ledger, self.givers)
        self.outbox = FakeOutbox()
        self.provider = FakeProvider(clock_at=at)
        self.factory = FakeFactory(self.provider, self.tenant_id)
        self.reads = FakeReads(self.ledger, self.scheduler, self.givers)
        self.fund_id = self.ledger.add_fund("General Fund", at)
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
        )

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
