# SPDX-License-Identifier: AGPL-3.0-or-later
"""``WebhookApi`` (P07): receive, verify, record, de-duplicate and apply processor events,
and the catch-up job that fills in events that never arrived (``contracts.webhooks``).

**Finding the church.** Only from the address: ``/hooks/<tenant uuid>/<account uuid>``.
``receive`` opens ``tenant_tx`` for that church id directly and asks the factory for that
account of that church; row-level security means an account of another church is simply
not there (404), and an event signed with another account's secret fails verification
(400). Nothing in the body is used to choose the church.

**Order of work in one transaction.** Verify on the exact raw bytes (there is no way to
skip it) -> refuse a test event on a live account and the reverse -> insert the
``provider_events`` row (a repeat stops here) -> fetch and apply inside a savepoint -> record
the outcome. If applying fails, the savepoint is rolled back, so the event row records the
outcome and nothing half-done is kept.

**The body is never stored or logged** (decision D15): it is handed to ``verify_webhook``
and dropped. Log lines carry event ids, types and outcomes only.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import timedelta
from typing import TYPE_CHECKING, Final

from giving.contracts.provider import ProviderError, ProviderEvent, WebhookRejected
from giving.contracts.scheduler import ADVISORY_TRY_LOCK, LockName, lock_text
from giving.contracts.states import ProviderEventOutcome, ProviderMode
from giving.contracts.webhooks import WebhookReply
from giving.core.errors import GivingError, NotFound
from giving.db.tx import tenant_tx
from giving.webhooks import repository
from giving.webhooks.apply import NOT_READY_GRACE, EventApplier, RetryLater

if TYPE_CHECKING:
    from giving.contracts.checkout import CheckoutApi
    from giving.contracts.email import EnqueueEmail
    from giving.contracts.givers import GiversApi
    from giving.contracts.ledger import LedgerApi
    from giving.contracts.provider import BoundProvider, ProviderFactory
    from giving.contracts.reconcile import ReconcileApi
    from giving.contracts.tenancy import TenancyApi
    from giving.contracts.vault import KeyVault
    from giving.contracts.webhooks import WebhookApi
    from giving.core.clock import Clock
    from giving.core.ids import ProviderAccountId, TenantId
    from giving.db.pool import Conn, Pool

log = logging.getLogger(__name__)

_O = ProviderEventOutcome

NOT_FOUND: Final = WebhookReply(status_code=404, outcome=None)
REFUSED: Final = WebhookReply(status_code=400, outcome=None)

_UNLOCK: Final = "select pg_advisory_unlock(hashtextextended(%s, 0))"


def reply_for(outcome: ProviderEventOutcome) -> WebhookReply:
    """200 for an event we are finished with (applied, ignored, failed, or a repeat of
    one); 503 when our own record was not ready, so the processor sends it again."""
    if outcome in repository.FINAL_OUTCOMES:
        return WebhookReply(status_code=200, outcome=outcome)
    return WebhookReply(status_code=503, outcome=outcome)


def mode_matches(bound: BoundProvider, event: ProviderEvent) -> bool:
    """A live event only on a live account, a test event only on a test account."""
    return event.livemode == (bound.mode is ProviderMode.LIVE)


class WebhookService:
    """Implements ``contracts.webhooks.WebhookApi``. Built once at start-up."""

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
        not_ready_grace: timedelta = NOT_READY_GRACE,
    ) -> None:
        self._pool = pool
        self._providers = providers
        self._clock = clock
        self._applier = EventApplier(
            ledger=ledger,
            checkout=checkout,
            givers=givers,
            reconcile=reconcile,
            tenancy=tenancy,
            enqueue_email=enqueue_email,
            vault=vault,
            not_ready_grace=not_ready_grace,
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
        with tenant_tx(self._pool, tenant_id) as conn:
            try:
                bound = self._providers.provider_for_account(tenant_id, conn, account_id)
            except NotFound:
                return NOT_FOUND
            try:
                event = bound.provider.verify_webhook(raw_body, headers)
            except WebhookRejected:
                log.info("webhook refused: verification failed")
                return REFUSED
            if not mode_matches(bound, event) or not repository.storable(event):
                log.info("webhook refused: event %s does not fit this account", event.event_id)
                return REFUSED
            outcome, _ = self._process(conn, tenant_id, bound, event)
        return reply_for(outcome)

    def _process(
        self, conn: Conn, tenant_id: TenantId, bound: BoundProvider, event: ProviderEvent
    ) -> tuple[ProviderEventOutcome, bool]:
        """Record then apply one verified, storable event. Returns its outcome and whether
        this call applied it (``False`` for a repeat of a finished event)."""
        now = self._clock.now()
        recorded = repository.claim_event(
            conn, tenant_id=tenant_id, account_id=bound.account_id, event=event, received_at=now
        )
        if recorded.outcome in repository.FINAL_OUTCOMES:
            log.info("webhook event %s repeated (%s)", event.event_id, recorded.outcome)
            return recorded.outcome, False
        try:
            with conn.transaction():
                outcome = self._applier.apply(conn, bound, event, now=now)
        except RetryLater:
            outcome = _O.RETRY_LATER
        except ProviderError as exc:
            log.info(
                "webhook event %s: processor fetch failed (%s)", event.event_id, type(exc).__name__
            )
            outcome = _O.RETRY_LATER
        except GivingError as exc:
            log.warning("webhook event %s failed: %s", event.event_id, type(exc).__name__)
            outcome = _O.FAILED
        repository.finish_event(conn, recorded.row_id, outcome, at=now)
        log.info("webhook event %s (%s): %s", event.event_id, event.type, outcome)
        return outcome, True

    # --- Catching up ------------------------------------------------------------------------

    def catch_up(self, tenant_id: TenantId) -> int:
        """Under ``LockName.EVENTS_CATCH_UP`` for the church: for each of its accounts read
        the processor's events after ``events_cursor``, oldest first, and process each as
        if it had arrived (a recorded one is a repeat and changes nothing). The cursor moves
        with each event, in that event's transaction. It stops at an event whose outcome is
        ``retry_later``, so that event is read again next time. Returns how many events this
        call applied. If another worker holds the lock it returns 0 at once."""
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
                    self._catch_up_account(tenant_id, account_id, cursor)
                    for account_id, cursor in accounts
                )
            finally:
                lock_conn.execute(_UNLOCK, (name,))

    def _catch_up_account(
        self, tenant_id: TenantId, account_id: ProviderAccountId, cursor: str | None
    ) -> int:
        with tenant_tx(self._pool, tenant_id) as conn:
            bound = self._providers.provider_for_account(tenant_id, conn, account_id)
        try:
            events = list(bound.provider.list_events_since(cursor))
        except ProviderError as exc:
            log.warning("events catch-up: listing failed for an account (%s)", type(exc).__name__)
            return 0
        applied = 0
        for event in events:
            if len(event.event_id) > repository.MAX_REF_LENGTH:
                log.warning("events catch-up: an event id is too long to keep; stopping")
                return applied
            with tenant_tx(self._pool, tenant_id) as conn:
                outcome, fresh = _O.IGNORED, False
                if mode_matches(bound, event) and repository.storable(event):
                    outcome, fresh = self._process(conn, tenant_id, bound, event)
                if outcome is _O.RETRY_LATER:
                    return applied
                repository.set_cursor(conn, account_id, event.event_id, caught_up_at=None)
            if fresh and outcome is _O.APPLIED:
                applied += 1
            cursor = event.event_id
        with tenant_tx(self._pool, tenant_id) as conn:
            repository.set_cursor(conn, account_id, cursor, caught_up_at=self._clock.now())
        return applied


if TYPE_CHECKING:

    def _implements_the_contract(service: WebhookService) -> WebhookApi:
        """mypy proves ``WebhookService`` matches ``contracts.webhooks.WebhookApi``."""
        return service
