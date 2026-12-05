# SPDX-License-Identifier: AGPL-3.0-or-later
"""Applying one verified processor event through the packages that own the rows (P07).

**Fetch, never trust the message** (``docs/dev/package-contracts.md``, P07 "must never").
The event names an object; its current state is fetched from the processor and only that
state is applied. Because the state is current, events can arrive in any order, twice, or
not at all (the catch-up job fills gaps): applying an older event after a newer one applies
the same current state again, and every step below is a no-op when it has already happened.

**Who writes what.** Nothing here writes a table. Checkouts go to
``CheckoutApi.complete_checkout`` (the one completion path); gifts and attempts to
``LedgerApi.move_gift`` / ``finish_attempt``; a payment that can be no gift's to
``LedgerApi.record_unmatched_payment`` and an officer alert; refunds, disputes and returns
to ``LedgerApi.record_adjustment``; fees to ``ReconcileApi.observe_payment_fee``; a payment
method that can no longer be used to ``GiversApi.set_payment_method_status``; emails to
``enqueue_email``, in the same transaction.

**Not ready yet.** If the event is about something of ours that is not recorded yet (a
payment naming a gift we cannot see, a refund of a payment our books do not yet show as
succeeded), the applier raises ``RetryLater`` while the event is younger than the grace
period, so the processor sends it again. After the grace period it is not waiting for us:
a payment is recorded as unmatched, anything else fails and is kept as ``failed``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Final

from giving.contracts.email import AlertCode, Recipient, RecipientKind, TemplateKind
from giving.contracts.ledger import (
    ADJUSTMENT_SIGN,
    OPEN_ATTEMPT_STATUSES,
    AdjustmentKind,
    AttemptKind,
    AttemptOutcome,
    AttemptRecord,
    AttemptStatus,
    GiftRecord,
    GiftStatus,
    PaymentFacts,
    PaymentMethodStatus,
)
from giving.contracts.provider import (
    CheckoutResult,
    CheckoutStatus,
    DisputeState,
    DisputeStatus,
    FailureCode,
    MethodKind,
    PaymentState,
    PaymentStatus,
    RefundState,
    RefundStatus,
)
from giving.contracts.reasons import GiftEventReason, UnmatchedReason
from giving.contracts.scheduler import BLOCKS_PAYMENT_METHOD, next_retry_in_days
from giving.contracts.states import ProviderEventOutcome
from giving.core.clock import local_date
from giving.core.errors import Conflict, InvalidId, NotFound
from giving.core.ids import AttemptId, GiftId, parse_id
from giving.core.money import Cents, SignedCents
from giving.webhooks import repository

if TYPE_CHECKING:
    from giving.contracts.checkout import CheckoutApi
    from giving.contracts.email import EnqueueEmail
    from giving.contracts.givers import GiversApi
    from giving.contracts.ledger import LedgerApi
    from giving.contracts.provider import BoundProvider, ProviderEvent, ProviderObject
    from giving.contracts.reconcile import ReconcileApi
    from giving.contracts.tenancy import TenancyApi
    from giving.contracts.vault import KeyVault
    from giving.db.pool import Conn

NOT_READY_GRACE: Final = timedelta(hours=1)
"""How long an event about something of ours that is not recorded yet is answered "try
later". Our own rows are written and committed before the processor is asked (M4), so a
real wait is seconds; an hour leaves a wide margin and stays well inside the processor's
own retries (Stripe: about three days)."""

_O = ProviderEventOutcome
_SUCCEEDED = GiftStatus.SUCCEEDED


class RetryLater(Exception):  # noqa: N818 - "raise RetryLater" reads plainly
    """Our own record is not ready yet: answer 503 so the processor tries again. Raised out
    of the apply savepoint, so nothing the attempt wrote is kept."""


@dataclass(slots=True)
class _Ctx:
    """One event being applied, in one church's transaction."""

    conn: Conn
    bound: BoundProvider
    event: ProviderEvent
    now: datetime
    zone_name: str | None = field(default=None)


@dataclass(frozen=True, slots=True)
class _Target:
    """What a payment's current state means for its gift and attempt."""

    gift_status: GiftStatus
    outcome: AttemptOutcome
    reason: GiftEventReason


class EventApplier:
    """Applies a verified event (see the module docstring). Built once with the other
    packages' APIs; holds no church state between calls."""

    def __init__(
        self,
        *,
        ledger: LedgerApi,
        checkout: CheckoutApi,
        givers: GiversApi,
        reconcile: ReconcileApi,
        tenancy: TenancyApi,
        enqueue_email: EnqueueEmail,
        vault: KeyVault,
        not_ready_grace: timedelta = NOT_READY_GRACE,
    ) -> None:
        if not_ready_grace <= timedelta(0):
            raise ValueError("the not-ready grace period must be above zero")
        self._ledger = ledger
        self._checkout = checkout
        self._givers = givers
        self._reconcile = reconcile
        self._tenancy = tenancy
        self._enqueue = enqueue_email
        self._vault = vault
        self._grace = not_ready_grace

    # --- Entry point ------------------------------------------------------------------------

    def apply(
        self, conn: Conn, bound: BoundProvider, event: ProviderEvent, *, now: datetime
    ) -> ProviderEventOutcome:
        """Fetch the event's object and apply its current state. Returns ``applied`` or
        ``ignored``; raises ``RetryLater``, a ``ProviderError`` (the fetch failed: try
        later) or another ``GivingError`` (the owners refused: the event failed)."""
        ctx = _Ctx(conn=conn, bound=bound, event=event, now=now)
        obj = bound.provider.fetch_event_object(event)
        self._check_object(event, obj)
        if obj.checkout is not None:
            return self._checkout_result(ctx, obj.checkout)
        if obj.payment is not None:
            return self._payment(ctx, obj.payment)
        if obj.refund is not None:
            return self._refund(ctx, obj.refund)
        if obj.dispute is not None:
            return self._dispute(ctx, obj.dispute)
        # Payment methods, payouts and everything else: recorded and not acted on (P08
        # pulls payouts itself; see the hand-back note for payment methods).
        return _O.IGNORED

    @staticmethod
    def _check_object(event: ProviderEvent, obj: ProviderObject) -> None:
        if obj.kind is not event.object_kind or obj.ref != event.object_ref:
            raise Conflict("the processor returned a different object than the event named")

    # --- Checkouts --------------------------------------------------------------------------

    def _checkout_result(self, ctx: _Ctx, result: CheckoutResult) -> ProviderEventOutcome:
        if result.status is CheckoutStatus.OPEN:
            return _O.IGNORED
        self._complete_checkout(ctx, result)
        return _O.APPLIED

    def _complete_checkout(self, ctx: _Ctx, result: CheckoutResult) -> None:
        try:
            self._checkout.complete_checkout(ctx.conn, result, at=ctx.now)
        except NotFound:
            self._not_ready(ctx)
            raise

    # --- Payments ---------------------------------------------------------------------------

    def _payment(self, ctx: _Ctx, payment: PaymentState) -> ProviderEventOutcome:
        outcome, _ = self._payment_and_gift(ctx, payment)
        return outcome

    def _payment_and_gift(
        self, ctx: _Ctx, payment: PaymentState
    ) -> tuple[ProviderEventOutcome, GiftRecord | None]:
        """Apply a payment; also return the gift it is (``None``: it is no gift's, or it
        was a failed try on a page that is still open)."""
        gift = self._ledger.gift_by_payment_ref(ctx.conn, payment.payment_ref)
        if gift is None:
            gift = self._claimed_gift(ctx, payment)
            if gift is None:
                reason = UnmatchedReason.UNKNOWN_REFERENCE
                return self._unmatched(ctx, payment, None, reason), None
            if gift.status is GiftStatus.PENDING and gift.checkout_ref is not None:
                # The giver is on the hosted page: completion has one path (P05).
                routed = self._through_checkout(ctx, gift.id, gift.checkout_ref, payment)
                if routed is None:
                    return _O.IGNORED, None
                gift = routed
            refusal = self._cannot_take(gift, payment)
            if refusal is not None:
                return self._unmatched(ctx, payment, gift.id, refusal), None
        return self._apply_payment(ctx, gift, payment)

    def _claimed_gift(self, ctx: _Ctx, payment: PaymentState) -> GiftRecord | None:
        """The gift the payment's own reference names, if it is one of ours on this
        account. ``RetryLater`` while a gift it names may not be committed yet."""
        if payment.reference is None:
            return None
        try:
            gift_id = GiftId(parse_id(payment.reference))
        except InvalidId:
            return None
        try:
            gift = self._ledger.get_gift(ctx.conn, gift_id)
        except NotFound:
            self._not_ready(ctx)
            return None
        if gift.provider_account_id != ctx.bound.account_id:
            return None
        return gift

    def _through_checkout(
        self, ctx: _Ctx, gift_id: GiftId, checkout_ref: str, payment: PaymentState
    ) -> GiftRecord | None:
        result = ctx.bound.provider.fetch_checkout(checkout_ref)
        if result.status is CheckoutStatus.OPEN:
            if payment.status in {PaymentStatus.SUCCEEDED, PaymentStatus.PROCESSING}:
                # Money moved but the page has not closed yet: it will, very soon.
                self._not_ready(ctx)
                raise Conflict("a payment was taken on a checkout that never completed")
            return None  # a failed try on an open page: the giver can try again there
        self._complete_checkout(ctx, result)
        return self._ledger.get_gift(ctx.conn, gift_id)

    @staticmethod
    def _cannot_take(gift: GiftRecord, payment: PaymentState) -> UnmatchedReason | None:
        """Why this gift cannot be this payment's (two tabs, a closed gift, another
        amount), or ``None``."""
        if gift.status is GiftStatus.SUCCEEDED and gift.payment_ref != payment.payment_ref:
            return UnmatchedReason.DUPLICATE_PAYMENT
        if gift.status is GiftStatus.CANCELLED:
            return UnmatchedReason.UNKNOWN_REFERENCE
        if payment.amount_cents != gift.total_cents:
            return UnmatchedReason.AMOUNT_DIFFERS
        return None

    def _unmatched(
        self,
        ctx: _Ctx,
        payment: PaymentState,
        claimed: GiftId | None,
        reason: UnmatchedReason,
    ) -> ProviderEventOutcome:
        """A payment that is no gift's. Recorded once it has taken money, with an alert to
        the officers, who refund it in the processor's dashboard if it was a mistake."""
        if payment.status is not PaymentStatus.SUCCEEDED:
            return _O.IGNORED
        new = self._ledger.record_unmatched_payment(
            ctx.conn,
            provider_account_id=ctx.bound.account_id,
            payment_ref=payment.payment_ref,
            amount_cents=payment.amount_cents,
            claimed_gift_id=claimed,
            reason=reason,
            at=ctx.now,
        )
        if not new:
            return _O.IGNORED
        self._enqueue(
            ctx.conn,
            kind=TemplateKind.OFFICER_ALERT,
            recipient=Recipient(kind=RecipientKind.OFFICERS),
            params={
                "alert": AlertCode.UNMATCHED_PAYMENT.value,
                "subject_id": payment.payment_ref,
                "day": local_date(ctx.now, self._zone(ctx)).isoformat(),
            },
            vault=self._vault,
            at=ctx.now,
        )
        return _O.APPLIED

    def _apply_payment(
        self, ctx: _Ctx, gift: GiftRecord, payment: PaymentState
    ) -> tuple[ProviderEventOutcome, GiftRecord]:
        target = _target_for(payment)
        if target is None:
            return _O.IGNORED, gift
        changed = False
        if gift.status is not target.gift_status:
            attempt = self._finish_attempt(ctx, gift, payment, target.outcome)
            # A failure or a still-processing state is applied only through the attempt it
            # belongs to: an old attempt's late news must not move a gift a newer attempt
            # has already moved on. Money taken is applied whatever the attempt's state.
            if attempt is not None or target.gift_status is GiftStatus.SUCCEEDED:
                gift = self._ledger.move_gift(
                    ctx.conn,
                    gift.id,
                    target.gift_status,
                    reason=target.reason,
                    at=ctx.now,
                    zone=self._zone(ctx),
                    attempt_id=_attempt_id(payment),
                    provider_event_id=ctx.event.event_id,
                    payment=_facts(payment, gift) if target.gift_status is _SUCCEEDED else None,
                )
                changed = True
                self._after_move(ctx, gift, payment, target, attempt)
        if gift.status is GiftStatus.SUCCEEDED and payment.status is PaymentStatus.SUCCEEDED:
            changed = self._after_success(ctx, gift, payment) or changed
        return (_O.APPLIED if changed else _O.IGNORED), gift

    def _finish_attempt(
        self, ctx: _Ctx, gift: GiftRecord, payment: PaymentState, outcome: AttemptOutcome
    ) -> AttemptRecord | None:
        """Finish the payment's attempt if it is still open; ``None`` if it is not (it was
        finished before, or the ledger refuses this outcome for it).

        The attempt's state is read first rather than inferred from ``finish_attempt``'s
        answer, so this does not depend on whether the ledger treats finishing a finished
        attempt the same way again as an error or as a harmless repeat. The attempt must be
        one of this gift's. The call runs in its own savepoint so a refusal leaves the
        transaction usable."""
        attempt_id = _attempt_id(payment)
        found = repository.attempt_state(ctx.conn, attempt_id)
        if found is None:
            self._not_ready(ctx)
            raise NotFound("the payment's attempt is not one of ours")
        attempt_gift, status = found
        if attempt_gift != gift.id:
            raise Conflict("the payment's attempt belongs to another gift")
        if status not in OPEN_ATTEMPT_STATUSES:
            return None
        try:
            with ctx.conn.transaction():
                return self._ledger.finish_attempt(ctx.conn, attempt_id, outcome, at=ctx.now)
        except Conflict:
            return None

    def _after_move(
        self,
        ctx: _Ctx,
        gift: GiftRecord,
        payment: PaymentState,
        target: _Target,
        attempt: AttemptRecord | None,
    ) -> None:
        if gift.status is GiftStatus.SUCCEEDED:
            self._email_giver(ctx, gift, TemplateKind.GIFT_RECEIPT, {"gift_id": str(gift.id)})
        elif gift.status is GiftStatus.FAILED and attempt is not None:
            code = target.outcome.failure_code or FailureCode.OTHER
            self._email_giver(
                ctx,
                gift,
                TemplateKind.GIFT_FAILED,
                {"gift_id": str(gift.id), "attempt_id": str(attempt.id), "failure_code": code},
            )
            self._after_recurring_failure(ctx, gift, payment, attempt, code)

    def _after_recurring_failure(
        self,
        ctx: _Ctx,
        gift: GiftRecord,
        payment: PaymentState,
        attempt: AttemptRecord,
        code: FailureCode,
    ) -> None:
        """A saved charge of a recurring gift that failed after the scheduler had left it
        (a bank debit failing days later): block the method if the failure says it cannot
        be used again, and set the next try by the retry rules (``contracts.scheduler``)."""
        if attempt.kind is not AttemptKind.SAVED_CHARGE or gift.schedule_id is None:
            return
        if code in BLOCKS_PAYMENT_METHOD and gift.payment_method_id is not None:
            self._givers.set_payment_method_status(
                ctx.conn, gift.payment_method_id, PaymentMethodStatus.BLOCKED, at=ctx.now
            )
        kind = payment.method_kind or gift.method_kind
        days = None if kind is None else next_retry_in_days(kind, code, attempt.attempt_no)
        retry_on = None if days is None else local_date(ctx.now, self._zone(ctx)) + timedelta(days)
        # FIX-PHASE(webhooks): replace this whole retry rule with SchedulerApi.record_failure
        # (decision 7, review F1/F6); no retry rules of its own.
        self._ledger.set_next_attempt(ctx.conn, gift.id, retry_on, at=ctx.now)

    def _after_success(self, ctx: _Ctx, gift: GiftRecord, payment: PaymentState) -> bool:
        """The fee (for the rate check) and a return after success. True if a new return
        was recorded."""
        if payment.method_kind is MethodKind.CARD and (
            payment.fee_cents is not None or payment.fee_billed_separately
        ):
            self._reconcile.observe_payment_fee(ctx.conn, payment, at=ctx.now)
        if not payment.returned_after_success:
            return False
        return self._adjust(
            ctx,
            gift,
            AdjustmentKind.RETURN,
            payment.amount_cents,
            payment.payment_ref,
            occurred_at=ctx.event.created_at,
        )

    # --- Refunds and disputes ---------------------------------------------------------------

    def _refund(self, ctx: _Ctx, refund: RefundState) -> ProviderEventOutcome:
        gift = self._succeeded_gift(ctx, refund.payment_ref)
        if gift is None:
            return _O.IGNORED
        recorded = self._adjust(
            ctx,
            gift,
            AdjustmentKind.REFUND,
            refund.amount_cents,
            refund.refund_ref,
            occurred_at=refund.created_at,
        )
        if refund.status in {RefundStatus.FAILED, RefundStatus.CANCELED}:
            recorded = (
                self._adjust(
                    ctx,
                    gift,
                    AdjustmentKind.REFUND_REVERSAL,
                    refund.amount_cents,
                    refund.refund_ref,
                    occurred_at=ctx.event.created_at,
                )
                or recorded
            )
        return _O.APPLIED if recorded else _O.IGNORED

    def _dispute(self, ctx: _Ctx, dispute: DisputeState) -> ProviderEventOutcome:
        gift = self._succeeded_gift(ctx, dispute.payment_ref)
        if gift is None:
            return _O.IGNORED
        recorded = self._adjust(
            ctx,
            gift,
            AdjustmentKind.DISPUTE,
            dispute.amount_cents,
            dispute.dispute_ref,
            occurred_at=dispute.created_at,
        )
        if dispute.status is DisputeStatus.WON:
            recorded = (
                self._adjust(
                    ctx,
                    gift,
                    AdjustmentKind.DISPUTE_REVERSAL,
                    dispute.amount_cents,
                    dispute.dispute_ref,
                    occurred_at=ctx.event.created_at,
                )
                or recorded
            )
        return _O.APPLIED if recorded else _O.IGNORED

    def _succeeded_gift(self, ctx: _Ctx, payment_ref: str) -> GiftRecord | None:
        """The succeeded gift a correction is about. If our books do not show it yet, the
        payment itself is fetched and applied first (its own event may not have come).
        ``None`` when the payment is no gift's (it is then an unmatched payment)."""
        gift = self._ledger.gift_by_payment_ref(ctx.conn, payment_ref)
        if gift is None or gift.status is not GiftStatus.SUCCEEDED:
            payment = ctx.bound.provider.fetch_payment(payment_ref)
            _, gift = self._payment_and_gift(ctx, payment)
            if gift is None:
                return None
        if gift.status is not GiftStatus.SUCCEEDED:
            self._not_ready(ctx)
            raise Conflict("a correction for a gift that has not succeeded")
        return gift

    def _adjust(
        self,
        ctx: _Ctx,
        gift: GiftRecord,
        kind: AdjustmentKind,
        amount: Cents,
        processor_ref: str,
        *,
        occurred_at: datetime,
    ) -> bool:
        made = self._ledger.record_adjustment(
            ctx.conn,
            gift.id,
            kind=kind,
            amount_cents=SignedCents(ADJUSTMENT_SIGN[kind] * amount),
            processor_ref=processor_ref,
            occurred_at=occurred_at,
            zone=self._zone(ctx),
            at=ctx.now,
        )
        return made is not None

    # --- Helpers ----------------------------------------------------------------------------

    def _email_giver(
        self, ctx: _Ctx, gift: GiftRecord, kind: TemplateKind, params: dict[str, str]
    ) -> None:
        self._enqueue(
            ctx.conn,
            kind=kind,
            recipient=Recipient(kind=RecipientKind.GIVER, giver_id=gift.giver_id),
            params=dict(params),
            vault=self._vault,
            at=ctx.now,
        )

    def _zone(self, ctx: _Ctx) -> str:
        if ctx.zone_name is None:
            ctx.zone_name = self._tenancy.get_settings(ctx.conn).time_zone
        return ctx.zone_name

    def _not_ready(self, ctx: _Ctx) -> None:
        """Raise ``RetryLater`` while the event is within the grace period. After it,
        return: the caller then fails the event or treats the thing as not ours."""
        if ctx.now - ctx.event.created_at < self._grace:
            raise RetryLater


# --- Pure mapping ---------------------------------------------------------------------------


def _target_for(payment: PaymentState) -> _Target | None:
    """What the payment's current state means for its gift and attempt; ``None`` for a
    state that moves nothing (a cancelled payment: the attempt stays for the scheduler's
    resolver, which asks the processor itself)."""
    ref = payment.payment_ref
    match payment.status:
        case PaymentStatus.SUCCEEDED:
            return _Target(
                GiftStatus.SUCCEEDED,
                AttemptOutcome(AttemptStatus.SUCCEEDED, payment_ref=ref),
                GiftEventReason.PAYMENT_SUCCEEDED,
            )
        case PaymentStatus.PROCESSING:
            return _Target(
                GiftStatus.PROCESSING,
                AttemptOutcome(AttemptStatus.PROCESSING, payment_ref=ref),
                GiftEventReason.PROCESSOR_ACCEPTED,
            )
        case PaymentStatus.FAILED:
            return _Target(
                GiftStatus.FAILED,
                AttemptOutcome(
                    AttemptStatus.FAILED,
                    payment_ref=ref,
                    failure_code=payment.failure_code or FailureCode.OTHER,
                    processor_code=payment.processor_code,
                ),
                GiftEventReason.PAYMENT_FAILED,
            )
        case PaymentStatus.REQUIRES_ACTION:
            return _Target(
                GiftStatus.FAILED,
                AttemptOutcome(
                    AttemptStatus.REQUIRES_ACTION,
                    payment_ref=ref,
                    failure_code=FailureCode.AUTHENTICATION_REQUIRED,
                    processor_code=payment.processor_code,
                ),
                GiftEventReason.PAYMENT_FAILED,
            )
        case _:  # PaymentStatus.CANCELED
            return None


def _attempt_id(payment: PaymentState) -> AttemptId:
    """Our attempt id, which every payment we cause carries (P04 must never leave a payment
    without it). A payment of one of our gifts without it is refused."""
    if payment.attempt_reference is None:
        raise Conflict("a payment of one of our gifts does not name its attempt")
    return AttemptId(parse_id(payment.attempt_reference))


def _facts(payment: PaymentState, gift: GiftRecord) -> PaymentFacts | None:
    kind = payment.method_kind or gift.method_kind
    if kind is None:
        return None
    return PaymentFacts(
        payment_ref=payment.payment_ref,
        method_kind=kind,
        payment_created_at=payment.created_at,
        # FIX-PHASE(webhooks): PaymentState.succeeded_at must be present for a succeeded
        # payment (providers fix); the created time is only the interim stand-in.
        succeeded_at=payment.succeeded_at or payment.created_at,
        amount_cents=payment.amount_cents,
        payment_method_id=gift.payment_method_id,
        funding=payment.funding,
        card_brand=payment.card_brand,
    )
