# SPDX-License-Identifier: AGPL-3.0-or-later
"""``WebhookApi`` (P07): receive, verify, record, de-duplicate and apply processor events,
and the catch-up job that fills in events that never arrived (``contracts.webhooks``).

**Finding the church.** Only from the address: ``/hooks/<tenant uuid>/<account uuid>``.
``receive`` opens ``tenant_tx`` for that church id directly and asks the factory for that
account of that church; row-level security means an account of another church is simply
not there (404), and an event signed with another account's secret fails verification
(400). Nothing in the body is used to choose the church.

**Order of work (decision 32, R5; review F5, F8).**

1. In a first transaction: check the signature on the exact raw bytes with
   ``ProviderFactory.verifier_for_account`` (no key opened, nothing audited). A refusal
   raises out of the transaction, so nothing it might have written commits. A repeat of a
   finished event is answered from our record. An event of a kind we do not act on, or
   with no object id, is recorded ``skipped`` (decision 31). Otherwise bind the account to
   act (``provider_for_account``: the key is opened and that is audited), refuse a test event
   on a live account and the reverse, and record the event (``(tenant_id, event_id)`` is
   unique: a repeat stops here). Commit.
2. With **no transaction open**, fetch the object from the processor.
3. In a new transaction, re-lock the event's row (a concurrent delivery may have finished
   it), apply inside a savepoint, and record the outcome. If the applier needs one more
   object (``NeedsFetch``), the savepoint is rolled back, the transaction ends, and step 2
   runs again for it.

**Nothing fails silently; one event never blocks the rest (R1, R2; review F2, F3).** An
event finished ``failed`` (the owners refused it, the object is gone, or it was still not
ready after ``EVENT_SET_ASIDE_AFTER_TRIES`` tries) queues an officer alert
(``AlertCode.EVENT_FAILED``, subject the event id) in the same transaction. The catch-up job
isolates each account (review F4): one that cannot be opened or listed is counted in
``stuck_items`` (alerted once it is set aside) and the others go on; an expired cursor is
reset and alerted.

**The body is never stored or logged** (decision D15): it is handed to ``verify_webhook``
and dropped. Log lines carry event ids, types and outcomes only.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Final, cast

from giving.contracts.email import AlertCode
from giving.contracts.ledger import AttemptStatus
from giving.contracts.provider import (
    CursorExpired,
    ObjectGone,
    PaymentStatus,
    ProviderError,
    ProviderEvent,
    ProviderObjectKind,
    WebhookRejected,
)
from giving.contracts.scheduler import ADVISORY_TRY_LOCK, LockName, lock_text
from giving.contracts.states import ProviderEventOutcome, ProviderMode
from giving.contracts.stuck import HELD_RETRIED_CODE, HELD_RETRY_EVERY, StuckKind
from giving.contracts.webhooks import EVENT_SET_ASIDE_AFTER_TRIES, WebhookReply
from giving.core.errors import ConfigError, GivingError, NotFound
from giving.core.ids import AttemptId, parse_id
from giving.db.stuck import StuckItems
from giving.db.tx import tenant_tx
from giving.webhooks import repository
from giving.webhooks.apply import (
    CANCEL,
    CHECKOUT,
    EVENT_OBJECT,
    METHOD,
    NOT_READY_GRACE,
    PAYMENT,
    CancelFailed,
    EventApplier,
    FetchKey,
    MethodUnreadable,
    NeedsFetch,
    RetryLater,
)

if TYPE_CHECKING:
    from giving.contracts.checkout import CheckoutApi
    from giving.contracts.email import EnqueueEmail
    from giving.contracts.givers import GiversApi
    from giving.contracts.ledger import LedgerApi
    from giving.contracts.provider import BoundProvider, ProviderFactory
    from giving.contracts.reconcile import ReconcileApi
    from giving.contracts.scheduler import SchedulerApi
    from giving.contracts.stuck import StuckItemsApi
    from giving.contracts.tenancy import TenancyApi
    from giving.contracts.vault import KeyVault
    from giving.contracts.webhooks import WebhookApi
    from giving.core.clock import Clock
    from giving.core.ids import ProviderAccountId, ProviderEventRowId, TenantId
    from giving.db.pool import Conn, Pool

log = logging.getLogger(__name__)

_O = ProviderEventOutcome

NOT_FOUND: Final = WebhookReply(status_code=404, outcome=None)
REFUSED: Final = WebhookReply(status_code=400, outcome=None)

SKIPPED_KINDS: Final = frozenset({ProviderObjectKind.OTHER, ProviderObjectKind.PAYOUT})
"""Events recorded ``skipped`` without fetching anything (decision 31): no object id, a kind
we do not act on, and payouts (P08 pulls payouts itself)."""

_UNLOCK: Final = "select pg_advisory_unlock(hashtextextended(%s, 0))"

_SUBJECT: Final = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
"""What ``contracts.email.dedupe_key_for`` accepts as one part of a key."""


def reply_for(outcome: ProviderEventOutcome) -> WebhookReply:
    """200 for an event we are finished with (applied, ignored, skipped, failed, or a
    repeat of one); 503 when our own record was not ready, so the processor sends it
    again."""
    if outcome in repository.FINAL_OUTCOMES:
        return WebhookReply(status_code=200, outcome=outcome)
    return WebhookReply(status_code=503, outcome=outcome)


def mode_matches(mode: ProviderMode | None, event: ProviderEvent) -> bool:
    """A live event only on a live account, a test event only on a test account (``None``:
    no such account)."""
    return mode is not None and event.livemode == (mode is ProviderMode.LIVE)


class _Refused(Exception):  # noqa: N818 - raised to leave the transaction without a commit
    def __init__(self, reply: WebhookReply) -> None:
        super().__init__(reply.status_code)
        self.reply = reply


class WebhookService:
    """Implements ``contracts.webhooks.WebhookApi``. Built once at start-up.

    ``scheduler`` is required (the wiring map; integration-seams 6.5): a failure learned late
    and a payment method the processor can no longer use go to it, the single owner of the
    retry and block rules (decision 7). Built without it, the service refuses to start
    (``ConfigError``) rather than meet such an event unable to handle it."""

    def __init__(
        self,
        *,
        pool: Pool,
        providers: ProviderFactory,
        clock: Clock,
        vault: KeyVault,
        ledger: LedgerApi,
        checkout: CheckoutApi,
        givers: GiversApi,
        reconcile: ReconcileApi,
        tenancy: TenancyApi,
        enqueue_email: EnqueueEmail,
        scheduler: SchedulerApi,
        stuck: StuckItemsApi | None = None,
        not_ready_grace: timedelta = NOT_READY_GRACE,
    ) -> None:
        if cast("object", scheduler) is None:  # past the type checker: refuse at start-up
            raise ConfigError("webhooks need the scheduler (late failures go through it)")
        self._pool = pool
        self._providers = providers
        self._clock = clock
        self._stuck: StuckItemsApi = stuck or StuckItems()
        self._ledger = ledger
        self._applier = EventApplier(
            ledger=ledger,
            checkout=checkout,
            givers=givers,
            reconcile=reconcile,
            tenancy=tenancy,
            enqueue_email=enqueue_email,
            vault=vault,
            scheduler=scheduler,
            not_ready_grace=not_ready_grace,
            stuck=self._stuck,
        )

    # --- Receiving --------------------------------------------------------------------------

    def receive(
        self,
        tenant_id: TenantId,
        account_id: ProviderAccountId,
        raw_body: bytes,
        headers: Mapping[str, str],
    ) -> WebhookReply:
        """Verify on the exact raw body, record, fetch, apply (module docstring)."""
        try:
            with tenant_tx(self._pool, tenant_id) as conn:
                try:
                    verifier = self._providers.verifier_for_account(tenant_id, conn, account_id)
                except NotFound:
                    raise _Refused(NOT_FOUND) from None
                try:
                    event = verifier.verify_webhook(raw_body, headers)
                except WebhookRejected:
                    log.info("webhook refused: verification failed")
                    raise _Refused(REFUSED) from None
                if not repository.storable(event):
                    log.info("webhook refused: event %s cannot be recorded", event.event_id)
                    raise _Refused(REFUSED)
                if not mode_matches(repository.account_mode(conn, account_id), event):
                    log.info("webhook refused: event %s is of the other mode", event.event_id)
                    raise _Refused(REFUSED)
                claimed = self._claim(conn, tenant_id, account_id, event)
                if isinstance(claimed, ProviderEventOutcome):
                    return reply_for(claimed)
                # Only now is the key opened, to act on a verified event (decision 32).
                bound = self._providers.provider_for_account(tenant_id, conn, account_id)
        except _Refused as refused:
            return refused.reply
        return reply_for(self._fetch_and_apply(tenant_id, bound, event, claimed))

    def _claim(
        self,
        conn: Conn,
        tenant_id: TenantId,
        account_id: ProviderAccountId,
        event: ProviderEvent,
    ) -> ProviderEventOutcome | repository.RecordedEvent:
        """Record the event (step 1). Its outcome if it is finished already (a repeat), or
        an event we do not act on, finished ``skipped`` here; else its locked row."""
        now = self._clock.now()
        recorded = repository.claim_event(
            conn, tenant_id=tenant_id, account_id=account_id, event=event, received_at=now
        )
        if recorded.outcome in repository.FINAL_OUTCOMES:
            log.info("webhook event %s repeated (%s)", event.event_id, recorded.outcome)
            return recorded.outcome
        if event.object_kind in SKIPPED_KINDS:
            repository.finish_event(conn, recorded.row_id, _O.SKIPPED, at=now)
            log.info("webhook event %s (%s): skipped", event.event_id, event.type)
            return _O.SKIPPED
        return recorded

    def _fetch_and_apply(
        self,
        tenant_id: TenantId,
        bound: BoundProvider,
        event: ProviderEvent,
        claimed: repository.RecordedEvent,
    ) -> ProviderEventOutcome:
        """Steps 2 and 3 of the module docstring. Returns the event's outcome."""
        subject = alert_subject(event.event_id, claimed.row_id)
        fetched: dict[FetchKey, object] = {}
        need: FetchKey = (EVENT_OBJECT, event.object_ref)
        while True:
            failure = self._fetch(bound, event, need, fetched)
            with tenant_tx(self._pool, tenant_id) as conn:
                row = repository.lock_event(conn, claimed.row_id)
                if row.outcome in repository.FINAL_OUTCOMES:
                    return row.outcome
                outcome = failure
                if outcome is None:
                    try:
                        with conn.transaction():
                            outcome = self._applier.apply(
                                conn,
                                bound,
                                event,
                                fetched=fetched,
                                subject=subject,
                                now=self._clock.now(),
                            )
                    except NeedsFetch as more:
                        need = more.key
                        continue
                    except RetryLater:
                        outcome = _O.RETRY_LATER
                    except GivingError as exc:
                        outcome = _outcome_of(event, exc)
                outcome = self._finish(conn, row, outcome, subject)
            log.info("webhook event %s (%s): %s", event.event_id, event.type, outcome)
            return outcome

    @staticmethod
    def _fetch(
        bound: BoundProvider,
        event: ProviderEvent,
        key: FetchKey,
        fetched: dict[FetchKey, object],
    ) -> ProviderEventOutcome | None:
        """Fetch one object with no transaction open; the outcome if that failed."""
        kind, ref = key
        provider = bound.provider
        try:
            if kind == EVENT_OBJECT:
                fetched[key] = provider.fetch_event_object(event)
            elif kind == CHECKOUT:
                fetched[key] = provider.fetch_checkout(ref)
            elif kind == CANCEL:
                try:
                    fetched[key] = provider.cancel_payment(ref)
                except ProviderError as exc:
                    # Not known to be canceled: the payment may still take money (R3).
                    fetched[key] = CancelFailed(type(exc).__name__.lower())
            elif kind == METHOD:
                try:
                    fetched[key] = provider.fetch_payment_method(ref)
                except ProviderError as exc:
                    # The money is recorded whatever the method does (P05, R4).
                    fetched[key] = MethodUnreadable(type(exc).__name__.lower())
            else:
                fetched[key] = provider.fetch_payment(ref)
        except ProviderError as exc:
            return _outcome_of(event, exc)
        return None

    def _finish(
        self,
        conn: Conn,
        row: repository.RecordedEvent,
        outcome: ProviderEventOutcome,
        subject: str,
    ) -> ProviderEventOutcome:
        """Record one try's outcome. A try that would be the ``EVENT_SET_ASIDE_AFTER_TRIES``-th
        to wait finishes ``failed`` instead; every ``failed`` is alerted (R1, R2)."""
        at = self._clock.now()
        if outcome is _O.RETRY_LATER and row.tries + 1 >= EVENT_SET_ASIDE_AFTER_TRIES:
            log.warning("webhook event: still not applicable after its tries; set aside")
            outcome = _O.FAILED
        if outcome is _O.FAILED:
            self._applier.alert(conn, AlertCode.EVENT_FAILED, subject, at=at)
        repository.finish_event(conn, row.row_id, outcome, at=at)
        return outcome

    # --- Catching up ------------------------------------------------------------------------

    def catch_up(self, tenant_id: TenantId) -> int:
        """Under ``LockName.EVENTS_CATCH_UP`` for the church: for each of its non-pending
        accounts read the processor's events after ``events_cursor``, oldest first, and
        process each as if it had arrived (a recorded one is a repeat and changes nothing).
        The cursor moves past each finished event. It stops at an event whose outcome is
        ``retry_later``, so that event is read again next time, until its tries run out and
        it is finished ``failed`` (then the cursor moves on). Each account is isolated: one
        that fails is counted in ``stuck_items`` and the rest go on. Returns how many events
        this call applied. If another worker holds the lock it returns 0 at once."""
        name = lock_text(LockName.EVENTS_CATCH_UP, tenant_id)
        with self._pool.connection() as lock_conn:
            held = lock_conn.execute(ADVISORY_TRY_LOCK, (name,)).fetchone()
            if held is None or not held[0]:
                log.info("events catch-up already running for a church; not starting another")
                return 0
            try:
                with tenant_tx(self._pool, tenant_id) as conn:
                    accounts = repository.accounts(conn)
                return sum(
                    self._catch_up_isolated(tenant_id, account_id, cursor)
                    for account_id, cursor in accounts
                )
            finally:
                lock_conn.execute(_UNLOCK, (name,))

    def _catch_up_isolated(
        self, tenant_id: TenantId, account_id: ProviderAccountId, cursor: str | None
    ) -> int:
        """One account; its failure is counted and alerted, never raised (review F4)."""
        subject = str(account_id)
        try:
            applied = self._catch_up_account(tenant_id, account_id, cursor)
        except GivingError as exc:
            code = type(exc).__name__.lower()
            log.warning("events catch-up: an account failed (%s)", type(exc).__name__)
            with tenant_tx(self._pool, tenant_id) as conn:
                now = self._clock.now()
                state = self._stuck.record_failure(
                    conn,
                    kind=StuckKind.EVENTS_CATCH_UP,
                    subject_id=subject,
                    error_code=code,
                    at=now,
                )
                if state.newly_set_aside:
                    self._applier.alert(conn, AlertCode.ITEM_SET_ASIDE, subject, at=now)
            return 0
        with tenant_tx(self._pool, tenant_id) as conn:
            self._stuck.resolve(
                conn, kind=StuckKind.EVENTS_CATCH_UP, subject_id=subject, at=self._clock.now()
            )
        return applied

    def _catch_up_account(
        self, tenant_id: TenantId, account_id: ProviderAccountId, cursor: str | None
    ) -> int:
        with tenant_tx(self._pool, tenant_id) as conn:
            bound = self._providers.provider_for_account(tenant_id, conn, account_id)
        try:
            events = list(bound.provider.list_events_since(cursor))
        except CursorExpired:
            log.warning("events catch-up: the processor no longer keeps our place; restarting")
            cursor = None
            with tenant_tx(self._pool, tenant_id) as conn:
                repository.set_cursor(conn, account_id, None, caught_up_at=None)
                self._applier.alert(
                    conn, AlertCode.EVENT_FAILED, str(account_id), at=self._clock.now()
                )
            events = list(bound.provider.list_events_since(None))
        applied = 0
        for event in events:
            if not repository.storable(event):
                log.warning("events catch-up: an event cannot be recorded; passed over")
                with tenant_tx(self._pool, tenant_id) as conn:
                    self._applier.alert(
                        conn, AlertCode.EVENT_FAILED, str(account_id), at=self._clock.now()
                    )
                continue
            outcome: ProviderEventOutcome | None = _O.IGNORED
            if mode_matches(bound.mode, event):
                outcome = self._catch_up_event(tenant_id, bound, event)
            if outcome is _O.RETRY_LATER:
                return applied
            cursor = event.event_id
            with tenant_tx(self._pool, tenant_id) as conn:
                repository.set_cursor(conn, account_id, cursor, caught_up_at=None)
            if outcome is _O.APPLIED:
                applied += 1
        with tenant_tx(self._pool, tenant_id) as conn:
            repository.set_cursor(conn, account_id, cursor, caught_up_at=self._clock.now())
        return applied

    # --- Held payments, asked about again (follow-ups note, item 4) ------------------------

    def settle_held(self, tenant_id: TenantId) -> int:
        """For every held attempt of the church due a look (``StuckItemsApi.due_again``: one
        not asked about since it was held, at the next run; then once a day), ask the
        processor for its payment's truth and retry the cancel if it has taken no money, then
        apply that truth as a payment event would be applied. **Never creates a charge**: it
        only reads and cancels. A payment now final releases its item at once (canceled: the
        attempt is closed failed, freeing its gift; taken: the money is recorded, R4). One
        still not final stays held and alerted by the daily self-check (R1, R3). Each item in
        its own transactions, no transaction open across a processor call (R5), one failing
        never stopping the rest (R2). Returns how many items were released."""
        now = self._clock.now()
        with tenant_tx(self._pool, tenant_id) as conn:
            due = self._stuck.due_again(
                conn,
                kind=StuckKind.HELD_ATTEMPT,
                retried_code=HELD_RETRIED_CODE,
                retried_before=now - HELD_RETRY_EVERY,
            )
        released = 0
        for subject in due:
            try:
                released += self._settle_one(tenant_id, subject)
            except GivingError as exc:
                log.warning("held payment: asking again failed (%s)", type(exc).__name__)
                self._still_held(tenant_id, subject)
        return released

    def _settle_one(self, tenant_id: TenantId, subject: str) -> bool:
        attempt_id = AttemptId(parse_id(subject))
        now = self._clock.now()
        with tenant_tx(self._pool, tenant_id) as conn:
            attempt = self._ledger.get_attempt(conn, attempt_id)
            if attempt.status not in _STILL_HELD:
                self._stuck.resolve(conn, kind=StuckKind.HELD_ATTEMPT, subject_id=subject, at=now)
                return True
            if attempt.payment_ref is None:  # nothing to ask about: a person must look
                self._mark_retried(conn, subject, now)
                return False
            gift = self._ledger.get_gift(conn, attempt.gift_id)
            bound = self._providers.provider_for_account(tenant_id, conn, gift.provider_account_id)
        ref = attempt.payment_ref
        payment = bound.provider.fetch_payment(ref)
        fetched: dict[FetchKey, object] = {(PAYMENT, ref): payment}
        if payment.status in _NOT_TAKEN:
            try:
                payment = bound.provider.cancel_payment(ref)
                fetched[(CANCEL, ref)] = payment
            except ProviderError as exc:
                fetched[(CANCEL, ref)] = CancelFailed(type(exc).__name__.lower())
        with tenant_tx(self._pool, tenant_id) as conn:
            try:
                with conn.transaction():
                    self._applier.apply_payment(
                        conn, bound, payment, fetched=fetched, subject=subject, now=now
                    )
            except NeedsFetch:
                # Only a gift still on its hosted page, or a refund, needs more; a held
                # gift is neither. Left held for tomorrow rather than guessed at.
                log.warning("held payment: its state needs more than the payment; still held")
                self._mark_retried(conn, subject, now)
                return False
            if self._ledger.get_attempt(conn, attempt_id).status in _STILL_HELD:
                self._mark_retried(conn, subject, now)
                return False
            self._stuck.resolve(conn, kind=StuckKind.HELD_ATTEMPT, subject_id=subject, at=now)
            return True

    def _mark_retried(self, conn: Conn, subject: str, now: datetime) -> None:
        self._stuck.set_aside_now(
            conn,
            kind=StuckKind.HELD_ATTEMPT,
            subject_id=subject,
            error_code=HELD_RETRIED_CODE,
            at=now,
        )

    def _still_held(self, tenant_id: TenantId, subject: str) -> None:
        with tenant_tx(self._pool, tenant_id) as conn:
            self._mark_retried(conn, subject, self._clock.now())

    def _catch_up_event(
        self, tenant_id: TenantId, bound: BoundProvider, event: ProviderEvent
    ) -> ProviderEventOutcome | None:
        """Record and apply one listed event: its outcome, or ``None`` for an event already
        finished (a repeat, or one we skip), so it is not counted as applied again."""
        with tenant_tx(self._pool, tenant_id) as conn:
            claimed = self._claim(conn, tenant_id, bound.account_id, event)
        if isinstance(claimed, ProviderEventOutcome):
            return None
        return self._fetch_and_apply(tenant_id, bound, event, claimed)


_STILL_HELD: Final = frozenset({AttemptStatus.REQUIRES_ACTION, AttemptStatus.PROCESSING})
_NOT_TAKEN: Final = frozenset({PaymentStatus.FAILED, PaymentStatus.REQUIRES_ACTION})


def alert_subject(event_id: str, row_id: ProviderEventRowId) -> str:
    """The subject of an event's alerts: the event id (``contracts.webhooks``), or our row's
    id when the processor's id would not fit an alert's de-duplication key (so the alert can
    never be what fails)."""
    return event_id if _SUBJECT.match(event_id) else str(row_id)


def _outcome_of(event: ProviderEvent, exc: GivingError) -> ProviderEventOutcome:
    """What a refusal or a failed fetch means for the event: an object the processor will
    never give us is final at once (``ObjectGone``); any other processor error may pass, so
    try later; the owners' refusal is final (review F2)."""
    if isinstance(exc, ObjectGone):
        log.warning("webhook event %s: the processor has no such object", event.event_id)
        return _O.FAILED
    if isinstance(exc, ProviderError):
        log.info("webhook event %s: processor call failed (%s)", event.event_id, type(exc).__name__)
        return _O.RETRY_LATER
    log.warning("webhook event %s failed: %s", event.event_id, type(exc).__name__)
    return _O.FAILED


if TYPE_CHECKING:

    def _implements_the_contract(service: WebhookService) -> WebhookApi:
        """mypy proves ``WebhookService`` matches ``contracts.webhooks.WebhookApi``."""
        return service
