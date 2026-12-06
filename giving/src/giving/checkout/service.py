# SPDX-License-Identifier: AGPL-3.0-or-later
"""``CheckoutService``: starting and completing gifts on the processor's hosted page (P05).

Implements ``contracts.checkout.CheckoutApi``. It writes no table itself: it calls the
owners (tenancy, givers, ledger, scheduler, notify, the shared ``stuck_items`` writer).

**Start** (two transactions, decision 5 and R5). In a first ``tenant_tx``, which commits:
check on the server (switches, limits, features, the fund, the wording the giver was shown),
work out a covered fee with ``fee_rate_for`` only, find or create the giver and, under
``LockName.CUSTOMER``, read the giver's processor customer; then write the gift and its
checkout attempt (one-time), or the ``pending_setup`` schedule and the authorization the giver
accepted and then either the first gift (``due_date = start_date``) and its attempt or nothing
more (a set-up page). Then, **with no transaction open**, ask the processor for the page with
the attempt's key (or the schedule's set-up key). Then, in a second ``tenant_tx``, name the page
(on the gift, or on the schedule with ``set_setup_checkout``) and move the gift to ``pending``.
If the processor refuses, a third transaction cancels what the first wrote; a crash between
leaves rows that ``expire_abandoned`` settles by replaying the request with the same key.

**Complete** (one path for the return and the webhook, whichever comes first;
``complete_checkout``). Only a ``CheckoutResult``, ``PaymentState`` and ``PaymentMethodState``
**fetched from the processor** are acted on. **The money is recorded first** (R4): the attempt
finished, the gift moved, the receipt queued. Only then, inside a savepoint, the customer is
stored, the method saved and the schedule activated; a refusal there is logged by id and
alerted to the officers, and leaves the schedule ``pending_setup`` (review checkout F1). A
payment that cannot be the gift's (a second payment, another page, another method kind, another
amount, a cancelled gift) never changes the gift: once ``succeeded`` it is recorded with
``record_unmatched_payment`` and the officers are alerted, with the unmatched payment's id as
the alert's subject (contract-gaps 16, 17).

**Expire** (``expire_abandoned``). Each gift or schedule is handled in its own transactions
(R2): ask the processor about each page that should have closed and apply the answer
(expired, or completed after all), settle starts that stopped before their page was named,
and activate schedules whose method has become usable. One that fails is counted in
``stuck_items``; after ``SET_ASIDE_AFTER_TRIES`` it is set aside and the officers are alerted.

Logging names ids only: never a name, an email, an amount tied to a person, or a key.
"""

from __future__ import annotations

import hashlib
import logging
import re
from calendar import monthrange
from contextlib import AbstractContextManager
from dataclasses import dataclass, replace
from datetime import date, datetime
from functools import partial
from typing import TYPE_CHECKING, Final, Protocol
from uuid import UUID

import psycopg

from giving.checkout.rules import (
    CHECKOUT_LIFETIME,
    MAX_START_AHEAD,
    GiftPlan,
    RecurringPlan,
    authorization_kind,
    page_description,
    plan_gift,
    schedule_anchors,
)
from giving.checkout.wording import (
    CHANGE_WORDING_VERSIONS,
    WORDING_VERSIONS,
    AuthorizationTerms,
    render_authorization,
)
from giving.contracts.checkout import CheckoutReadAhead, Completed, ReturnOutcome
from giving.contracts.email import AlertCode, Recipient, RecipientKind, TemplateKind
from giving.contracts.ledger import (
    ATTEMPT_TRANSITIONS,
    NO_CENTS,
    AttemptKind,
    AttemptOutcome,
    AttemptStatus,
    Cadence,
    FundStatus,
    GiftStatus,
    GiverStatus,
    NewGift,
    PaymentFacts,
    PaymentMethodStatus,
    ScheduleStatus,
    gift_transition_allowed,
)
from giving.contracts.provider import (
    CheckoutMode,
    CheckoutRequest,
    CheckoutStatus,
    FailureCode,
    MethodKind,
    PaymentStatus,
    ProviderError,
    customer_idempotency_key_for,
    setup_idempotency_key_for,
)
from giving.contracts.reasons import GiftEventReason, UnmatchedReason
from giving.contracts.scheduler import NewSchedule
from giving.contracts.settings import fee_cover_cents, fee_rate_for
from giving.contracts.stuck import HELD_ATTEMPT_CODE, MONEY_HELD_CODE, StuckKind
from giving.core.clock import local_date
from giving.core.errors import ConfigError, Conflict, GivingError, InvalidInput, NotFound
from giving.core.ids import AttemptId, GiftId, ScheduleId, parse_id
from giving.db.stuck import stuck_items
from giving.db.tx import tenant_tx

if TYPE_CHECKING:
    from collections.abc import Callable

    from giving.checkout.repository import CheckoutReads, ScheduleRow
    from giving.contracts.checkout import CheckoutApi, GiftRequest
    from giving.contracts.email import EnqueueEmail
    from giving.contracts.givers import GiversApi, PaymentMethodRecord
    from giving.contracts.ledger import AttemptRecord, FundRecord, GiftRecord, LedgerApi
    from giving.contracts.provider import (
        BoundProvider,
        CheckoutRedirect,
        CheckoutResult,
        PaymentMethodState,
        PaymentState,
        ProviderFactory,
    )
    from giving.contracts.reconcile import ReconcileApi
    from giving.contracts.scheduler import ScheduleChange, SchedulerApi
    from giving.contracts.settings import FeeRate
    from giving.contracts.stuck import StuckItemsApi
    from giving.contracts.tenancy import TenancyApi, TenantRecord, TenantSettings
    from giving.contracts.vault import KeyVault
    from giving.core.ids import AuthorizationId, GiverId, TenantId
    from giving.core.money import Cents
    from giving.db.pool import Conn, Pool

log = logging.getLogger(__name__)

METHOD_NOT_READY: Final = (
    "That bank account is not verified yet. Please choose a bank account you can sign in to,"
    " or use a card."
)
"""The plain refusal of a completion whose method is not usable yet (decision 33)."""

REVIEW_AGAIN: Final = "The wording changed after it was shown. Please review it again."
"""The refusal when the authorization we would store is not the text the giver saw (F5)."""

TAKEN: Final = frozenset({PaymentStatus.SUCCEEDED, PaymentStatus.PROCESSING})
"""A first payment in one of these starts its schedule (review checkout F13)."""


_FAILURES: Final = (GivingError, psycopg.Error)
"""What a refusal from a neighbour or the database can raise. Caught only where an item must
not stop the rest (R2) or a refusal must not undo money already recorded (R4)."""


class ReturnUrls(Protocol):
    """Where the hosted page sends the giver back: ``(success_url, cancel_url)`` for one
    checkout ``reference`` (a gift or schedule id) of church ``tenant``. Both https. The
    giver's return is only a nudge to look: completion always fetches from the processor."""

    def __call__(self, tenant: TenantRecord, reference: str) -> tuple[str, str]: ...


class TenantTransactions(Protocol):
    """Opens one church's ``tenant_tx`` (``giving.db.tenant_tx`` on the pool)."""

    def __call__(self, tenant_id: TenantId) -> AbstractContextManager[Conn]: ...


# VERIFY-WITH-STRIPE: 15 (Checkout fills in this template in the success address)
CHECKOUT_SESSION_PLACEHOLDER: Final = "{CHECKOUT_SESSION_ID}"
"""The processor puts the page's id here in the success address (Stripe's template)."""


@dataclass(frozen=True, slots=True)
class HttpsReturnUrls:
    """``<base>/c/<slug>/give/return/<reference>?session_id={CHECKOUT_SESSION_ID}`` and
    ``.../give/cancelled/<reference>``. I1 serves those pages and calls
    ``CheckoutService.complete_from_return``; the page's id in the address is only a hint
    (contract-gaps 15): the page completed is always the one stored with the gift or
    schedule."""

    base_url: str

    def __post_init__(self) -> None:
        if not self.base_url.startswith("https://") or self.base_url.endswith("/"):
            raise InvalidInput("the public base address is https:// with no trailing slash")
        if any(ch.isspace() or ch in "?#" for ch in self.base_url):
            raise InvalidInput("the public base address is a plain https:// address")

    def __call__(self, tenant: TenantRecord, reference: str) -> tuple[str, str]:
        page = f"{self.base_url}/c/{tenant.slug}/give"
        return (
            f"{page}/return/{reference}?session_id={CHECKOUT_SESSION_PLACEHOLDER}",
            f"{page}/cancelled/{reference}",
        )


_PAYMENT_TARGETS: dict[PaymentStatus, tuple[GiftStatus, AttemptStatus, GiftEventReason]] = {
    PaymentStatus.SUCCEEDED: (
        GiftStatus.SUCCEEDED,
        AttemptStatus.SUCCEEDED,
        GiftEventReason.PAYMENT_SUCCEEDED,
    ),
    PaymentStatus.PROCESSING: (
        GiftStatus.PROCESSING,
        AttemptStatus.PROCESSING,
        GiftEventReason.PROCESSOR_ACCEPTED,
    ),
    PaymentStatus.FAILED: (GiftStatus.FAILED, AttemptStatus.FAILED, GiftEventReason.PAYMENT_FAILED),
    PaymentStatus.CANCELED: (
        GiftStatus.FAILED,
        AttemptStatus.FAILED,
        GiftEventReason.PAYMENT_FAILED,
    ),
}
"""What a payment's state means for the gift and its checkout attempt. ``requires_action``
is absent: the giver is still on the processor's page, so nothing changes yet."""


@dataclass(frozen=True, slots=True)
class _Opened:
    """What the first transaction of ``start`` wrote, and the page to ask for."""

    bound: BoundProvider
    request: CheckoutRequest
    key: str
    gift_id: GiftId | None
    schedule_id: ScheduleId | None


@dataclass(frozen=True, slots=True)
class _Fetched:
    """What a sweep read from the processor before opening its transaction (R5)."""

    payment: PaymentState | None = None
    method: PaymentMethodState | None = None
    method_error: str | None = None


@dataclass(frozen=True, slots=True)
class _Returned:
    """What the return page's first transaction found still to be learned (R5)."""

    reference: str
    schedule: bool
    checkout_ref: str
    bound: BoundProvider
    wants_method: bool


@dataclass(frozen=True, slots=True)
class _Done:
    """A completion's result, and whether the steps after the money were refused."""

    completed: Completed
    troubled: bool = False


class _Binder:
    """Binds the church's processor account once, on first use (each bind writes an audit
    entry, ``provider.key_opened``)."""

    def __init__(self, bind: Callable[[], BoundProvider]) -> None:
        self._bind = bind
        self._bound: BoundProvider | None = None

    def __call__(self) -> BoundProvider:
        if self._bound is None:
            self._bound = self._bind()
        return self._bound


class CheckoutService:
    """P05's ``CheckoutApi``. Built once at start-up with the other packages' APIs and the
    pool (``start`` and ``expire_abandoned`` open their own transactions)."""

    def __init__(
        self,
        *,
        tenancy: TenancyApi,
        givers: GiversApi,
        ledger: LedgerApi,
        scheduler: SchedulerApi,
        reconcile: ReconcileApi,
        providers: ProviderFactory,
        enqueue_email: EnqueueEmail,
        vault: KeyVault,
        return_urls: ReturnUrls,
        reads: CheckoutReads,
        pool: Pool | None = None,
        transactions: TenantTransactions | None = None,
        stuck: StuckItemsApi = stuck_items,
    ) -> None:
        self._tenancy = tenancy
        self._givers = givers
        self._ledger = ledger
        self._scheduler = scheduler
        self._reconcile = reconcile
        self._providers = providers
        self._enqueue = enqueue_email
        self._vault = vault
        self._urls = return_urls
        self._reads = reads
        self._stuck = stuck
        if transactions is None and pool is not None:
            transactions = partial(tenant_tx, pool)
        self._transactions = transactions

    def _tx(self, tenant_id: TenantId) -> AbstractContextManager[Conn]:
        if self._transactions is None:
            raise ConfigError("checkout was built without the pool it needs to start or sweep")
        return self._transactions(tenant_id)

    # --- Before the giver leaves for the processor --------------------------------------

    def cover_fee_offer(self, conn: Conn, amount_cents: Cents, method_kind: MethodKind) -> Cents:
        """The extra shown in the "cover the fee" box for a gift of ``amount_cents`` by
        ``method_kind``: exactly what ``start`` will add (PLAN 4.3)."""
        settings = self._tenancy.get_settings(conn)
        return self._fee(conn, settings, amount_cents, method_kind)[1]

    def authorization_text(self, conn: Conn, request: GiftRequest, *, at: datetime) -> str | None:
        """The exact wording our page shows in the authorization box for ``request``
        (``None`` for a one-time gift, which has none: decision 37). Our page posts its
        SHA-256 back as ``GiftRequest.shown_text_sha256``; ``start`` refuses if its own
        rendering then differs (review checkout F5)."""
        settings = self._tenancy.get_settings(conn)
        plan = plan_gift(request, settings, local_date(at, settings.time_zone))
        if plan.recurring is None:
            return None
        fund = self._active_fund(conn, request)
        fee = self._fee_for_request(conn, settings, request)[1]
        return render_authorization(
            self._terms(conn, request, settings, plan.recurring, fund, fee, at)
        )

    # --- CheckoutApi: start ---------------------------------------------------------------

    def start(self, tenant_id: TenantId, request: GiftRequest, *, at: datetime) -> CheckoutRedirect:
        self._ensure_customer(tenant_id, request, at)
        with self._tx(tenant_id) as conn:
            opened = self._open(conn, tenant_id, request, at)
        try:
            redirect = _checked(
                opened.bound.provider.create_checkout(opened.request, idempotency_key=opened.key)
            )
        except GivingError:
            # No page reached the giver: cancel what the first transaction wrote, then say so.
            with self._tx(tenant_id) as conn:
                self._abandon(conn, tenant_id, opened.gift_id, opened.schedule_id, at)
            raise
        with self._tx(tenant_id) as conn:
            self._name_page(conn, tenant_id, opened, redirect.checkout_ref, at)
        return redirect

    def _ensure_customer(self, tenant_id: TenantId, request: GiftRequest, at: datetime) -> None:
        """Decision 5: the giver's one processor customer exists before any page. The request
        is checked first exactly as ``_open`` checks it (a refused request writes nothing and
        makes no customer); the customer is read under the giver's lock; if there is none it
        is made with no transaction open (R5), keyed by the giver, so two pages started at
        once get the same one, and stored under the lock unless another start stored one
        meanwhile (then that one stays: set once)."""
        with self._tx(tenant_id) as conn:
            self._checked_request(conn, request, at)
            bound = self._providers.provider_for(tenant_id, conn)
            found = self._givers.find_or_create_by_email(
                conn, email=request.email, name=request.name, vault=self._vault, at=at
            )
            if found.status is not GiverStatus.ACTIVE:
                raise InvalidInput("online giving is not available for this giver")
            self._reads.lock_customer(conn, tenant_id, found.id)
            if self._givers.get_giver(conn, found.id).processor_customer_ref is not None:
                return
        made = bound.provider.create_customer(
            reference=str(found.id), idempotency_key=customer_idempotency_key_for(found.id)
        )
        with self._tx(tenant_id) as conn:
            self._reads.lock_customer(conn, tenant_id, found.id)
            if self._givers.get_giver(conn, found.id).processor_customer_ref is None:
                self._givers.set_customer_ref(conn, found.id, made)

    def _checked_request(
        self, conn: Conn, request: GiftRequest, at: datetime
    ) -> tuple[
        TenantSettings,
        GiftPlan,
        FundRecord,
        FeeRate | None,
        Cents,
        AuthorizationTerms | None,
        str | None,
    ]:
        """Every check of a request that writes nothing: the gate, the plan, the fund, the
        fee, and for a repeating gift its wording and the hash of what was shown."""
        settings = self._tenancy.require_giving_enabled(conn)
        plan = plan_gift(request, settings, local_date(at, settings.time_zone))
        fund = self._active_fund(conn, request)
        rate, fee = self._fee_for_request(conn, settings, request)
        text: str | None = None
        terms: AuthorizationTerms | None = None
        if plan.recurring is not None:
            terms = self._terms(conn, request, settings, plan.recurring, fund, fee, at)
            text = render_authorization(terms)
            _check_shown(text, request.shown_text_sha256)
        return settings, plan, fund, rate, fee, terms, text

    def _open(self, conn: Conn, tenant_id: TenantId, request: GiftRequest, at: datetime) -> _Opened:
        settings, plan, fund, rate, fee, terms, text = self._checked_request(conn, request, at)
        tenant = self._tenancy.get_tenant(conn)
        bound = self._providers.provider_for(tenant_id, conn)
        found = self._givers.find_or_create_by_email(
            conn, email=request.email, name=request.name, vault=self._vault, at=at
        )
        if found.status is not GiverStatus.ACTIVE:
            raise InvalidInput("online giving is not available for this giver")
        # One processor customer per giver (decision 5): read it under the giver's lock.
        self._reads.lock_customer(conn, tenant_id, found.id)
        customer = self._givers.get_giver(conn, found.id).processor_customer_ref
        new_gift = NewGift(
            giver_id=found.id,
            fund_id=fund.id,
            provider_account_id=bound.account_id,
            amount_cents=request.amount_cents,
            fee_cover_cents=fee,
            fee_rate=rate,
            method_kind=request.method_kind,
        )
        if plan.recurring is None or terms is None or text is None:
            opened = self._open_payment(conn, tenant, settings, bound, new_gift, fund, customer, at)
            return self._claimed(conn, tenant_id, found.id, request, opened, at)
        schedule_id = self._scheduler.create_pending_schedule(
            conn,
            NewSchedule(
                giver_id=found.id,
                fund_id=fund.id,
                amount_cents=request.amount_cents,
                cadence=terms.cadence,
                start_date=terms.start_date,
                anchor_weekday=terms.anchor_weekday,
                anchor_day_1=terms.anchor_day_1,
                anchor_day_2=terms.anchor_day_2,
                fee_cover_cents=fee,
                fee_rate=rate,
                method_kind=plan.recurring.method_kind,
            ),
            at=at,
        )
        self._ledger.record_authorization(
            conn,
            found.id,
            kind=terms.kind,
            wording_version=WORDING_VERSIONS[terms.kind],
            text=text,
            schedule_id=schedule_id,
            payment_method_id=None,
            accepted_at=at,
            vault=self._vault,
        )
        if plan.recurring.first_gift_now:
            first = replace(new_gift, schedule_id=schedule_id, due_date=terms.start_date)
            opened = self._open_payment(conn, tenant, settings, bound, first, fund, customer, at)
            return self._claimed(conn, tenant_id, found.id, request, opened, at)
        schedule = self._schedule(conn, schedule_id)
        opened = _Opened(
            bound=bound,
            request=self._setup_request(tenant, settings, schedule, fund.name, customer),
            key=setup_idempotency_key_for(schedule_id),
            gift_id=None,
            schedule_id=schedule_id,
        )
        return self._claimed(conn, tenant_id, found.id, request, opened, at)

    def _claimed(
        self,
        conn: Conn,
        tenant_id: TenantId,
        giver_id: GiverId,
        request: GiftRequest,
        opened: _Opened,
        at: datetime,
    ) -> _Opened:
        """R3 F6: the gift (or repeating gift) is attached to the address's giver as
        unconfirmed, unless that giver was signed in when it was set up. Written in the same
        transaction as the gift, so no gift is ever attached without its claim."""
        del tenant_id  # the giver's church is the transaction's
        self._givers.record_claim(
            conn,
            giver_id,
            gift_id=None if opened.schedule_id is not None else opened.gift_id,
            schedule_id=opened.schedule_id,
            confirmed=request.signed_in_giver == giver_id,
            at=at,
        )
        return opened

    def _open_payment(
        self,
        conn: Conn,
        tenant: TenantRecord,
        settings: TenantSettings,
        bound: BoundProvider,
        new_gift: NewGift,
        fund: FundRecord,
        customer: str | None,
        at: datetime,
    ) -> _Opened:
        gift = self._ledger.create_gift(conn, new_gift, at=at)
        attempt = self._ledger.start_attempt(conn, gift.id, kind=AttemptKind.CHECKOUT, at=at)
        return _Opened(
            bound=bound,
            request=self._payment_request(tenant, settings, gift, attempt, fund.name, customer),
            key=attempt.idempotency_key,
            gift_id=gift.id,
            schedule_id=gift.schedule_id,
        )

    def _payment_request(
        self,
        tenant: TenantRecord,
        settings: TenantSettings,
        gift: GiftRecord,
        attempt: AttemptRecord,
        fund_name: str,
        customer: str | None,
    ) -> CheckoutRequest:
        """The page for ``attempt``, built only from stored rows, so a replay after a crash
        asks for the identical page with the same key."""
        success_url, cancel_url = self._urls(tenant, str(gift.id))
        kinds = (
            settings.features.method_kinds() if gift.method_kind is None else (gift.method_kind,)
        )
        return CheckoutRequest(
            mode=CheckoutMode.PAYMENT,
            amount_cents=gift.total_cents,
            method_kinds=kinds,
            reference=str(gift.id),
            attempt_reference=str(attempt.id),
            customer_ref=customer,
            success_url=success_url,
            cancel_url=cancel_url,
            description=page_description(fund_name),
            save_method=gift.schedule_id is not None,
            covers_fee=gift.fee_cover_cents > 0,
            expires_at=attempt.started_at + CHECKOUT_LIFETIME,
        )

    def _setup_request(
        self,
        tenant: TenantRecord,
        settings: TenantSettings,
        schedule: ScheduleRow,
        fund_name: str,
        customer: str | None,
    ) -> CheckoutRequest:
        success_url, cancel_url = self._urls(tenant, str(schedule.id))
        kinds = (
            settings.features.method_kinds()
            if schedule.method_kind is None
            else (schedule.method_kind,)
        )
        return CheckoutRequest(
            mode=CheckoutMode.SETUP,
            amount_cents=None,
            method_kinds=kinds,
            reference=str(schedule.id),
            attempt_reference=None,
            customer_ref=customer,
            success_url=success_url,
            cancel_url=cancel_url,
            description=page_description(fund_name),
            save_method=True,
            expires_at=schedule.created_at + CHECKOUT_LIFETIME,
        )

    def _name_page(
        self, conn: Conn, tenant_id: TenantId, opened: _Opened, checkout_ref: str, at: datetime
    ) -> None:
        reference = opened.request.reference
        if opened.request.mode is CheckoutMode.SETUP:
            self._scheduler.set_setup_checkout(
                conn,
                ScheduleId(parse_id(reference)),
                checkout_ref=checkout_ref,
                account_id=opened.bound.account_id,
                at=at,
            )
            return
        attempt_id = AttemptId(parse_id(opened.request.attempt_reference or ""))
        self._reads.lock_reference(conn, tenant_id, reference)
        self._name_gift_page(conn, GiftId(parse_id(reference)), attempt_id, checkout_ref, at)

    def _name_gift_page(
        self, conn: Conn, gift_id: GiftId, attempt_id: AttemptId, checkout_ref: str, at: datetime
    ) -> None:
        """Name the page on the gift and its attempt and move the gift to ``pending``
        (a gift already moved on, say cancelled by the giver meanwhile, keeps its status)."""
        gift = self._ledger.get_gift(conn, gift_id)
        self._ledger.set_checkout_ref(conn, gift_id, checkout_ref, at=at)
        if gift.status is GiftStatus.CREATED:
            self._ledger.move_gift(
                conn,
                gift_id,
                GiftStatus.PENDING,
                reason=GiftEventReason.CHECKOUT_OPENED,
                at=at,
                zone=self._tenancy.get_settings(conn).time_zone,
                attempt_id=attempt_id,
            )

    def _abandon(
        self,
        conn: Conn,
        tenant_id: TenantId,
        gift_id: GiftId | None,
        schedule_id: ScheduleId | None,
        at: datetime,
    ) -> None:
        """Cancel a start whose page the giver never received: the attempt ``expired``, the
        gift ``cancelled``, a schedule being set up cancelled. Nobody is emailed: the giver
        saw the refusal on our page."""
        if gift_id is not None:
            self._reads.lock_reference(conn, tenant_id, str(gift_id))
            gift = self._ledger.get_gift(conn, gift_id)
            attempt = self._ledger.latest_attempt(conn, gift_id, kind=AttemptKind.CHECKOUT)
            self._cancel_gift(conn, gift, attempt, at)
        if schedule_id is not None:
            schedule = self._reads.schedule(conn, schedule_id)
            if schedule is not None and schedule.status is ScheduleStatus.PENDING_SETUP:
                self._scheduler.cancel_schedule(conn, schedule_id, at=at)

    # --- CheckoutApi: complete ------------------------------------------------------------

    def complete_checkout(
        self,
        conn: Conn,
        result: CheckoutResult,
        *,
        at: datetime,
        read_ahead: CheckoutReadAhead | None = None,
    ) -> Completed:
        """Apply a ``CheckoutResult`` fetched from the processor. Safe to repeat, and safe
        when the return and the webhook arrive at once (they wait on one lock). With
        ``read_ahead`` (P07 reads the payment and method with no transaction open, R5)
        nothing is asked of the processor here; without it they are read inside ``conn``."""
        tenant_id = self._tenancy.get_tenant(conn).id
        fetched = (
            None
            if read_ahead is None
            else _Fetched(read_ahead.payment, read_ahead.method, read_ahead.method_error)
        )
        return self._complete(conn, tenant_id, result, at, fetched).completed

    def _complete(
        self,
        conn: Conn,
        tenant_id: TenantId,
        result: CheckoutResult,
        at: datetime,
        fetched: _Fetched | None,
    ) -> _Done:
        if result.mode is CheckoutMode.PAYMENT:
            return self._complete_payment(conn, tenant_id, result, at, fetched)
        return self._complete_setup(conn, tenant_id, result, at, fetched)

    def _complete_payment(
        self,
        conn: Conn,
        tenant_id: TenantId,
        result: CheckoutResult,
        at: datetime,
        fetched: _Fetched | None,
    ) -> _Done:
        gift_id = GiftId(parse_id(result.reference))
        self._reads.lock_reference(conn, tenant_id, str(gift_id))
        gift = self._ledger.get_gift(conn, gift_id)  # NotFound: the webhook tries again later

        def done(changed: bool, *, troubled: bool = False) -> _Done:
            return _Done(Completed(gift.id, gift.schedule_id, already=not changed), troubled)

        if result.status is CheckoutStatus.OPEN:
            return _Done(Completed(gift.id, gift.schedule_id, already=False))
        other_page = gift.checkout_ref is not None and gift.checkout_ref != result.checkout_ref
        attempt = self._ledger.latest_attempt(conn, gift.id, kind=AttemptKind.CHECKOUT)
        if result.status is CheckoutStatus.EXPIRED:
            # Another page of this gift closing unpaid changes nothing.
            return done(not other_page and self._expire_gift(conn, gift, attempt, at))
        if result.payment_ref is None:
            raise InvalidInput("a completed payment checkout names its payment")
        bind = _Binder(
            lambda: self._providers.provider_for_account(tenant_id, conn, gift.provider_account_id)
        )
        payment = fetched.payment if fetched is not None else None
        if payment is None:
            payment = bind().provider.fetch_payment(result.payment_ref)
        if not result.method_ready and payment.status is PaymentStatus.REQUIRES_ACTION:
            # A method not usable yet (decision 33): the payment waits on the giver. A page
            # whose payment failed reads "not ready" too; it follows the cancel-first rule
            # below (follow-ups note, item 3), and money its payment took after all is
            # recorded (R4), never refused on a page read before it was taken.
            raise InvalidInput(METHOD_NOT_READY)
        fits = _fits(gift, attempt, payment, result, other_page=other_page)
        if isinstance(fits, UnmatchedReason):
            return done(self._unmatched(conn, gift, payment, fits, at))
        changed = self._record_money(conn, gift, fits, payment, result, at)
        if payment.status not in TAKEN:
            return done(changed)
        if gift.schedule_id is None:
            return done(
                self._store_customer_quietly(conn, gift.giver_id, result.customer_ref) or changed
            )
        method_ref = result.payment_method_ref or payment.payment_method_ref
        more, troubled = self._start_schedule(
            conn, gift.schedule_id, result, method_ref, bind, fetched, first_gift_taken=True, at=at
        )
        return done(changed or more, troubled=troubled)

    def _record_money(
        self,
        conn: Conn,
        gift: GiftRecord,
        attempt: AttemptRecord,
        payment: PaymentState,
        result: CheckoutResult,
        at: datetime,
    ) -> bool:
        """Finish the attempt, move the gift and queue the receipt or failure notice (R4).
        Returns whether anything changed.

        **A failed payment is not final** at the processor (it can still be confirmed and take
        the money; lead decision after I1-ops). The callers that read the payment with no
        transaction open (the return page, the sweep, the webhook's read-ahead) cancel such a
        payment first and hand over its state afterwards, so the attempt is closed ``failed``
        only once that state is ``canceled`` (final, no money taken); money taken after all is
        recorded as such (R4). A payment still ``failed`` here could not be shown canceled (or
        was read inside this transaction, where the processor is never asked to cancel, R5):
        its attempt is **held** (``_hold``)."""
        target = _PAYMENT_TARGETS.get(payment.status)
        if target is None:
            return False  # requires_action: the giver is still on the processor's page
        gift_to, attempt_to, reason = target
        if gift_to is GiftStatus.FAILED and gift.status is not GiftStatus.PENDING:
            # A later failure of money already on its way is the scheduler's to handle
            # (decision 7: SchedulerApi.record_failure, called by P07), never a second rule here.
            return False
        if payment.status is PaymentStatus.FAILED:
            return self._hold(conn, gift, attempt, payment, at)
        kind = payment.method_kind or result.method_kind or gift.method_kind
        if kind is None:
            raise ProviderError("the processor did not say how the gift was paid")
        if payment.status is PaymentStatus.SUCCEEDED and payment.succeeded_at is None:
            raise ProviderError("the processor did not say when the money was taken")
        facts = PaymentFacts(
            payment_ref=payment.payment_ref,
            method_kind=kind,
            payment_created_at=payment.created_at,
            # The ledger reads succeeded_at only on a move to succeeded (decision 1); for a
            # payment still processing it is the payment's own time, never our clock.
            succeeded_at=payment.succeeded_at or payment.created_at,
            amount_cents=payment.amount_cents,
            funding=payment.funding if kind is MethodKind.CARD else None,
            card_brand=payment.card_brand if kind is MethodKind.CARD else None,
            fingerprint=payment.fingerprint,
        )
        failure = None
        if attempt_to is AttemptStatus.FAILED:
            failure = payment.failure_code or FailureCode.OTHER
        changed = False
        if (attempt.status, attempt_to) in ATTEMPT_TRANSITIONS:
            self._ledger.finish_attempt(
                conn,
                attempt.id,
                AttemptOutcome(
                    status=attempt_to,
                    payment_ref=payment.payment_ref,
                    failure_code=failure,
                    processor_code=payment.processor_code,
                ),
                at=at,
            )
            changed = True
        if gift.status is gift_to or not gift_transition_allowed(gift.status, gift_to):
            return changed
        self._ledger.move_gift(
            conn,
            gift.id,
            gift_to,
            reason=reason,
            at=at,
            zone=self._tenancy.get_settings(conn).time_zone,
            attempt_id=attempt.id,
            payment=facts,
        )
        if gift_to is GiftStatus.SUCCEEDED:
            self._email_giver(conn, gift, TemplateKind.GIFT_RECEIPT, {"gift_id": str(gift.id)}, at)
        elif failure is not None:
            self._tell_failed(conn, gift, attempt, failure, at)
        return True

    def _hold(
        self,
        conn: Conn,
        gift: GiftRecord,
        attempt: AttemptRecord,
        payment: PaymentState,
        at: datetime,
    ) -> bool:
        """A completed page whose payment failed and could not be shown canceled: it may still
        take the money. Its attempt is recorded ``requires_action`` carrying the payment (it
        blocks any new attempt, ledger M2, and follows that payment once more: taken, or
        canceled), the gift is failed and the giver told, and the officers are alerted and see
        it among the items set aside until the payment is final (R1, R3; migration 0005).
        Nothing retries it. Returns whether anything changed (a second look changes nothing)."""
        if (attempt.status, AttemptStatus.REQUIRES_ACTION) not in ATTEMPT_TRANSITIONS:
            return False
        code = payment.failure_code or FailureCode.OTHER
        self._ledger.finish_attempt(
            conn,
            attempt.id,
            AttemptOutcome(
                status=AttemptStatus.REQUIRES_ACTION,
                payment_ref=payment.payment_ref,
                failure_code=code,
                processor_code=payment.processor_code,
            ),
            at=at,
        )
        self._ledger.move_gift(
            conn,
            gift.id,
            GiftStatus.FAILED,
            reason=GiftEventReason.PAYMENT_FAILED,
            at=at,
            zone=self._tenancy.get_settings(conn).time_zone,
            attempt_id=attempt.id,
        )
        self._stuck.set_aside_now(
            conn,
            kind=StuckKind.HELD_ATTEMPT,
            subject_id=str(attempt.id),
            error_code=HELD_ATTEMPT_CODE,
            at=at,
        )
        self._alert(conn, AlertCode.ITEM_SET_ASIDE, str(attempt.id), at)
        self._tell_failed(conn, gift, attempt, code, at)
        return True

    def _tell_failed(
        self, conn: Conn, gift: GiftRecord, attempt: AttemptRecord, code: FailureCode, at: datetime
    ) -> None:
        params = {
            "gift_id": str(gift.id),
            "attempt_id": str(attempt.id),
            "failure_code": code.value,
        }
        self._email_giver(conn, gift, TemplateKind.GIFT_FAILED, params, at)

    def _email_giver(
        self, conn: Conn, gift: GiftRecord, kind: TemplateKind, params: dict[str, str], at: datetime
    ) -> None:
        giver = Recipient(kind=RecipientKind.GIVER, giver_id=gift.giver_id)
        self._email(conn, kind, giver, params, at)

    def _expire_gift(
        self, conn: Conn, gift: GiftRecord, attempt: AttemptRecord | None, at: datetime
    ) -> bool:
        """The gift's page closed unpaid: cancel the gift and a schedule still being set up.
        Returns whether anything changed."""
        changed = self._cancel_gift(conn, gift, attempt, at)
        if gift.schedule_id is not None:
            schedule = self._reads.schedule(conn, gift.schedule_id)
            if schedule is not None and schedule.status is ScheduleStatus.PENDING_SETUP:
                self._scheduler.cancel_schedule(conn, gift.schedule_id, at=at)
                self._tell_giver_cancelled(conn, schedule, at)
                changed = True
        return changed

    def _cancel_gift(
        self, conn: Conn, gift: GiftRecord, attempt: AttemptRecord | None, at: datetime
    ) -> bool:
        changed = False
        if attempt is not None and attempt.status is AttemptStatus.STARTED:
            self._ledger.finish_attempt(
                conn, attempt.id, AttemptOutcome(status=AttemptStatus.EXPIRED), at=at
            )
            changed = True
        # Only a gift that may still be cancelled: never one whose money is on its way.
        if gift_transition_allowed(gift.status, GiftStatus.CANCELLED):
            self._ledger.move_gift(
                conn,
                gift.id,
                GiftStatus.CANCELLED,
                reason=GiftEventReason.CHECKOUT_EXPIRED,
                at=at,
                zone=self._tenancy.get_settings(conn).time_zone,
                attempt_id=None if attempt is None else attempt.id,
            )
            changed = True
        return changed

    def _complete_setup(
        self,
        conn: Conn,
        tenant_id: TenantId,
        result: CheckoutResult,
        at: datetime,
        fetched: _Fetched | None,
    ) -> _Done:
        schedule_id = ScheduleId(parse_id(result.reference))
        self._reads.lock_reference(conn, tenant_id, str(schedule_id))
        schedule = self._reads.schedule(conn, schedule_id)
        if schedule is None or schedule.setup_provider_account_id is None:
            raise NotFound("no such schedule, or its set-up page is not named yet")
        if schedule.setup_checkout_ref != result.checkout_ref:
            log.warning("checkout: a page that is not schedule %s's names it", schedule_id)
            return _Done(Completed(None, schedule_id, already=True))
        if result.status is CheckoutStatus.OPEN:
            return _Done(Completed(None, schedule_id, already=False))
        pending = schedule.status is ScheduleStatus.PENDING_SETUP
        if result.status is CheckoutStatus.EXPIRED:
            if pending:
                self._scheduler.cancel_schedule(conn, schedule_id, at=at)
                self._tell_giver_cancelled(conn, schedule, at)
            return _Done(Completed(None, schedule_id, already=not pending))
        if not result.method_ready:
            raise InvalidInput(METHOD_NOT_READY)
        if result.payment_method_ref is None:
            raise InvalidInput("a completed set-up checkout names the saved method")
        account_id = schedule.setup_provider_account_id
        bind = _Binder(lambda: self._providers.provider_for_account(tenant_id, conn, account_id))
        if not pending:
            if schedule.status is ScheduleStatus.CANCELLED:
                # Finished after the schedule was stopped: keep nothing at the processor.
                self._detach_quietly(bind, result.payment_method_ref, schedule_id)
            return _Done(Completed(None, schedule_id, already=True))
        changed, troubled = self._start_schedule(
            conn,
            schedule_id,
            result,
            result.payment_method_ref,
            bind,
            fetched,
            first_gift_taken=False,
            at=at,
        )
        return _Done(Completed(None, schedule_id, already=not changed), troubled)

    def _start_schedule(
        self,
        conn: Conn,
        schedule_id: ScheduleId,
        result: CheckoutResult,
        method_ref: str | None,
        bind: _Binder,
        fetched: _Fetched | None,
        *,
        first_gift_taken: bool,
        at: datetime,
    ) -> tuple[bool, bool]:
        """After the money: store the customer, save the method, name it on the
        authorization and activate the schedule, **in a savepoint** (R4, review F1). A
        refusal rolls back only these steps, is logged by id, alerts the officers and
        leaves the schedule ``pending_setup``. Returns ``(changed, refused)``."""
        schedule = self._reads.schedule(conn, schedule_id)
        if schedule is None or schedule.status is not ScheduleStatus.PENDING_SETUP:
            return False, False
        try:
            with conn.transaction():
                self._store_customer(conn, schedule.giver_id, result.customer_ref)
                method = self._save_method(conn, schedule, result, method_ref, bind, fetched, at)
                self._finish_schedule(conn, schedule, method, first_gift_taken, at)
        except _FAILURES as exc:
            log.error(
                "checkout: schedule %s was not started (%s); it stays being set up",
                schedule_id,
                _code(exc),
            )
            self._alert(conn, AlertCode.SCHEDULE_NOT_STARTED, str(schedule_id), at)
            return False, True
        return True, False

    def _save_method(
        self,
        conn: Conn,
        schedule: ScheduleRow,
        result: CheckoutResult,
        method_ref: str | None,
        bind: _Binder,
        fetched: _Fetched | None,
        at: datetime,
    ) -> PaymentMethodRecord:
        if method_ref is None:
            raise InvalidInput("the processor named no saved method")
        if fetched is not None and fetched.method_error is not None:
            raise ProviderError("the processor did not return the saved method")
        state = fetched.method if fetched is not None else None
        if state is None:
            state = bind().provider.fetch_payment_method(method_ref)
        if state.payment_method_ref != method_ref:
            raise ProviderError("the processor returned another method")
        if state.kind is MethodKind.BANK and state.mandate_ref is None:
            # The mandate is on the checkout, not the method, with Stripe (contract-gaps 10).
            # VERIFY-WITH-STRIPE: 13
            state = replace(state, mandate_ref=result.mandate_ref)
        return self._givers.save_payment_method(
            conn, schedule.giver_id, state, vault=self._vault, at=at
        )

    def _finish_schedule(
        self,
        conn: Conn,
        schedule: ScheduleRow,
        method: PaymentMethodRecord,
        first_gift_taken: bool,
        at: datetime,
    ) -> None:
        """Name the method on the schedule's authorization and, once the method is usable,
        activate the schedule (decision D28 step 3; the scheduler queues its confirmation).
        Refuses (``Conflict``) a method the giver did not agree to."""
        if method.kind is not schedule.method_kind:
            raise Conflict("the saved method is not the kind the giver agreed to")
        authorization = self._reads.live_authorization(conn, schedule.id)
        if authorization is None:
            raise Conflict("the schedule has no live authorization")
        if authorization.payment_method_id is None:
            self._ledger.attach_authorization_method(conn, authorization.id, method.id)
        elif authorization.payment_method_id != method.id:
            raise Conflict("the schedule's authorization names another method")
        if method.status is not PaymentMethodStatus.ACTIVE:
            return  # not usable yet: expire_abandoned activates it once it is
        self._scheduler.activate_schedule(
            conn,
            schedule.id,
            payment_method_id=method.id,
            authorization_id=authorization.id,
            first_gift_taken=first_gift_taken,
            at=at,
        )

    # --- CheckoutApi: the giver came back to our page -------------------------------------

    def complete_from_return(
        self, tenant_id: TenantId, *, reference: str, checkout_ref: str | None, at: datetime
    ) -> ReturnOutcome:
        """The giver landed on our return page for ``reference`` (from the address, so
        untrusted). Nothing in the address is believed: the page completed is the one
        stored with the gift or schedule (``checkout_ref`` from the address is ignored), and
        its state is fetched from the processor. A gift or schedule that is already final,
        or settled, makes no processor call and opens no key (review checkout F6): a
        succeeded gift or a set-up schedule answers ``COMPLETED``, a cancelled or failed one
        ``NOTHING_TO_DO``.

        **R5.** Three steps: a short transaction reads the gift or schedule and binds its
        processor account (the key opened and audited there, committed); then, **with no
        transaction open**, the page, its payment and its saved method are fetched; then a
        new transaction takes the completion lock, looks again, and records the answer."""
        del checkout_ref  # a hint only (contract-gaps 15); never trusted
        try:
            ref_id = parse_id(reference)
        except InvalidInput:
            return ReturnOutcome.NOTHING_TO_DO
        with self._tx(tenant_id) as conn:
            looked = self._look_on_return(conn, tenant_id, ref_id)
        if isinstance(looked, ReturnOutcome):
            return looked
        result = looked.bound.provider.fetch_checkout(looked.checkout_ref)
        if result.reference != looked.reference or (
            looked.schedule and result.mode is not CheckoutMode.SETUP
        ):
            log.error("checkout: the page returned to names another reference (%s)", ref_id)
            return ReturnOutcome.NOT_FINISHED
        if result.status is CheckoutStatus.OPEN:
            return ReturnOutcome.NOT_FINISHED
        fetched = _gather(looked.bound, result, wants_method=looked.wants_method)
        with self._tx(tenant_id) as conn:
            return self._finish_return(conn, tenant_id, looked, result, fetched, at)

    def _look_on_return(
        self, conn: Conn, tenant_id: TenantId, ref_id: UUID
    ) -> ReturnOutcome | _Returned:
        """The first, short transaction of the return page: what it names, and (only if
        something is left to learn) its processor account, bound."""
        try:
            gift: GiftRecord | None = self._ledger.get_gift(conn, GiftId(ref_id))
        except NotFound:
            gift = None
        if gift is not None:
            outcome = _gift_outcome(gift.status)
            if outcome is not ReturnOutcome.NOT_FINISHED or gift.checkout_ref is None:
                return outcome
            bound = self._providers.provider_for_account(tenant_id, conn, gift.provider_account_id)
            return _Returned(
                reference=str(gift.id),
                schedule=False,
                checkout_ref=gift.checkout_ref,
                bound=bound,
                wants_method=gift.schedule_id is not None,
            )
        schedule = self._reads.schedule(conn, ScheduleId(ref_id))
        if schedule is None:
            return ReturnOutcome.NOTHING_TO_DO
        outcome = _schedule_outcome(schedule.status)
        account_id = schedule.setup_provider_account_id
        ref = schedule.setup_checkout_ref
        if outcome is not ReturnOutcome.NOT_FINISHED or ref is None or account_id is None:
            return outcome
        return _Returned(
            reference=str(schedule.id),
            schedule=True,
            checkout_ref=ref,
            bound=self._providers.provider_for_account(tenant_id, conn, account_id),
            wants_method=True,
        )

    def _finish_return(
        self,
        conn: Conn,
        tenant_id: TenantId,
        looked: _Returned,
        result: CheckoutResult,
        fetched: _Fetched,
        at: datetime,
    ) -> ReturnOutcome:
        """The last transaction of the return page: complete with what was fetched (safe to
        repeat: a gift the webhook finished meanwhile is left as it is). A set-up is looked at
        again under the completion lock first: one cancelled meanwhile is left alone, so its
        saved method is never detached (a processor call) inside this transaction (R5)."""
        if looked.schedule:
            schedule_id = ScheduleId(parse_id(looked.reference))
            self._reads.lock_reference(conn, tenant_id, looked.reference)
            if self._schedule(conn, schedule_id).status is ScheduleStatus.PENDING_SETUP:
                self._complete(conn, tenant_id, result, at, fetched)
            return _schedule_outcome(self._schedule(conn, schedule_id).status)
        self._complete(conn, tenant_id, result, at, fetched)
        return _gift_outcome(self._ledger.get_gift(conn, GiftId(parse_id(looked.reference))).status)

    # --- CheckoutApi: the sweep -------------------------------------------------------------

    def expire_abandoned(self, tenant_id: TenantId, *, at: datetime) -> int:
        """Settle every page that should have closed by ``at``; returns how many gifts and
        schedules it cancelled. Each item in its own transactions (module docstring)."""
        cutoff = at - CHECKOUT_LIFETIME
        with self._tx(tenant_id) as conn:
            gifts = self._reads.open_checkouts(conn, started_before=cutoff)
            setups = self._reads.pending_setups(conn, created_before=cutoff)
            ready = [r.schedule_id for r in self._reads.ready_schedules(conn)]
        cancelled = 0
        for gift_id in gifts:
            cancelled += self._isolated(
                tenant_id, str(gift_id), partial(self._sweep_gift, tenant_id, gift_id, at), at
            )
        for schedule_id in setups:
            cancelled += self._isolated(
                tenant_id,
                str(schedule_id),
                partial(self._sweep_setup, tenant_id, schedule_id, at),
                at,
            )
        for schedule_id in ready:
            self._isolated(
                tenant_id,
                str(schedule_id),
                partial(self._sweep_ready, tenant_id, schedule_id, at),
                at,
            )
        return cancelled

    def _isolated(
        self,
        tenant_id: TenantId,
        subject: str,
        work: Callable[[], tuple[int, bool]],
        at: datetime,
    ) -> int:
        """Run one item of the sweep; a failure is counted, not raised (R2)."""
        try:
            cancelled, troubled = work()
        except _FAILURES as exc:
            self._count_failure(tenant_id, subject, _code(exc), at)
            return 0
        if troubled:
            self._count_failure(tenant_id, subject, "after_money_refused", at)
        else:
            with self._tx(tenant_id) as conn:
                self._stuck.resolve(conn, kind=StuckKind.CHECKOUT_EXPIRY, subject_id=subject, at=at)
        return cancelled

    def _count_failure(self, tenant_id: TenantId, subject: str, code: str, at: datetime) -> None:
        log.warning("checkout: sweeping %s failed (%s)", subject, code)
        with self._tx(tenant_id) as conn:
            state = self._stuck.record_failure(
                conn, kind=StuckKind.CHECKOUT_EXPIRY, subject_id=subject, error_code=code, at=at
            )
            if state.newly_set_aside:
                self._alert(conn, AlertCode.ITEM_SET_ASIDE, subject, at)

    def _sweep_gift(self, tenant_id: TenantId, gift_id: GiftId, at: datetime) -> tuple[int, bool]:
        with self._tx(tenant_id) as conn:
            gift = self._ledger.get_gift(conn, gift_id)
            attempt = self._ledger.latest_attempt(conn, gift_id, kind=AttemptKind.CHECKOUT)
            if attempt is None or attempt.status is not AttemptStatus.STARTED:
                return 0, False  # settled since the list was read
            bound = self._providers.provider_for_account(tenant_id, conn, gift.provider_account_id)
            replay = None
            if gift.checkout_ref is None:
                replay = self._replay_payment(conn, tenant_id, gift, attempt)
        checkout_ref = gift.checkout_ref
        if replay is not None:
            checkout_ref = _replayed(bound, replay, attempt.idempotency_key)
        if checkout_ref is None:
            with self._tx(tenant_id) as conn:
                self._abandon(conn, tenant_id, gift_id, gift.schedule_id, at)
            return 1, False
        result = bound.provider.fetch_checkout(checkout_ref)
        if result.reference != str(gift.id):
            raise Conflict("the processor's page names another reference")
        fetched = _gather(bound, result, wants_method=gift.schedule_id is not None)
        with self._tx(tenant_id) as conn:
            if replay is not None:
                self._reads.lock_reference(conn, tenant_id, str(gift_id))
                self._name_gift_page(conn, gift_id, attempt.id, checkout_ref, at)
            done = self._complete(conn, tenant_id, result, at, fetched)
        expired = result.status is CheckoutStatus.EXPIRED and not done.completed.already
        return int(expired), done.troubled

    def _replay_payment(
        self, conn: Conn, tenant_id: TenantId, gift: GiftRecord, attempt: AttemptRecord
    ) -> CheckoutRequest:
        settings = self._tenancy.get_settings(conn)
        customer = self._givers.get_giver(conn, gift.giver_id).processor_customer_ref
        return self._payment_request(
            self._tenancy.get_tenant(conn),
            settings,
            gift,
            attempt,
            self._fund(conn, gift.fund_id).name,
            customer,
        )

    def _sweep_setup(
        self, tenant_id: TenantId, schedule_id: ScheduleId, at: datetime
    ) -> tuple[int, bool]:
        with self._tx(tenant_id) as conn:
            schedule = self._schedule(conn, schedule_id)
            if schedule.status is not ScheduleStatus.PENDING_SETUP:
                return 0, False
            account_id = schedule.setup_provider_account_id
            replay = None
            if schedule.setup_checkout_ref is None or account_id is None:
                bound = self._providers.provider_for(tenant_id, conn)
                replay = self._setup_request(
                    self._tenancy.get_tenant(conn),
                    self._tenancy.get_settings(conn),
                    schedule,
                    self._fund(conn, schedule.fund_id).name,
                    self._givers.get_giver(conn, schedule.giver_id).processor_customer_ref,
                )
            else:
                bound = self._providers.provider_for_account(tenant_id, conn, account_id)
        checkout_ref = schedule.setup_checkout_ref
        if replay is not None:
            checkout_ref = _replayed(bound, replay, setup_idempotency_key_for(schedule_id))
        if checkout_ref is None:
            with self._tx(tenant_id) as conn:
                self._abandon(conn, tenant_id, None, schedule_id, at)
            return 1, False
        result = bound.provider.fetch_checkout(checkout_ref)
        if result.reference != str(schedule_id) or result.mode is not CheckoutMode.SETUP:
            raise Conflict("the processor's page names another reference")
        fetched = _gather(bound, result, wants_method=True)
        with self._tx(tenant_id) as conn:
            if replay is not None:
                self._scheduler.set_setup_checkout(
                    conn, schedule_id, checkout_ref=checkout_ref, account_id=bound.account_id, at=at
                )
            done = self._complete(conn, tenant_id, result, at, fetched)
        expired = result.status is CheckoutStatus.EXPIRED and not done.completed.already
        return int(expired), done.troubled

    def _sweep_ready(
        self, tenant_id: TenantId, schedule_id: ScheduleId, at: datetime
    ) -> tuple[int, bool]:
        with self._tx(tenant_id) as conn:
            self._reads.lock_reference(conn, tenant_id, str(schedule_id))
            schedule = self._schedule(conn, schedule_id)
            authorization = self._reads.live_authorization(conn, schedule_id)
            if (
                schedule.status is not ScheduleStatus.PENDING_SETUP
                or authorization is None
                or authorization.payment_method_id is None
            ):
                return 0, False
            method = self._givers.get_payment_method(conn, authorization.payment_method_id)
            taken = self._reads.first_gift(conn, schedule_id) is not None
            self._finish_schedule(conn, schedule, method, taken, at)
        return 0, False

    # --- CheckoutApi: a change to a schedule ------------------------------------------------

    def authorization_text_for_change(
        self, conn: Conn, schedule_id: ScheduleId, change: ScheduleChange, *, at: datetime
    ) -> str:
        """The wording shown for ``change`` (contract-gaps 23). ``change.authorization_id``
        is not read: the authorization does not exist yet."""
        return self._change_terms(conn, schedule_id, change, at)[0]

    def record_change_authorization(
        self,
        conn: Conn,
        schedule_id: ScheduleId,
        change: ScheduleChange,
        *,
        shown_text_sha256: bytes,
        at: datetime,
    ) -> AuthorizationId:
        text, schedule, kind = self._change_terms(conn, schedule_id, change, at)
        _check_shown(text, shown_text_sha256)
        auth_kind = authorization_kind(kind)
        return self._ledger.record_authorization(
            conn,
            schedule.giver_id,
            kind=auth_kind,
            wording_version=CHANGE_WORDING_VERSIONS[auth_kind],
            text=text,
            schedule_id=schedule.id,
            payment_method_id=change.payment_method_id,
            accepted_at=at,
            vault=self._vault,
        )

    def _change_terms(
        self, conn: Conn, schedule_id: ScheduleId, change: ScheduleChange, at: datetime
    ) -> tuple[str, ScheduleRow, MethodKind]:
        settings = self._tenancy.get_settings(conn)
        today = local_date(at, settings.time_zone)
        schedule = self._schedule(conn, schedule_id)
        if schedule.status not in {
            ScheduleStatus.ACTIVE,
            ScheduleStatus.PAUSED,
            ScheduleStatus.BLOCKED,
        }:
            raise Conflict("only a set-up, uncancelled schedule can be changed")
        method = self._givers.get_payment_method(conn, change.payment_method_id)
        if method.giver_id != schedule.giver_id or method.status is not PaymentMethodStatus.ACTIVE:
            raise Conflict("that payment method cannot be used for this gift")
        kind = method.kind
        if change.method_kind not in {None, kind} or kind not in settings.features.method_kinds():
            raise InvalidInput("the church does not offer that way to give")
        if not settings.limits.allows(change.amount_cents):
            raise InvalidInput("the amount is outside the church's limits")
        fee = NO_CENTS
        if change.fee_cover_cents or change.fee_rate is not None:
            rate, fee = self._fee(conn, settings, change.amount_cents, kind)
            if not settings.features.cover_fee or (change.fee_cover_cents, change.fee_rate) != (
                fee,
                rate,
            ):
                raise InvalidInput("the covered fee is not the one worked out today")
        if change.cadence is None:
            cadence, start = schedule.cadence, schedule.next_due_date or schedule.start_date
            anchors = (schedule.anchor_weekday, schedule.anchor_day_1, schedule.anchor_day_2)
        else:
            cadence = change.cadence
            if (
                change.start_date is None
                or not today <= change.start_date <= today + MAX_START_AHEAD
            ):
                raise InvalidInput("new dates need a start date from today, within a year")
            start = change.start_date
            anchors = (change.anchor_weekday, change.anchor_day_1, change.anchor_day_2)
            if not _anchors_fit(cadence, start, anchors):
                raise InvalidInput("the new dates are not the days the start date gives")
            if cadence not in settings.features.cadences:
                raise InvalidInput("the church does not offer that repeating gift")
        terms = AuthorizationTerms(
            kind=authorization_kind(kind),
            giver_name=None,
            church_name=self._church_name(conn, settings),
            church_phone=(settings.profile.phone or "the church office").strip(),
            fund_name=self._fund(conn, schedule.fund_id).name,
            amount_cents=change.amount_cents,
            fee_cover_cents=fee,
            cadence=cadence,
            start_date=start,
            anchor_weekday=anchors[0],
            anchor_day_1=anchors[1],
            anchor_day_2=anchors[2],
            accepted_on=today,
        )
        return render_authorization(terms), schedule, kind

    # --- Small pieces -----------------------------------------------------------------------

    def _active_fund(self, conn: Conn, request: GiftRequest) -> FundRecord:
        for fund in self._ledger.list_funds(conn):
            if fund.id == request.fund_id and fund.status is FundStatus.ACTIVE:
                return fund
        raise InvalidInput("that fund is not open for gifts")

    def _fund(self, conn: Conn, fund_id: object) -> FundRecord:
        for fund in self._ledger.list_funds(conn, include_archived=True):
            if fund.id == fund_id:
                return fund
        raise NotFound("no such fund")

    def _schedule(self, conn: Conn, schedule_id: ScheduleId) -> ScheduleRow:
        schedule = self._reads.schedule(conn, schedule_id)
        if schedule is None:
            raise NotFound("no such schedule")
        return schedule

    def _fee(
        self, conn: Conn, settings: TenantSettings, amount: Cents, method: MethodKind
    ) -> tuple[FeeRate, Cents]:
        rate = fee_rate_for(method, None, settings.fee_rates, self._reconcile.get_rate_check(conn))
        return rate, fee_cover_cents(amount, rate)

    def _fee_for_request(
        self, conn: Conn, settings: TenantSettings, request: GiftRequest
    ) -> tuple[FeeRate | None, Cents]:
        if not request.cover_fee or request.method_kind is None:
            return None, NO_CENTS
        rate, fee = self._fee(conn, settings, request.amount_cents, request.method_kind)
        if fee > request.amount_cents:
            raise InvalidInput("the covered fee cannot be more than the gift")
        return rate, fee

    def _church_name(self, conn: Conn, settings: TenantSettings) -> str:
        name = settings.profile.legal_name or self._tenancy.get_tenant(conn).display_name
        return name.strip()

    def _terms(
        self,
        conn: Conn,
        request: GiftRequest,
        settings: TenantSettings,
        recurring: RecurringPlan,
        fund: FundRecord,
        fee: Cents,
        at: datetime,
    ) -> AuthorizationTerms:
        anchors = recurring.anchors
        return AuthorizationTerms(
            kind=authorization_kind(recurring.method_kind),
            giver_name=request.name,
            church_name=self._church_name(conn, settings),
            church_phone=(settings.profile.phone or "the church office").strip(),
            fund_name=fund.name,
            amount_cents=request.amount_cents,
            fee_cover_cents=fee,
            cadence=recurring.cadence,
            start_date=recurring.start_date,
            anchor_weekday=anchors.weekday,
            anchor_day_1=anchors.day_1,
            anchor_day_2=anchors.day_2,
            accepted_on=local_date(at, settings.time_zone),
        )

    def _store_customer(self, conn: Conn, giver_id: GiverId, customer_ref: str | None) -> None:
        if customer_ref is not None:
            self._givers.set_customer_ref(conn, giver_id, customer_ref)

    def _store_customer_quietly(
        self, conn: Conn, giver_id: GiverId, customer_ref: str | None
    ) -> bool:
        """A one-time gift's customer: kept if the giver has none yet. A giver who already
        has another (two first pages at once) keeps theirs; the gift is recorded either way."""
        if customer_ref is None:
            return False
        if self._givers.get_giver(conn, giver_id).processor_customer_ref is not None:
            return False
        try:
            with conn.transaction():
                self._givers.set_customer_ref(conn, giver_id, customer_ref)
        except _FAILURES as exc:
            log.warning("checkout: giver %s's customer was not stored (%s)", giver_id, _code(exc))
            return False
        return True

    def _unmatched(
        self,
        conn: Conn,
        gift: GiftRecord,
        payment: PaymentState,
        reason: UnmatchedReason,
        at: datetime,
    ) -> bool:
        """Record a payment that cannot be the gift's, **once it has succeeded** (a payment
        still processing is not money yet; P07 records it if it succeeds), and alert the
        officers with the unmatched payment's id as the subject. Returns whether it was new."""
        if payment.status is not PaymentStatus.SUCCEEDED:
            log.warning("checkout: a payment for gift %s does not fit it (not taken)", gift.id)
            return False
        unmatched_id = self._ledger.record_unmatched_payment(
            conn,
            provider_account_id=gift.provider_account_id,
            payment_ref=payment.payment_ref,
            amount_cents=payment.amount_cents,
            claimed_gift_id=gift.id,
            reason=reason,
            at=at,
        )
        log.warning("checkout: a payment for gift %s was recorded as unmatched", gift.id)
        if unmatched_id is None:
            return False
        self._alert(conn, AlertCode.UNMATCHED_PAYMENT, str(unmatched_id), at)
        self._hold_gift(conn, gift.id, at)
        return True

    def _hold_gift(self, conn: Conn, gift_id: GiftId, at: datetime) -> None:
        """Fix-round-3 item 1 (R3): the gift this money names is never tried again (the
        ledger and the database refuse a new attempt); one that could still have been tried
        is set aside for a person at once and the officers told."""
        gift = self._ledger.get_gift(conn, gift_id)
        if gift.status in {GiftStatus.SUCCEEDED, GiftStatus.CANCELLED}:
            return
        if self._stuck.set_aside_now(
            conn, kind=StuckKind.MONEY_HELD, subject_id=str(gift_id),
            error_code=MONEY_HELD_CODE, at=at,
        ):  # fmt: skip
            self._alert(conn, AlertCode.MONEY_HELD, str(gift_id), at)

    def _alert(self, conn: Conn, code: AlertCode, subject_id: str, at: datetime) -> None:
        day = local_date(at, self._tenancy.get_settings(conn).time_zone)
        self._email(
            conn,
            TemplateKind.OFFICER_ALERT,
            Recipient(kind=RecipientKind.OFFICERS),
            {"alert": code.value, "subject_id": subject_id, "day": day.isoformat()},
            at,
        )

    def _tell_giver_cancelled(self, conn: Conn, schedule: ScheduleRow, at: datetime) -> None:
        """A set-up the giver began on the processor's page and never finished (review F8)."""
        self._email(
            conn,
            TemplateKind.SCHEDULE_CANCELLED,
            Recipient(kind=RecipientKind.GIVER, giver_id=schedule.giver_id),
            {"schedule_id": str(schedule.id)},
            at,
        )

    def _email(
        self,
        conn: Conn,
        kind: TemplateKind,
        recipient: Recipient,
        params: dict[str, str],
        at: datetime,
    ) -> None:
        self._enqueue(conn, kind=kind, recipient=recipient, params=params, vault=self._vault, at=at)

    @staticmethod
    def _detach_quietly(bind: _Binder, method_ref: str, schedule_id: ScheduleId) -> None:
        try:
            bind().provider.detach_payment_method(method_ref)
        except ProviderError:
            log.warning("checkout: could not detach the method of schedule %s", schedule_id)


def _fits(
    gift: GiftRecord,
    attempt: AttemptRecord | None,
    payment: PaymentState,
    result: CheckoutResult,
    *,
    other_page: bool,
) -> UnmatchedReason | AttemptRecord:
    """Why ``payment`` cannot be this gift's, or, if it can, the attempt it belongs to (the
    one rule of ``LedgerApi.record_unmatched_payment``)."""
    recorded = gift.payment_ref or (None if attempt is None else attempt.payment_ref)
    if other_page or (recorded is not None and recorded != payment.payment_ref):
        return UnmatchedReason.DUPLICATE_PAYMENT
    if (
        payment.reference != str(gift.id)
        or attempt is None
        or payment.attempt_reference != str(attempt.id)
    ):
        return UnmatchedReason.UNKNOWN_REFERENCE
    if gift.status is GiftStatus.CANCELLED:
        return UnmatchedReason.GIFT_CANCELLED
    kind = payment.method_kind or result.method_kind
    if gift.method_kind is not None and kind is not None and kind is not gift.method_kind:
        return UnmatchedReason.METHOD_KIND_DIFFERS
    if payment.amount_cents != gift.total_cents:
        return UnmatchedReason.AMOUNT_DIFFERS
    return attempt


def _gather(bound: BoundProvider, result: CheckoutResult, *, wants_method: bool) -> _Fetched:
    """Read the payment and the saved method before a transaction opens (R5). A method that
    cannot be read is noted, not raised: the money is recorded whatever the method does."""
    if result.status is not CheckoutStatus.COMPLETE:
        return _Fetched()
    payment = None
    if result.payment_ref is not None:
        payment = _final_unless_held(bound, bound.provider.fetch_payment(result.payment_ref))
    method_ref = result.payment_method_ref or (
        None if payment is None else payment.payment_method_ref
    )
    if not wants_method or method_ref is None:
        return _Fetched(payment=payment)
    try:
        method = bound.provider.fetch_payment_method(method_ref)
    except ProviderError as exc:
        return _Fetched(payment=payment, method_error=_code(exc))
    return _Fetched(payment=payment, method=method)


def _final_unless_held(bound: BoundProvider, payment: PaymentState) -> PaymentState:
    """A completed page's payment that reads ``failed`` is not final (it can still be
    confirmed and take the money): cancel it at the processor, with no transaction open
    (R5), and return its state afterwards: ``canceled`` (the failure may close the attempt),
    or the money taken after all (recorded, R4). If the cancel is not confirmed the payment is
    returned still ``failed`` and its attempt is held (``CheckoutService._hold``; R3)."""
    if payment.status is not PaymentStatus.FAILED:
        return payment
    try:
        return bound.provider.cancel_payment(payment.payment_ref)
    except ProviderError:
        log.warning("checkout: payment of a completed page not shown canceled; held")
        return payment


def _replayed(bound: BoundProvider, request: CheckoutRequest, key: str) -> str | None:
    """Ask again for the page a crashed start asked for, with the same key and request: the
    processor answers with the same page (its idempotency). ``None`` if it refuses: then no
    page ever reached the giver (``start`` had not returned), so the start is abandoned."""
    # VERIFY-WITH-STRIPE: 5 (the same key and parameters return the first session)
    try:
        return _checked(bound.provider.create_checkout(request, idempotency_key=key)).checkout_ref
    except ProviderError:
        return None


def _gift_outcome(status: GiftStatus) -> ReturnOutcome:
    if status in {GiftStatus.SUCCEEDED, GiftStatus.PROCESSING}:
        return ReturnOutcome.COMPLETED
    if status in {GiftStatus.CANCELLED, GiftStatus.FAILED}:
        return ReturnOutcome.NOTHING_TO_DO
    return ReturnOutcome.NOT_FINISHED


def _schedule_outcome(status: ScheduleStatus) -> ReturnOutcome:
    if status is ScheduleStatus.PENDING_SETUP:
        return ReturnOutcome.NOT_FINISHED
    if status is ScheduleStatus.CANCELLED:
        return ReturnOutcome.NOTHING_TO_DO
    return ReturnOutcome.COMPLETED


def _anchors_fit(
    cadence: Cadence, start: date, anchors: tuple[int | None, int | None, int | None]
) -> bool:
    """Whether new days fit a start date (a giver's change of days). The days the start date
    gives (``schedule_anchors``) always fit; a day of the month past a short month's end also
    fits a start on that month's last day (the 31st, starting on 28 February; the 16th and
    31st, likewise), as the scheduler's calendar counts it (fix-round-3 item 2)."""
    rule = schedule_anchors(cadence, start)
    if anchors == (rule.weekday, rule.day_1, rule.day_2):
        return True
    weekday, day_1, day_2 = anchors
    if weekday is not None or day_1 is None:
        return False
    if cadence is Cadence.MONTHLY and day_2 is None:
        late = day_1
    elif cadence is Cadence.SEMIMONTHLY and day_2 == day_1 + 15:
        late = day_2
    else:
        return False
    last = monthrange(start.year, start.month)[1]
    return start.day == last < late <= 31


def _check_shown(text: str, shown_text_sha256: bytes | None) -> None:
    if shown_text_sha256 != hashlib.sha256(text.encode("utf-8")).digest():
        raise Conflict(REVIEW_AGAIN)


def _code(exc: BaseException) -> str:
    """An exception's class name as a code (``ProviderError`` -> ``provider_error``)."""
    return re.sub(r"(?<!^)(?=[A-Z])", "_", type(exc).__name__).lower()


def _checked(redirect: CheckoutRedirect) -> CheckoutRedirect:
    """Never send a giver to anything but an https page (the processor's own)."""
    if not redirect.url.startswith("https://") or not redirect.checkout_ref:
        raise ProviderError("the processor returned an unusable checkout page")
    return redirect


def _conforms(service: CheckoutService) -> CheckoutApi:
    """Checked by mypy: ``CheckoutService`` implements ``CheckoutApi``."""
    return service
