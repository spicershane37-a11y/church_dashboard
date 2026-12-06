# SPDX-License-Identifier: AGPL-3.0-or-later
"""Applying one verified processor event through the packages that own the rows (P07).

**Fetch, never trust the message** (``docs/dev/package-contracts.md``, P07 "must never").
The event names an object; its current state is fetched from the processor and only that
state is applied. Because the state is current, events can arrive in any order, twice, or
not at all (the catch-up job fills gaps): applying an older event after a newer one applies
the same current state again, and every step below is a no-op when it has already happened.

**No processor call inside a transaction (R5, review F8).** The applier never calls the
processor. Everything it needs fetched is handed to it in ``fetched`` (the service fetches
with no transaction open); when it finds it needs something more (the checkout of a gift
still on its page, the payment a refund is about) it raises ``NeedsFetch``, the service
rolls the try back, fetches, and runs the applier again in a new transaction.

**Who writes what.** Nothing here writes a table. Checkouts go to
``CheckoutApi.complete_checkout`` (the one completion path); gifts and attempts to
``LedgerApi.move_gift`` / ``finish_attempt``; a payment that can be no gift's to
``LedgerApi.record_unmatched_payment`` and an officer alert; refunds, disputes and returns
to ``LedgerApi.record_adjustment``; fees to ``ReconcileApi.observe_payment_fee``; a payment
method's state to ``GiversApi.set_payment_method_status`` and
``SchedulerApi.block_schedules_using``; **a failure learned late to
``SchedulerApi.record_failure``, the single owner of the retry rules** (decision 7: this
package keeps none of its own); emails to ``enqueue_email``, in the same transaction.

**Not ready yet.** If the event is about something of ours that is not recorded yet (a
payment naming a gift we cannot see, a refund of a payment our books do not yet show as
succeeded), the applier raises ``RetryLater`` while the event is younger than the grace
period, so the processor sends it again. After the grace period it is not waiting for us:
a payment is recorded as unmatched, anything else fails (with an alert, R1).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Final

from giving.contracts.checkout import CheckoutReadAhead
from giving.contracts.email import AlertCode, Recipient, RecipientKind, TemplateKind
from giving.contracts.ledger import (
    ADJUSTMENT_SIGN,
    OPEN_ATTEMPT_STATUSES,
    AdjustmentKind,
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
    PaymentMethodState,
    PaymentState,
    PaymentStatus,
    ProviderObject,
    RefundState,
    RefundStatus,
)
from giving.contracts.reasons import GiftEventReason, UnmatchedReason
from giving.contracts.states import ProviderEventOutcome
from giving.contracts.stuck import HELD_ATTEMPT_CODE, MONEY_HELD_CODE, StuckKind
from giving.core.clock import local_date
from giving.core.errors import Conflict, GivingError, InvalidId, InvalidInput, NotFound
from giving.core.ids import AttemptId, GiftId, parse_id
from giving.core.money import Cents, SignedCents
from giving.db.stuck import stuck_items

if TYPE_CHECKING:
    from giving.contracts.checkout import CheckoutApi
    from giving.contracts.email import EnqueueEmail
    from giving.contracts.givers import GiversApi
    from giving.contracts.ledger import LedgerApi
    from giving.contracts.provider import BoundProvider, ProviderEvent
    from giving.contracts.reconcile import ReconcileApi
    from giving.contracts.scheduler import SchedulerApi
    from giving.contracts.stuck import StuckItemsApi
    from giving.contracts.tenancy import TenancyApi
    from giving.contracts.vault import KeyVault
    from giving.db.pool import Conn

log = logging.getLogger(__name__)

NOT_READY_GRACE: Final = timedelta(hours=1)
"""How long an event about something of ours that is not recorded yet is answered "try
later". Our own rows are written and committed before the processor is asked (M4), so a
real wait is seconds; an hour leaves a wide margin and stays well inside the processor's
own retries (Stripe: about three days)."""

FetchKey = tuple[str, str]
"""What the service fetches for the applier: ``("event", object_ref)`` (the event's own
object), ``("checkout", ref)``, ``("payment", ref)`` or ``("method", ref)`` (a completed
page's saved method, read ahead for P05 so it asks the processor nothing in our transaction:
R5), or ``("cancel", ref)``: a failed payment canceled at the processor before its attempt is
closed as failed (the payment's state afterwards, or ``CancelFailed``)."""

EVENT_OBJECT: Final = "event"
CHECKOUT: Final = "checkout"
PAYMENT: Final = "payment"
METHOD: Final = "method"
CANCEL: Final = "cancel"


@dataclass(frozen=True, slots=True)
class CancelFailed:
    """The processor did not confirm a cancel (its error code): the payment may still take
    the money, so its attempt is held (lead decision after I1-ops; R3)."""

    code: str


@dataclass(frozen=True, slots=True)
class MethodUnreadable:
    """A saved method the processor would not return (its error code). Completion records
    the money all the same and alerts (P05, R4)."""

    code: str


_O = ProviderEventOutcome
_SUCCEEDED = GiftStatus.SUCCEEDED
_USABLE_METHOD: Final = frozenset(
    {PaymentMethodStatus.ACTIVE, PaymentMethodStatus.PENDING_VERIFICATION}
)


class RetryLater(Exception):  # noqa: N818 - "raise RetryLater" reads plainly
    """Our own record is not ready yet: answer 503 so the processor tries again. Raised out
    of the apply savepoint, so nothing the attempt wrote is kept."""


class NeedsFetch(Exception):  # noqa: N818 - "raise NeedsFetch" reads plainly
    """The applier needs one more object from the processor. Raised out of the apply
    savepoint (nothing kept); the service fetches ``key`` with no transaction open and runs
    the applier again (R5)."""

    def __init__(self, key: FetchKey) -> None:
        super().__init__(f"needs the processor's {key[0]}")
        self.key = key


@dataclass(slots=True)
class _Ctx:
    """One event being applied, in one church's transaction."""

    conn: Conn
    bound: BoundProvider
    event: ProviderEvent | None  # None: a held payment's state read by the daily retry
    now: datetime
    fetched: dict[FetchKey, object]
    subject: str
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
        scheduler: SchedulerApi,
        not_ready_grace: timedelta = NOT_READY_GRACE,
        stuck: StuckItemsApi = stuck_items,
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
        self._scheduler = scheduler
        self._grace = not_ready_grace
        self._stuck = stuck

    # --- Entry point ------------------------------------------------------------------------

    def apply(
        self,
        conn: Conn,
        bound: BoundProvider,
        event: ProviderEvent,
        *,
        fetched: dict[FetchKey, object],
        subject: str,
        now: datetime,
    ) -> ProviderEventOutcome:
        """Apply the current state of the event's object (``fetched[("event", ref)]``).
        Returns ``applied`` or ``ignored``; raises ``NeedsFetch``, ``RetryLater``, or another
        ``GivingError`` (the owners refused: the event failed). ``subject`` names the event
        in any alert raised while applying it."""
        ctx = _Ctx(conn=conn, bound=bound, event=event, now=now, fetched=fetched, subject=subject)
        obj = self._fetched(ctx, EVENT_OBJECT, event.object_ref, ProviderObject)
        if obj.kind is not event.object_kind or obj.ref != event.object_ref:
            raise Conflict("the processor returned a different object than the event named")
        if obj.checkout is not None:
            return self._checkout_result(ctx, obj.checkout)
        if obj.payment is not None:
            return self._payment(ctx, obj.payment)
        if obj.refund is not None:
            return self._refund(ctx, obj.refund)
        if obj.dispute is not None:
            return self._dispute(ctx, obj.dispute)
        if obj.payment_method is not None:
            return self._payment_method(ctx, obj.payment_method)
        # Payouts and objects without an id are recorded ``skipped`` before anything is
        # fetched (decision 31); one that reaches here changes nothing.
        return _O.IGNORED

    def alert(self, conn: Conn, code: AlertCode, subject_id: str, *, at: datetime) -> None:
        """Queue one officer alert, one per (code, subject, church day) (R1)."""
        zone = self._tenancy.get_settings(conn).time_zone
        self._enqueue(
            conn,
            kind=TemplateKind.OFFICER_ALERT,
            recipient=Recipient(kind=RecipientKind.OFFICERS),
            params={
                "alert": code.value,
                "subject_id": subject_id,
                "day": local_date(at, zone).isoformat(),
            },
            vault=self._vault,
            at=at,
        )

    @staticmethod
    def _fetched[T](ctx: _Ctx, kind: str, ref: str, of: type[T]) -> T:
        found = ctx.fetched.get((kind, ref))
        if found is None:
            raise NeedsFetch((kind, ref))
        if not isinstance(found, of):
            raise Conflict("the processor returned another kind of object than asked for")
        return found

    # --- Checkouts --------------------------------------------------------------------------

    def _checkout_result(self, ctx: _Ctx, result: CheckoutResult) -> ProviderEventOutcome:
        if result.status is CheckoutStatus.OPEN:
            return _O.IGNORED
        self._complete_checkout(ctx, result)
        return _O.APPLIED

    def _complete_checkout(self, ctx: _Ctx, result: CheckoutResult) -> None:
        read_ahead = self._read_ahead(ctx, result)
        try:
            self._checkout.complete_checkout(ctx.conn, result, at=ctx.now, read_ahead=read_ahead)
        except NotFound:
            self._not_ready(ctx)
            raise

    def _read_ahead(self, ctx: _Ctx, result: CheckoutResult) -> CheckoutReadAhead:
        """The completed page's payment and saved method, fetched by the service with no
        transaction open (``NeedsFetch``), so P05 asks the processor nothing here (R5). A
        payment that reads ``failed`` is not final: it is canceled first (also by the
        service), and P05 is handed its state afterwards, ``canceled`` or the money taken
        after all; if the cancel is not confirmed it is handed still ``failed`` and P05 holds
        its attempt (lead decision after I1-ops; R3)."""
        if result.status is not CheckoutStatus.COMPLETE:
            return CheckoutReadAhead()
        payment = (
            None
            if result.payment_ref is None
            else self._fetched(ctx, PAYMENT, result.payment_ref, PaymentState)
        )
        if payment is not None and payment.status is PaymentStatus.FAILED:
            canceled = self._fetched_cancel(ctx, payment.payment_ref)
            if isinstance(canceled, PaymentState):
                payment = canceled
        method_ref = result.payment_method_ref or (
            None if payment is None else payment.payment_method_ref
        )
        if method_ref is None:
            return CheckoutReadAhead(payment=payment)
        found = ctx.fetched.get((METHOD, method_ref))
        if isinstance(found, MethodUnreadable):
            return CheckoutReadAhead(payment=payment, method_error=found.code)
        method = self._fetched(ctx, METHOD, method_ref, PaymentMethodState)
        return CheckoutReadAhead(payment=payment, method=method)

    # --- Payments ---------------------------------------------------------------------------

    def apply_payment(
        self,
        conn: Conn,
        bound: BoundProvider,
        payment: PaymentState,
        *,
        fetched: dict[FetchKey, object],
        subject: str,
        now: datetime,
    ) -> ProviderEventOutcome:
        """Apply a payment's current state read from the processor without an event: the
        daily retry of held payments (``WebhookService.settle_held``; follow-ups note, item
        4). The same rules as a payment event; ``NeedsFetch`` as for ``apply``."""
        ctx = _Ctx(conn=conn, bound=bound, event=None, now=now, fetched=fetched, subject=subject)
        return self._payment(ctx, payment)

    def _payment(self, ctx: _Ctx, payment: PaymentState) -> ProviderEventOutcome:
        outcome, _ = self._payment_and_gift(ctx, payment)
        self._release_if_final(ctx, payment)
        return outcome

    def _release_if_final(self, ctx: _Ctx, payment: PaymentState) -> None:
        """A held attempt (``StuckKind.HELD_ATTEMPT``) leaves the items set aside the moment
        the payment it waits on is final and recorded, not at the next daily self-check
        (follow-ups note, item 4)."""
        if payment.attempt_reference is None:
            return
        try:
            attempt = self._ledger.get_attempt(ctx.conn, _attempt_id(payment))
        except (InvalidId, NotFound):
            return
        if attempt.status in _STILL_HELD:
            return
        subject = str(attempt.id)
        if self._stuck.is_set_aside(ctx.conn, kind=StuckKind.HELD_ATTEMPT, subject_id=subject):
            self._stuck.resolve(
                ctx.conn, kind=StuckKind.HELD_ATTEMPT, subject_id=subject, at=ctx.now
            )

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
        # One rule for every gift, however it was found (contract-gaps 16, decision 6).
        refusal = _cannot_take(gift, payment)
        if refusal is not None:
            return self._unmatched(ctx, payment, gift.id, refusal), None
        return self._apply_payment(ctx, gift, payment)

    def _claimed_gift(self, ctx: _Ctx, payment: PaymentState) -> GiftRecord | None:
        """The gift the payment's own reference names, if it is one of ours on this
        account. ``RetryLater`` while a gift it names may not be committed yet."""
        if payment.reference is None:
            return self._gift_of_attempt(ctx, payment)
        try:
            gift_id = GiftId(parse_id(payment.reference))
        except InvalidId:
            return self._gift_of_attempt(ctx, payment)
        try:
            gift = self._ledger.get_gift(ctx.conn, gift_id)
        except NotFound:
            self._not_ready(ctx)
            return None
        if gift.provider_account_id != ctx.bound.account_id:
            return None
        return gift

    def _gift_of_attempt(self, ctx: _Ctx, payment: PaymentState) -> GiftRecord | None:
        """The gift of the attempt the payment names, when it names no gift we can read
        (fix-round-3 item 1: money carrying any of our own references is that gift's money,
        so its gift is never charged again). Never waits: the attempt is written before the
        processor is asked, so one we cannot see is not ours."""
        if payment.attempt_reference is None:
            return None
        try:
            attempt = self._ledger.get_attempt(ctx.conn, _attempt_id(payment))
        except (InvalidId, NotFound):
            return None
        gift = self._ledger.get_gift(ctx.conn, attempt.gift_id)
        if gift.provider_account_id != ctx.bound.account_id:
            return None
        return gift

    def _through_checkout(
        self, ctx: _Ctx, gift_id: GiftId, checkout_ref: str, payment: PaymentState
    ) -> GiftRecord | None:
        result = self._fetched(ctx, CHECKOUT, checkout_ref, CheckoutResult)
        if result.status is CheckoutStatus.OPEN:
            if payment.status in {PaymentStatus.SUCCEEDED, PaymentStatus.PROCESSING}:
                # Money moved but the page has not closed yet: it will, very soon.
                self._not_ready(ctx)
                raise Conflict("a payment was taken on a checkout that never completed")
            return None  # a failed try on an open page: the giver can try again there
        self._complete_checkout(ctx, result)
        return self._ledger.get_gift(ctx.conn, gift_id)

    def _unmatched(
        self,
        ctx: _Ctx,
        payment: PaymentState,
        claimed: GiftId | None,
        reason: UnmatchedReason,
    ) -> ProviderEventOutcome:
        """A payment that is no gift's. Recorded once it has taken money (contract-gaps
        16), with an alert to the officers whose subject is the unmatched row's id
        (contract-gaps 17); they refund it in the processor's dashboard if it was a
        mistake."""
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
        if new is None:
            return _O.IGNORED
        self.alert(ctx.conn, AlertCode.UNMATCHED_PAYMENT, str(new), at=ctx.now)
        if claimed is not None:
            self._hold(ctx, claimed)
        return _O.APPLIED

    def _hold(self, ctx: _Ctx, gift_id: GiftId) -> None:
        """Fix-round-3 item 1 (R3, R4): money that names a gift was recorded, but not as
        that gift. The gift is never tried again (the ledger and the database refuse a new
        attempt for it and for its schedule's due date). If it could still have been tried
        (it is not paid or cancelled), it is set aside for a person at once and the officers
        are told."""
        gift = self._ledger.get_gift(ctx.conn, gift_id)
        if gift.status in {GiftStatus.SUCCEEDED, GiftStatus.CANCELLED}:
            return
        subject = str(gift_id)
        if self._stuck.set_aside_now(
            ctx.conn,
            kind=StuckKind.MONEY_HELD,
            subject_id=subject,
            error_code=MONEY_HELD_CODE,
            at=ctx.now,
        ):
            self.alert(ctx.conn, AlertCode.MONEY_HELD, subject, at=ctx.now)

    def _apply_payment(
        self, ctx: _Ctx, gift: GiftRecord, payment: PaymentState
    ) -> tuple[ProviderEventOutcome, GiftRecord | None]:
        final_failure = False
        if payment.status is PaymentStatus.CANCELED:
            if self._close_canceled(ctx, gift, payment):
                return _O.APPLIED, gift
            if not self._canceled_while_processing(ctx, gift, payment):
                return _O.IGNORED, gift
            # A bank debit held while still processing (its failure could not be shown
            # canceled, ``_closed_first``) is canceled now: final, no money taken. It fails
            # as any late failure does, through the scheduler's rules (decision 7).
            payment = replace(
                payment,
                status=PaymentStatus.FAILED,
                failure_code=payment.failure_code or FailureCode.OTHER,
            )
            final_failure = True
        target = _target_for(payment)
        if target is None:  # pragma: no cover - every other status has a target
            return _O.IGNORED, gift
        if (
            not final_failure
            and target.gift_status is not gift.status
            and self._would_free(ctx, gift, payment)
        ):
            closed = self._closed_first(ctx, payment, target)
            if closed is None:
                return _O.APPLIED, gift  # held as it is, and alerted
            payment, target = closed
        changed = False
        if gift.status is not target.gift_status:
            attempt = self._finish_attempt(ctx, gift, payment, target.outcome)
            if attempt is None and target.gift_status is _SUCCEEDED:
                # Money taken on an attempt that is no longer open (or that the ledger would
                # not finish). If an attempt of the gift is open, this payment cannot be the
                # gift's now (review F9).
                latest = self._ledger.latest_attempt(ctx.conn, gift.id)
                if latest is not None and latest.status in OPEN_ATTEMPT_STATUSES:
                    reason = UnmatchedReason.DUPLICATE_PAYMENT
                    return self._unmatched(ctx, payment, gift.id, reason), None
                if gift.status is not GiftStatus.FAILED and self._not_sent(ctx, payment):
                    # Money through an attempt we hold as never sent, on a gift that is not
                    # closed: it cannot be the gift's through that attempt (the gift may
                    # still be charged by its own rules). Recorded and alerted (R4, R1).
                    reason = UnmatchedReason.DUPLICATE_PAYMENT
                    return self._unmatched(ctx, payment, gift.id, reason), None
            # A failure or a still-processing state is applied only through the attempt it
            # belongs to: an old attempt's late news must not move a gift a newer attempt
            # has already moved on. Money taken is applied whatever the attempt's state.
            if attempt is not None or target.gift_status is _SUCCEEDED:
                late = (
                    attempt is None
                    and gift.status is GiftStatus.FAILED
                    and self._not_sent(ctx, payment)
                )
                gift = self._ledger.move_gift(
                    ctx.conn,
                    gift.id,
                    target.gift_status,
                    reason=target.reason,
                    at=ctx.now,
                    zone=self._zone(ctx),
                    attempt_id=_attempt_id(payment),
                    provider_event_id=None if ctx.event is None else ctx.event.event_id,
                    payment=_facts(payment, gift) if target.gift_status is _SUCCEEDED else None,
                )
                changed = True
                self._after_move(ctx, gift, target, attempt)
                if late:
                    # Fix-round-2 C2: money on a gift closed "outcome never confirmed" is
                    # recorded (R4, above, with the processor's own date) and the officers
                    # are told; nothing is charged again.
                    self.alert(ctx.conn, AlertCode.LATE_MONEY_RECORDED, str(gift.id), at=ctx.now)
        if gift.status is GiftStatus.SUCCEEDED and payment.status is PaymentStatus.SUCCEEDED:
            changed = self._after_success(ctx, gift, payment) or changed
        return (_O.APPLIED if changed else _O.IGNORED), gift

    def _finish_attempt(
        self, ctx: _Ctx, gift: GiftRecord, payment: PaymentState, outcome: AttemptOutcome
    ) -> AttemptRecord | None:
        """Finish the payment's attempt if it is still open; ``None`` if it is not (it was
        finished before, or the ledger refuses this outcome for it).

        The attempt is read first (``LedgerApi.get_attempt``, review F13) rather than
        inferred from ``finish_attempt``'s answer. It must be one of this gift's: another
        gift's attempt is never touched. The call runs in its own savepoint so a refusal
        leaves the transaction usable."""
        attempt_id = _attempt_id(payment)
        try:
            found = self._ledger.get_attempt(ctx.conn, attempt_id)
        except NotFound:
            self._not_ready(ctx)
            raise
        if found.gift_id != gift.id:
            raise Conflict("the payment's attempt belongs to another gift")
        if found.status not in OPEN_ATTEMPT_STATUSES:
            return None
        try:
            with ctx.conn.transaction():
                return self._ledger.finish_attempt(ctx.conn, attempt_id, outcome, at=ctx.now)
        except Conflict:
            return None

    def _not_sent(self, ctx: _Ctx, payment: PaymentState) -> bool:
        """Whether this payment's attempt is closed ``not_sent`` (on a ``failed`` gift: the
        charge closed "outcome never confirmed", whose money the ledger then records through
        it; fix-round-2 C2)."""
        return self._ledger.get_attempt(ctx.conn, _attempt_id(payment)).status is (
            AttemptStatus.NOT_SENT
        )

    def _would_free(self, ctx: _Ctx, gift: GiftRecord, payment: PaymentState) -> bool:
        """Whether this event would close an open attempt of the gift as failed: a failed
        payment, which is not final at the processor (it can still be confirmed and take the
        money), naming an open attempt of this gift."""
        if payment.status is not PaymentStatus.FAILED or payment.attempt_reference is None:
            return False
        try:
            attempt = self._ledger.get_attempt(ctx.conn, _attempt_id(payment))
        except NotFound:
            return False  # not ready: the ordinary path answers "try later"
        return attempt.gift_id == gift.id and attempt.status in OPEN_ATTEMPT_STATUSES

    def _closed_first(
        self, ctx: _Ctx, payment: PaymentState, target: _Target
    ) -> tuple[PaymentState, _Target] | None:
        """Lead decision after I1-ops: an attempt is closed as failed, freeing its gift for a
        retry with a new payment, only once its payment is final and took no money. The
        payment is canceled at the processor first (by the service, with no transaction
        open: R5). Canceled: the failure stands. It took (or is taking) the money after all:
        that state is applied (R4). Not shown canceled: the attempt is held and alerted (R1),
        and nothing retries (R3): one not yet answered becomes ``requires_action`` (it blocks
        a new attempt, ledger M2; its gift failed); one already ``processing`` (a bank debit)
        stays so, with its gift, since its money may still arrive (``None``)."""
        state = self._fetched_cancel(ctx, payment.payment_ref)
        if isinstance(state, PaymentState):
            if state.status is PaymentStatus.CANCELED:
                return payment, target
            if state.status in {PaymentStatus.SUCCEEDED, PaymentStatus.PROCESSING}:
                return state, _present_target(state)
        attempt_id = _attempt_id(payment)
        # Listed as set aside until the payment is final, so the daily self-check counts it
        # (R1, migration 0005), and alerted now.
        self._stuck.set_aside_now(
            ctx.conn,
            kind=StuckKind.HELD_ATTEMPT,
            subject_id=str(attempt_id),
            error_code=HELD_ATTEMPT_CODE,
            at=ctx.now,
        )
        self.alert(ctx.conn, AlertCode.ITEM_SET_ASIDE, str(attempt_id), at=ctx.now)
        if self._ledger.get_attempt(ctx.conn, attempt_id).status is AttemptStatus.PROCESSING:
            return None
        held = AttemptOutcome(
            AttemptStatus.REQUIRES_ACTION,
            payment_ref=payment.payment_ref,
            failure_code=payment.failure_code or FailureCode.OTHER,
            processor_code=payment.processor_code,
        )
        return payment, _Target(GiftStatus.FAILED, held, GiftEventReason.PAYMENT_FAILED)

    @staticmethod
    def _fetched_cancel(ctx: _Ctx, ref: str) -> PaymentState | CancelFailed:
        found = ctx.fetched.get((CANCEL, ref))
        if found is None:
            raise NeedsFetch((CANCEL, ref))
        if not isinstance(found, PaymentState | CancelFailed):
            raise Conflict("the processor returned another kind of object than asked for")
        return found

    def _close_canceled(self, ctx: _Ctx, gift: GiftRecord, payment: PaymentState) -> bool:
        """The processor canceled a payment that needed the giver (or that we held): it can
        never take money now, so its attempt, ended ``requires_action``, records the failure
        it ended with (migration 0004), and the payment no longer blocks a retry. Its gift
        failed then; nothing else changes. Only this gift's attempt, carrying this very
        payment, is moved; any other canceled payment changes nothing."""
        if payment.attempt_reference is None:
            return False
        try:
            attempt = self._ledger.get_attempt(ctx.conn, _attempt_id(payment))
        except NotFound:
            return False
        if not (
            attempt.gift_id == gift.id
            and attempt.status is AttemptStatus.REQUIRES_ACTION
            and attempt.payment_ref == payment.payment_ref
        ):
            return False
        outcome = AttemptOutcome(
            AttemptStatus.FAILED,
            payment_ref=payment.payment_ref,
            failure_code=attempt.failure_code or FailureCode.OTHER,
        )
        self._ledger.finish_attempt(
            ctx.conn, attempt.id, outcome, at=ctx.now, expect=AttemptStatus.REQUIRES_ACTION
        )
        return True

    def _canceled_while_processing(
        self, ctx: _Ctx, gift: GiftRecord, payment: PaymentState
    ) -> bool:
        """Whether a canceled payment is the one a ``processing`` attempt of this gift
        carries (an attempt held while processing; follow-ups note, item 4)."""
        if payment.attempt_reference is None:
            return False
        try:
            attempt = self._ledger.get_attempt(ctx.conn, _attempt_id(payment))
        except NotFound:
            return False
        return (
            attempt.gift_id == gift.id
            and attempt.status is AttemptStatus.PROCESSING
            and attempt.payment_ref == payment.payment_ref
        )

    def _after_move(
        self,
        ctx: _Ctx,
        gift: GiftRecord,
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
            self._record_failure(ctx, gift, attempt, code)

    def _record_failure(
        self, ctx: _Ctx, gift: GiftRecord, attempt: AttemptRecord, code: FailureCode
    ) -> None:
        """A failure learned after we had moved on (a bank debit failing days later) goes to
        the scheduler, the single owner of the retry and block rules (decision 7, review
        F1/F6). Its side effects run in their own savepoint: a refusal there is alerted and
        never undoes the gift's move (R1, R4)."""
        try:
            with ctx.conn.transaction():
                self._scheduler.record_failure(ctx.conn, gift.id, attempt.id, code, at=ctx.now)
        except GivingError as exc:
            log.warning(
                "webhook %s: the retry rules refused a failed gift (%s)",
                ctx.subject,
                type(exc).__name__,
            )
            self.alert(ctx.conn, AlertCode.EVENT_FAILED, ctx.subject, at=ctx.now)

    def _after_success(self, ctx: _Ctx, gift: GiftRecord, payment: PaymentState) -> bool:
        """The fee (for the rate check, card payments only) and a return after success.
        True if a new return was recorded. A return the ledger refuses (more than is left
        after earlier refunds, review F11) is alerted; the gift's success stays."""
        if payment.method_kind is MethodKind.CARD and (
            payment.fee_cents is not None or payment.fee_billed_separately
        ):
            self._reconcile.observe_payment_fee(ctx.conn, payment, at=ctx.now)
        if not payment.returned_after_success:
            return False
        try:
            with ctx.conn.transaction():
                return self._adjust(
                    ctx,
                    gift,
                    AdjustmentKind.RETURN,
                    payment.amount_cents,
                    payment.payment_ref,
                    occurred_at=_occurred(ctx),
                )
        except Conflict:
            log.warning("webhook %s: the ledger refused a return", ctx.subject)
            self.alert(ctx.conn, AlertCode.EVENT_FAILED, ctx.subject, at=ctx.now)
            return False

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
                    occurred_at=_occurred(ctx),
                )
                or recorded
            )
        return _O.APPLIED if recorded else _O.IGNORED

    def _dispute(self, ctx: _Ctx, dispute: DisputeState) -> ProviderEventOutcome:
        """Only a dispute that took the money is booked (an inquiry takes none; review
        F10); its reversal only when it was won."""
        if not dispute.funds_withdrawn:
            return _O.IGNORED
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
                    occurred_at=_occurred(ctx),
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
            payment = self._fetched(ctx, PAYMENT, payment_ref, PaymentState)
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

    # --- Payment methods (contract-gaps 13) -------------------------------------------------

    def _payment_method(self, ctx: _Ctx, state: PaymentMethodState) -> ProviderEventOutcome:
        """A saved method's current state, status only: one the processor can no longer use
        (detached, expired) is blocked with its schedules; a bank account the processor has
        verified becomes active. A method we do not hold, or one already removed or
        blocked, changes nothing."""
        method = self._givers.payment_method_by_ref(ctx.conn, state.payment_method_ref)
        if method is None or method.status not in _USABLE_METHOD:
            return _O.IGNORED
        if not state.usable:
            self._givers.set_payment_method_status(
                ctx.conn, method.id, PaymentMethodStatus.BLOCKED, at=ctx.now
            )
            self._scheduler.block_schedules_using(ctx.conn, method.id, at=ctx.now)
            return _O.APPLIED
        if state.verified and method.status is PaymentMethodStatus.PENDING_VERIFICATION:
            self._givers.set_payment_method_status(
                ctx.conn, method.id, PaymentMethodStatus.ACTIVE, at=ctx.now
            )
            return _O.APPLIED
        return _O.IGNORED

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
        if ctx.event is not None and ctx.now - ctx.event.created_at < self._grace:
            raise RetryLater


# --- Pure rules -----------------------------------------------------------------------------


_STILL_HELD: Final = frozenset({AttemptStatus.REQUIRES_ACTION, AttemptStatus.PROCESSING})
"""An attempt in one of these, set aside as held, still waits on its payment."""


def _occurred(ctx: _Ctx) -> datetime:
    """When a correction happened: the event's time, or (read by the daily retry, with no
    event) the moment it was read."""
    return ctx.now if ctx.event is None else ctx.event.created_at


def _cannot_take(gift: GiftRecord, payment: PaymentState) -> UnmatchedReason | None:
    """Why this gift cannot be this payment's, or ``None`` (one rule for every caller,
    contract-gaps 16; decisions 5 and 6)."""
    if gift.status is GiftStatus.CANCELLED:
        return UnmatchedReason.GIFT_CANCELLED
    if gift.payment_ref is not None and gift.payment_ref != payment.payment_ref:
        return UnmatchedReason.DUPLICATE_PAYMENT
    if (
        gift.method_kind is not None
        and payment.method_kind is not None
        and gift.method_kind is not payment.method_kind
    ):
        return UnmatchedReason.METHOD_KIND_DIFFERS
    if payment.amount_cents != gift.total_cents:
        return UnmatchedReason.AMOUNT_DIFFERS
    return None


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


def _present_target(payment: PaymentState) -> _Target:
    target = _target_for(payment)
    if target is None:  # pragma: no cover - called only for a succeeded or processing payment
        raise InvalidInput("no target for this payment")
    return target


def _attempt_id(payment: PaymentState) -> AttemptId:
    """Our attempt id, which every payment we cause carries (P04 must never leave a payment
    without it). A payment of one of our gifts without it is refused."""
    if payment.attempt_reference is None:
        raise Conflict("a payment of one of our gifts does not name its attempt")
    return AttemptId(parse_id(payment.attempt_reference))


def _facts(payment: PaymentState, gift: GiftRecord) -> PaymentFacts | None:
    """The payment's facts for a move to ``succeeded``: the processor's own time of taking
    the money (decision 1; never our clock, never a stand-in)."""
    kind = payment.method_kind or gift.method_kind
    if kind is None:
        return None
    if payment.succeeded_at is None:
        raise InvalidInput("a succeeded payment must say when the money was taken")
    return PaymentFacts(
        payment_ref=payment.payment_ref,
        method_kind=kind,
        payment_created_at=payment.created_at,
        succeeded_at=payment.succeeded_at,
        amount_cents=payment.amount_cents,
        payment_method_id=gift.payment_method_id,
        funding=payment.funding,
        card_brand=payment.card_brand,
        fingerprint=payment.fingerprint,
    )
