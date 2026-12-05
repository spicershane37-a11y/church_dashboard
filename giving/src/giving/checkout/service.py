# SPDX-License-Identifier: AGPL-3.0-or-later
"""``CheckoutService``: starting and completing gifts on the processor's hosted page (P05).

Implements ``contracts.checkout.CheckoutApi``. It writes no table itself: it calls the
owners (tenancy, givers, ledger, scheduler, notify) in the caller's ``tenant_tx``.

**Start.** Check on the server (switches, limits, features, the fund), work out a covered
fee with ``fee_rate_for`` only, find or create the giver, then:

* one-time gift: the gift, its checkout attempt, the hosted page (payment mode), the
  page's reference on the gift, and the gift moved to ``pending``;
* repeating gift (decision D28): the ``pending_setup`` schedule, the authorization the giver
  accepted (the exact text of ``render_authorization``, recorded when they pressed Start My
  Gift, with no method yet), then either the first gift (``due_date = start_date``) and a
  payment-mode page that saves the method, or, for a later start, a set-up-mode page.

**Complete** (one path for the return and the webhook, whichever comes first; ``complete_
checkout``). Only a ``CheckoutResult`` and ``PaymentState`` **fetched from the processor**
are acted on; a second call finds the work done and changes nothing. A payment that cannot
be the gift's (a second payment, another amount, another gift's reference) is recorded with
``record_unmatched_payment`` and the officers are alerted; it never changes the gift.

**Expire.** ``expire_abandoned`` asks the processor about each page that should have closed
and applies the answer (expired, or completed after all), cancels set-up-only schedules
whose giver never finished, and activates schedules whose bank account has since been
verified.

Logging names ids only: never a name, an email, an amount tied to a person, or a key.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Protocol

from giving.checkout.rules import (
    CHECKOUT_LIFETIME,
    SETUP_ABANDONED_AFTER,
    GiftPlan,
    RecurringPlan,
    authorization_kind,
    page_description,
    plan_gift,
)
from giving.checkout.wording import WORDING_VERSIONS, AuthorizationTerms, render_authorization
from giving.contracts.checkout import Completed
from giving.contracts.email import AlertCode, Recipient, RecipientKind, TemplateKind
from giving.contracts.ledger import (
    ATTEMPT_TRANSITIONS,
    NO_CENTS,
    AttemptKind,
    AttemptOutcome,
    AttemptStatus,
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
    ProviderEvent,
    ProviderObjectKind,
    setup_idempotency_key_for,
)
from giving.contracts.reasons import GiftEventReason, UnmatchedReason
from giving.contracts.scheduler import NewSchedule
from giving.contracts.settings import fee_cover_cents, fee_rate_for
from giving.contracts.states import ProviderMode
from giving.core.clock import local_date
from giving.core.errors import Conflict, InvalidInput, NotFound
from giving.core.ids import GiftId, ScheduleId, parse_id
from giving.core.money import Cents

if TYPE_CHECKING:
    from giving.checkout.repository import AttemptRow, CheckoutReads, ScheduleRow
    from giving.contracts.checkout import GiftRequest
    from giving.contracts.email import EnqueueEmail
    from giving.contracts.givers import GiverRecord, GiversApi, PaymentMethodRecord
    from giving.contracts.ledger import FundRecord, GiftRecord, LedgerApi
    from giving.contracts.provider import (
        BoundProvider,
        CheckoutRedirect,
        CheckoutResult,
        PaymentMethodState,
        PaymentState,
        ProviderFactory,
    )
    from giving.contracts.reconcile import ReconcileApi
    from giving.contracts.scheduler import SchedulerApi
    from giving.contracts.settings import FeeRate
    from giving.contracts.tenancy import TenancyApi, TenantRecord, TenantSettings
    from giving.contracts.vault import KeyVault
    from giving.core.ids import GiverId, TenantId
    from giving.db.pool import Conn

log = logging.getLogger(__name__)


class ReturnUrls(Protocol):
    """Where the hosted page sends the giver back: ``(success_url, cancel_url)`` for one
    checkout ``reference`` (a gift or schedule id) of church ``tenant``. Both https. The
    giver's return is only a nudge to look: completion always fetches from the processor."""

    def __call__(self, tenant: TenantRecord, reference: str) -> tuple[str, str]: ...


@dataclass(frozen=True, slots=True)
class HttpsReturnUrls:
    """``<base>/c/<slug>/give/return/<reference>`` and ``.../give/cancelled/<reference>``.
    I1 serves those pages and calls ``CheckoutService.complete_from_return``."""

    base_url: str

    def __post_init__(self) -> None:
        if not self.base_url.startswith("https://") or self.base_url.endswith("/"):
            raise InvalidInput("the public base address is https:// with no trailing slash")
        if any(ch.isspace() or ch in "?#" for ch in self.base_url):
            raise InvalidInput("the public base address is a plain https:// address")

    def __call__(self, tenant: TenantRecord, reference: str) -> tuple[str, str]:
        page = f"{self.base_url}/c/{tenant.slug}/give"
        return f"{page}/return/{reference}", f"{page}/cancelled/{reference}"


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


# FIX-PHASE(checkout): start(tenant_id, ...) in two transactions and expire_abandoned(tenant_id,
#   ...) per row (CheckoutApi); implement authorization_text_for_change,
#   record_change_authorization; complete_from_return returns ReturnOutcome.
class CheckoutService:
    """P05's ``CheckoutApi``. Built once at start-up with the other packages' APIs."""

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

    # --- Before the giver leaves for the processor --------------------------------------

    def cover_fee_offer(self, conn: Conn, amount_cents: Cents, method_kind: MethodKind) -> Cents:
        """The extra shown in the "cover the fee" box for a gift of ``amount_cents`` by
        ``method_kind``: exactly what ``start`` will add (PLAN 4.3)."""
        settings = self._tenancy.get_settings(conn)
        return self._fee(conn, settings, amount_cents, method_kind)[1]

    def authorization_text(self, conn: Conn, request: GiftRequest, *, at: datetime) -> str | None:
        """The exact wording our page shows in the authorization box for ``request``
        (``None`` for a one-time gift, which has none). ``start`` records this same text,
        byte for byte, when the giver presses Start My Gift at the same ``at`` date."""
        settings = self._tenancy.get_settings(conn)
        plan = plan_gift(request, settings, local_date(at, settings.time_zone))
        if plan.recurring is None:
            return None
        fund = self._active_fund(conn, request)
        fee = self._fee_for_request(conn, settings, request)[1]
        terms = self._terms(conn, request, settings, plan.recurring, fund, fee, at)
        return render_authorization(terms)

    # --- CheckoutApi ----------------------------------------------------------------------

    def start(self, conn: Conn, request: GiftRequest, *, at: datetime) -> CheckoutRedirect:
        settings = self._tenancy.require_giving_enabled(conn)
        tenant = self._tenancy.get_tenant(conn)
        plan = plan_gift(request, settings, local_date(at, settings.time_zone))
        fund = self._active_fund(conn, request)
        rate, fee = self._fee_for_request(conn, settings, request)
        bound = self._providers.provider_for(tenant.id, conn)
        giver = self._givers.find_or_create_by_email(
            conn, email=request.email, name=request.name, vault=self._vault, at=at
        )
        if giver.status is not GiverStatus.ACTIVE:
            raise InvalidInput("online giving is not available for this giver")
        if plan.recurring is None:
            gift = self._ledger.create_gift(
                conn,
                NewGift(
                    giver_id=giver.id,
                    fund_id=fund.id,
                    provider_account_id=bound.account_id,
                    amount_cents=request.amount_cents,
                    fee_cover_cents=fee,
                    fee_rate=rate,
                    method_kind=request.method_kind,
                ),
                at=at,
            )
            return self._open_payment_page(
                conn, tenant, settings, bound, giver, gift, fund, plan, request, False, at
            )
        return self._start_recurring(
            conn, tenant, settings, bound, giver, fund, plan, plan.recurring, request, rate, fee, at
        )

    def complete_checkout(self, conn: Conn, result: CheckoutResult, *, at: datetime) -> Completed:
        """Apply a ``CheckoutResult`` fetched from the processor. Safe to repeat, and safe
        when the return and the webhook arrive at once (they wait on one lock)."""
        if result.mode is CheckoutMode.PAYMENT:
            gift_id = GiftId(parse_id(result.reference))
            self._reads.lock_reference(conn, str(gift_id))
            return self._complete_payment(conn, gift_id, result, at)
        schedule_id = ScheduleId(parse_id(result.reference))
        self._reads.lock_reference(conn, str(schedule_id))
        return self._complete_setup(conn, schedule_id, result, at)

    def expire_abandoned(self, conn: Conn, *, at: datetime) -> int:
        """Cancel gifts (``checkout_expired``) and schedules whose page has expired; returns
        how many it cancelled. Also completes a page found paid after all, and activates
        schedules whose bank account has been verified since the giver finished."""
        tenant = self._tenancy.get_tenant(conn)
        cancelled = 0
        for row in self._reads.open_checkouts(conn, started_before=at - CHECKOUT_LIFETIME):
            try:
                bound = self._providers.provider_for_account(
                    tenant.id, conn, row.provider_account_id
                )
                result = bound.provider.fetch_checkout(row.checkout_ref)
            except ProviderError:
                log.warning("checkout: could not ask about the page of gift %s", row.gift_id)
                continue
            if result.reference != str(row.gift_id) or result.mode is not CheckoutMode.PAYMENT:
                log.error("checkout: page of gift %s names another reference", row.gift_id)
                continue
            done = self.complete_checkout(conn, result, at=at)
            if result.status is CheckoutStatus.EXPIRED and not done.already:
                cancelled += 1
        for schedule_id in self._reads.abandoned_setups(
            conn, created_before=at - SETUP_ABANDONED_AFTER
        ):
            self._reads.lock_reference(conn, str(schedule_id))
            pending = self._reads.schedule(conn, schedule_id)
            if pending is not None and pending.status is ScheduleStatus.PENDING_SETUP:
                self._scheduler.cancel_schedule(conn, schedule_id, at=at)
                cancelled += 1
        for ready in self._reads.ready_schedules(conn):
            self._reads.lock_reference(conn, str(ready.schedule_id))
            method = self._givers.get_payment_method(conn, ready.payment_method_id)
            self._finish_schedule(conn, ready.schedule_id, method, at)
        return cancelled

    # --- The giver came back to our page ---------------------------------------------------

    def complete_from_return(
        self, conn: Conn, *, reference: str, checkout_ref: str | None, at: datetime
    ) -> Completed:
        """The giver landed on our return page for ``reference`` (from the address, so
        untrusted). Nothing in the address is believed: the page's state is fetched from the
        processor and must name this church's gift or schedule. ``checkout_ref`` (also from
        the address) is used only to find a set-up page, whose reference we do not store;
        without it a set-up is finished by the processor's event instead."""
        ref_id = parse_id(reference)
        tenant = self._tenancy.get_tenant(conn)
        try:
            gift: GiftRecord | None = self._ledger.get_gift(conn, GiftId(ref_id))
        except NotFound:
            gift = None
        if gift is not None:
            if gift.checkout_ref is None:
                raise NotFound("no checkout page for that gift")
            bound = self._providers.provider_for_account(tenant.id, conn, gift.provider_account_id)
            result = bound.provider.fetch_checkout(gift.checkout_ref)
            if result.reference != str(gift.id) or result.mode is not CheckoutMode.PAYMENT:
                raise InvalidInput("that checkout is not this gift's")
            return self.complete_checkout(conn, result, at=at)
        schedule_id = ScheduleId(ref_id)
        if self._reads.schedule(conn, schedule_id) is None:
            raise NotFound("no such gift or schedule")
        if checkout_ref is None:
            return Completed(gift_id=None, schedule_id=schedule_id, already=False)
        bound = self._providers.provider_for(tenant.id, conn)
        result = bound.provider.fetch_checkout(checkout_ref)
        if result.reference != str(schedule_id) or result.mode is not CheckoutMode.SETUP:
            raise InvalidInput("that checkout is not this schedule's")
        return self.complete_checkout(conn, result, at=at)

    # --- Starting ---------------------------------------------------------------------------

    def _active_fund(self, conn: Conn, request: GiftRequest) -> FundRecord:
        for fund in self._ledger.list_funds(conn):
            if fund.id == request.fund_id and fund.status is FundStatus.ACTIVE:
                return fund
        raise InvalidInput("that fund is not open for gifts")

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
        profile = settings.profile
        church = profile.legal_name or self._tenancy.get_tenant(conn).display_name
        return AuthorizationTerms(
            kind=authorization_kind(recurring.method_kind),
            giver_name=request.name,
            church_name=church.strip(),
            church_phone=(profile.phone or "the church office").strip(),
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

    def _start_recurring(
        self,
        conn: Conn,
        tenant: TenantRecord,
        settings: TenantSettings,
        bound: BoundProvider,
        giver: GiverRecord,
        fund: FundRecord,
        plan: GiftPlan,
        recurring: RecurringPlan,
        request: GiftRequest,
        rate: FeeRate | None,
        fee: Cents,
        at: datetime,
    ) -> CheckoutRedirect:
        terms = self._terms(conn, request, settings, recurring, fund, fee, at)
        schedule_id = self._scheduler.create_pending_schedule(
            conn,
            NewSchedule(
                giver_id=giver.id,
                fund_id=fund.id,
                amount_cents=request.amount_cents,
                cadence=terms.cadence,
                start_date=terms.start_date,
                anchor_weekday=terms.anchor_weekday,
                anchor_day_1=terms.anchor_day_1,
                anchor_day_2=terms.anchor_day_2,
                fee_cover_cents=fee,
                fee_rate=rate,
                method_kind=recurring.method_kind,
            ),
            at=at,
        )
        self._ledger.record_authorization(
            conn,
            giver.id,
            kind=terms.kind,
            wording_version=WORDING_VERSIONS[terms.kind],
            text=render_authorization(terms),
            schedule_id=schedule_id,
            payment_method_id=None,
            accepted_at=at,
            vault=self._vault,
        )
        if recurring.first_gift_now:
            gift = self._ledger.create_gift(
                conn,
                NewGift(
                    giver_id=giver.id,
                    fund_id=fund.id,
                    provider_account_id=bound.account_id,
                    amount_cents=request.amount_cents,
                    fee_cover_cents=fee,
                    fee_rate=rate,
                    method_kind=request.method_kind,
                    schedule_id=schedule_id,
                    due_date=terms.start_date,
                ),
                at=at,
            )
            return self._open_payment_page(
                conn, tenant, settings, bound, giver, gift, fund, plan, request, True, at
            )
        success_url, cancel_url = self._urls(tenant, str(schedule_id))
        redirect = bound.provider.create_checkout(
            CheckoutRequest(
                mode=CheckoutMode.SETUP,
                amount_cents=None,
                method_kinds=plan.method_kinds,
                reference=str(schedule_id),
                attempt_reference=None,
                customer_ref=giver.processor_customer_ref,
                success_url=success_url,
                cancel_url=cancel_url,
                description=page_description(fund.name),
                save_method=True,
                expires_at=at + CHECKOUT_LIFETIME,
            ),
            idempotency_key=setup_idempotency_key_for(schedule_id),
        )
        return _checked(redirect)

    def _open_payment_page(
        self,
        conn: Conn,
        tenant: TenantRecord,
        settings: TenantSettings,
        bound: BoundProvider,
        giver: GiverRecord,
        gift: GiftRecord,
        fund: FundRecord,
        plan: GiftPlan,
        request: GiftRequest,
        save_method: bool,
        at: datetime,
    ) -> CheckoutRedirect:
        # Write the attempt before the processor is asked (M4); its key is derived from it.
        attempt = self._ledger.start_attempt(conn, gift.id, kind=AttemptKind.CHECKOUT, at=at)
        success_url, cancel_url = self._urls(tenant, str(gift.id))
        redirect = bound.provider.create_checkout(
            CheckoutRequest(
                mode=CheckoutMode.PAYMENT,
                amount_cents=gift.total_cents,
                method_kinds=plan.method_kinds,
                reference=str(gift.id),
                attempt_reference=str(attempt.id),
                customer_ref=giver.processor_customer_ref,
                success_url=success_url,
                cancel_url=cancel_url,
                description=page_description(fund.name),
                save_method=save_method,
                covers_fee=request.cover_fee,
                expires_at=at + CHECKOUT_LIFETIME,
            ),
            idempotency_key=attempt.idempotency_key,
        )
        _checked(redirect)
        self._ledger.set_checkout_ref(conn, gift.id, redirect.checkout_ref, at=at)
        self._ledger.move_gift(
            conn,
            gift.id,
            GiftStatus.PENDING,
            reason=GiftEventReason.CHECKOUT_OPENED,
            at=at,
            zone=settings.time_zone,
            attempt_id=attempt.id,
        )
        return redirect

    # --- Completing a payment-mode checkout ---------------------------------------------

    def _complete_payment(
        self, conn: Conn, gift_id: GiftId, result: CheckoutResult, at: datetime
    ) -> Completed:
        gift = self._ledger.get_gift(conn, gift_id)  # NotFound: the webhook tries again later
        if gift.checkout_ref is not None and gift.checkout_ref != result.checkout_ref:
            # Not this gift's page. Money it took is never the gift's.
            if result.status is CheckoutStatus.COMPLETE and result.payment_ref is not None:
                payment = self._fetch_payment(conn, gift, result.payment_ref)
                self._unmatched(conn, gift, payment, UnmatchedReason.DUPLICATE_PAYMENT, at)
            return Completed(gift_id=gift.id, schedule_id=gift.schedule_id, already=True)
        if result.status is CheckoutStatus.OPEN:
            return Completed(gift_id=gift.id, schedule_id=gift.schedule_id, already=False)
        settings = self._tenancy.get_settings(conn)
        attempt = self._reads.latest_checkout_attempt(conn, gift.id)
        if result.status is CheckoutStatus.EXPIRED:
            return self._expire_gift(conn, gift, attempt, settings, at)
        if result.payment_ref is None:
            raise InvalidInput("a completed payment checkout names its payment")
        payment = self._fetch_payment(conn, gift, result.payment_ref)
        recorded = gift.payment_ref or (attempt.payment_ref if attempt is not None else None)
        if recorded is not None and recorded != payment.payment_ref:
            self._unmatched(conn, gift, payment, UnmatchedReason.DUPLICATE_PAYMENT, at)
            return Completed(gift_id=gift.id, schedule_id=gift.schedule_id, already=True)
        reason = self._payment_mismatch(gift, attempt, payment)
        if reason is not None:
            self._unmatched(conn, gift, payment, reason, at)
            return Completed(gift_id=gift.id, schedule_id=gift.schedule_id, already=False)
        method_kind = payment.method_kind or result.method_kind
        if method_kind is None:
            raise InvalidInput("the processor did not say how the gift was paid")
        self._store_customer(conn, gift.giver_id, result.customer_ref)
        method: PaymentMethodRecord | None = None
        if gift.schedule_id is not None:
            method_ref = result.payment_method_ref or payment.payment_method_ref
            if method_ref is not None:
                bound = self._providers.provider_for_account(
                    self._tenant_id(conn), conn, gift.provider_account_id
                )
                method = self._save_method(conn, bound, gift, method_ref, at)
        facts = PaymentFacts(
            payment_ref=payment.payment_ref,
            method_kind=method_kind,
            payment_created_at=payment.created_at,
            # FIX-PHASE(checkout): record the money first (decision 4/R4, review F1) and
            # take succeeded_at from the processor only.
            succeeded_at=payment.succeeded_at or payment.created_at,
            amount_cents=payment.amount_cents,
            payment_method_id=(
                method.id if method is not None and method.kind is method_kind else None
            ),
            funding=payment.funding if method_kind is MethodKind.CARD else None,
            card_brand=payment.card_brand if method_kind is MethodKind.CARD else None,
        )
        self._apply_payment(conn, gift, attempt, payment, facts, settings, at)
        if gift.schedule_id is not None:
            self._finish_schedule(conn, gift.schedule_id, method, at)
        return Completed(
            gift_id=gift.id, schedule_id=gift.schedule_id, already=recorded is not None
        )

    def _payment_mismatch(
        self, gift: GiftRecord, attempt: AttemptRow | None, payment: PaymentState
    ) -> UnmatchedReason | None:
        """Why ``payment`` cannot be this gift's, or ``None`` if it can."""
        if payment.reference != str(gift.id):
            return UnmatchedReason.UNKNOWN_REFERENCE
        if attempt is None or payment.attempt_reference != str(attempt.id):
            return UnmatchedReason.UNKNOWN_REFERENCE
        if gift.status is GiftStatus.CANCELLED:
            # CONTRACT GAP: no reason code says "the gift it names was cancelled"; this is
            # the closest (the payment can be no gift of ours). See the hand-back note.
            return UnmatchedReason.UNKNOWN_REFERENCE
        if payment.amount_cents != gift.total_cents:
            return UnmatchedReason.AMOUNT_DIFFERS
        return None

    def _apply_payment(
        self,
        conn: Conn,
        gift: GiftRecord,
        attempt: AttemptRow | None,
        payment: PaymentState,
        facts: PaymentFacts,
        settings: TenantSettings,
        at: datetime,
    ) -> None:
        target = _PAYMENT_TARGETS.get(payment.status)
        if target is None:
            return  # requires_action: the giver is still on the processor's page
        gift_to, attempt_to, reason = target
        failure = None
        if attempt_to is AttemptStatus.FAILED:
            failure = payment.failure_code or FailureCode.OTHER
        if attempt is not None and (attempt.status, attempt_to) in ATTEMPT_TRANSITIONS:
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
        if gift.status is gift_to or not gift_transition_allowed(gift.status, gift_to):
            return
        self._ledger.move_gift(
            conn,
            gift.id,
            gift_to,
            reason=reason,
            at=at,
            zone=settings.time_zone,
            attempt_id=attempt.id if attempt is not None else None,
            payment=facts,
        )
        giver = Recipient(kind=RecipientKind.GIVER, giver_id=gift.giver_id)
        if gift_to is GiftStatus.SUCCEEDED:
            self._enqueue(
                conn,
                kind=TemplateKind.GIFT_RECEIPT,
                recipient=giver,
                params={"gift_id": str(gift.id)},
                vault=self._vault,
                at=at,
            )
        elif gift_to is GiftStatus.FAILED and attempt is not None and failure is not None:
            self._enqueue(
                conn,
                kind=TemplateKind.GIFT_FAILED,
                recipient=giver,
                params={
                    "gift_id": str(gift.id),
                    "attempt_id": str(attempt.id),
                    "failure_code": failure.value,
                },
                vault=self._vault,
                at=at,
            )

    def _expire_gift(
        self,
        conn: Conn,
        gift: GiftRecord,
        attempt: AttemptRow | None,
        settings: TenantSettings,
        at: datetime,
    ) -> Completed:
        if attempt is not None and attempt.status is AttemptStatus.STARTED:
            self._ledger.finish_attempt(
                conn, attempt.id, AttemptOutcome(status=AttemptStatus.EXPIRED), at=at
            )
        moved = gift.status in {GiftStatus.CREATED, GiftStatus.PENDING}
        if moved:
            self._ledger.move_gift(
                conn,
                gift.id,
                GiftStatus.CANCELLED,
                reason=GiftEventReason.CHECKOUT_EXPIRED,
                at=at,
                zone=settings.time_zone,
                attempt_id=attempt.id if attempt is not None else None,
            )
        if gift.schedule_id is not None:
            schedule = self._reads.schedule(conn, gift.schedule_id)
            if schedule is not None and schedule.status is ScheduleStatus.PENDING_SETUP:
                self._scheduler.cancel_schedule(conn, gift.schedule_id, at=at)
                moved = True
        return Completed(gift_id=gift.id, schedule_id=gift.schedule_id, already=not moved)

    # --- Completing a set-up-mode checkout ----------------------------------------------

    def _complete_setup(
        self, conn: Conn, schedule_id: ScheduleId, result: CheckoutResult, at: datetime
    ) -> Completed:
        schedule = self._reads.schedule(conn, schedule_id)
        if schedule is None:
            raise NotFound("no such schedule")  # the webhook tries again later
        pending = schedule.status is ScheduleStatus.PENDING_SETUP
        if result.status is CheckoutStatus.OPEN:
            return Completed(gift_id=None, schedule_id=schedule_id, already=False)
        if result.status is CheckoutStatus.EXPIRED:
            if pending:
                self._scheduler.cancel_schedule(conn, schedule_id, at=at)
            return Completed(gift_id=None, schedule_id=schedule_id, already=not pending)
        if result.payment_method_ref is None:
            raise InvalidInput("a completed set-up checkout names the saved method")
        bound = self._providers.provider_for(self._tenant_id(conn), conn)
        if not pending:
            if schedule.status is ScheduleStatus.CANCELLED:
                # Finished after we gave up on it: keep nothing at the processor either.
                self._detach_quietly(bound, result.payment_method_ref, schedule_id)
            return Completed(gift_id=None, schedule_id=schedule_id, already=True)
        self._store_customer(conn, schedule.giver_id, result.customer_ref)
        method = self._save_method(conn, bound, schedule, result.payment_method_ref, at)
        self._finish_schedule(conn, schedule_id, method, at)
        return Completed(gift_id=None, schedule_id=schedule_id, already=False)

    def _finish_schedule(
        self,
        conn: Conn,
        schedule_id: ScheduleId,
        method: PaymentMethodRecord | None,
        at: datetime,
    ) -> None:
        """Name the method on the schedule's authorization and, once the method is usable,
        activate the schedule and queue its confirmation (decision D28 step 3). Never
        raises for a mismatch: money may already have been taken, and it must be kept."""
        schedule = self._reads.schedule(conn, schedule_id)
        if schedule is None or schedule.status is not ScheduleStatus.PENDING_SETUP:
            return
        authorization = self._reads.live_authorization(conn, schedule_id)
        if authorization is None or method is None or method.kind is not schedule.method_kind:
            log.error("checkout: schedule %s cannot be activated with that method", schedule_id)
            return
        if authorization.payment_method_id is None:
            self._ledger.attach_authorization_method(conn, authorization.id, method.id)
        elif authorization.payment_method_id != method.id:
            log.error("checkout: schedule %s already names another method", schedule_id)
            return
        if method.status is not PaymentMethodStatus.ACTIVE:
            return  # a bank account awaiting verification; expire_abandoned activates it later
        self._scheduler.activate_schedule(
            conn,
            schedule_id,
            payment_method_id=method.id,
            authorization_id=authorization.id,
            first_gift_taken=self._reads.first_gift(conn, schedule_id) is not None,
            at=at,
        )
        self._enqueue(
            conn,
            kind=TemplateKind.SCHEDULE_CONFIRMATION,
            recipient=Recipient(kind=RecipientKind.GIVER, giver_id=schedule.giver_id),
            params={"schedule_id": str(schedule_id), "authorization_id": str(authorization.id)},
            vault=self._vault,
            at=at,
        )

    # --- Small pieces -----------------------------------------------------------------------

    def _tenant_id(self, conn: Conn) -> TenantId:
        return self._tenancy.get_tenant(conn).id

    def _fetch_payment(self, conn: Conn, gift: GiftRecord, payment_ref: str) -> PaymentState:
        bound = self._providers.provider_for_account(
            self._tenant_id(conn), conn, gift.provider_account_id
        )
        return bound.provider.fetch_payment(payment_ref)

    def _store_customer(self, conn: Conn, giver_id: GiverId, customer_ref: str | None) -> None:
        if customer_ref is None:
            return
        try:
            self._givers.set_customer_ref(conn, giver_id, customer_ref)
        except Conflict:
            # The giver already has another processor customer. The gift is still recorded.
            log.warning("checkout: giver %s already has another processor customer", giver_id)

    def _save_method(
        self,
        conn: Conn,
        bound: BoundProvider,
        owner: GiftRecord | ScheduleRow,
        method_ref: str,
        at: datetime,
    ) -> PaymentMethodRecord:
        state = _fetch_payment_method(bound, method_ref, at)
        return self._givers.save_payment_method(
            conn, owner.giver_id, state, vault=self._vault, at=at
        )

    def _unmatched(
        self,
        conn: Conn,
        gift: GiftRecord,
        payment: PaymentState,
        reason: UnmatchedReason,
        at: datetime,
    ) -> None:
        recorded = self._ledger.record_unmatched_payment(
            conn,
            provider_account_id=gift.provider_account_id,
            payment_ref=payment.payment_ref,
            amount_cents=payment.amount_cents,
            claimed_gift_id=gift.id,
            reason=reason,
            at=at,
        )
        log.warning("checkout: a payment for gift %s was recorded as unmatched", gift.id)
        if not recorded:
            return
        day = local_date(at, self._tenancy.get_settings(conn).time_zone)
        self._enqueue(
            conn,
            kind=TemplateKind.OFFICER_ALERT,
            recipient=Recipient(kind=RecipientKind.OFFICERS),
            params={
                "alert": AlertCode.UNMATCHED_PAYMENT.value,
                "subject_id": str(gift.id),
                "day": day.isoformat(),
            },
            vault=self._vault,
            at=at,
        )

    @staticmethod
    def _detach_quietly(bound: BoundProvider, method_ref: str, schedule_id: ScheduleId) -> None:
        try:
            bound.provider.detach_payment_method(method_ref)
        except ProviderError:
            log.warning("checkout: could not detach the method of schedule %s", schedule_id)


def _checked(redirect: CheckoutRedirect) -> CheckoutRedirect:
    """Never send a giver to anything but an https page (the processor's own)."""
    if not redirect.url.startswith("https://") or not redirect.checkout_ref:
        raise ProviderError("the processor returned an unusable checkout page")
    return redirect


def _fetch_payment_method(
    bound: BoundProvider, method_ref: str, at: datetime
) -> PaymentMethodState:
    """The saved method's current state from the processor.

    CONTRACT GAP: ``PaymentProvider`` has no ``fetch_payment_method``, yet
    ``GiversApi.save_payment_method`` needs a ``PaymentMethodState`` and a completed
    checkout names only the method's reference. The one way to read a method through the
    interface is ``fetch_event_object``, which fetches "the current state of
    ``event.object_ref``"; this asks it with a descriptor that names the method and is
    never stored or treated as a received event. Requested in the hand-back note: add
    ``fetch_payment_method(ref)`` to the provider contract and use it here.
    """
    descriptor = ProviderEvent(
        event_id=f"giving-checkout-read-{method_ref}",
        type="payment_method.read",
        object_kind=ProviderObjectKind.PAYMENT_METHOD,
        object_ref=method_ref,
        livemode=bound.mode is ProviderMode.LIVE,
        created_at=at,
    )
    found = bound.provider.fetch_event_object(descriptor)
    state = found.payment_method
    if state is None or state.payment_method_ref != method_ref:
        raise ProviderError("the processor did not return the saved method")
    return state
