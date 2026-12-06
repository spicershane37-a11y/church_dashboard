# SPDX-License-Identifier: AGPL-3.0-or-later
"""Processor events: what P07 (``giving.webhooks``) provides (decision D15; review B1, M8).

**The address names the church and the account (review M8):**
``POST /hooks/<tenant uuid>/<provider_account uuid>``. The handler opens a ``tenant_tx`` for
that church **directly** (no slug lookup and no service scope) and gets the account with
``ProviderFactory.provider_for_account``, whatever its status, so events for a disabled or
replaced account are still verified with that account's own secret. An unknown church or
account answers 404 with the same body and timing as a bad signature answers 400. An event
whose ``livemode`` differs from the account's mode is refused.

**Applying an event.** Insert the ``provider_events`` row first (``(tenant_id, event_id)`` is
unique: a repeat stops here), fetch the object, then apply it through the owners' APIs in
the same transaction: checkout objects through ``CheckoutApi.complete_checkout``; payments
through ``LedgerApi.move_gift`` / ``finish_attempt`` (a payment for no gift of ours or for a
gift that already has a payment through ``record_unmatched_payment``); refunds, disputes and
returns through ``LedgerApi.record_adjustment``; fees (``charge.updated``) through
``ReconcileApi.observe_payment_fee``; payment methods through ``GiversApi``. If our own row is
not ready yet, the outcome is ``retry_later`` and the handler answers 503 so the processor
tries again.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Protocol

from giving.contracts.states import ProviderEventOutcome

if TYPE_CHECKING:
    from giving.core.ids import ProviderAccountId, TenantId

WEBHOOK_PATH: Final = "/hooks/{tenant_id}/{provider_account_id}"

EVENT_SET_ASIDE_AFTER_TRIES: Final = 10
"""An event that still cannot be applied after this many tries (a permanent ``ObjectGone``
at once) is finished ``failed``, an officer alert (``AlertCode.EVENT_FAILED``, subject the
event id) is queued in the same transaction, and catch-up moves past it: one event never pins
the cursor (decision 31, R1, R2; review webhooks F2, F3)."""


@dataclass(frozen=True, slots=True)
class WebhookReply:
    """What to answer the processor: 200 (applied, ignored, or a repeat), 400 (refused),
    404 (unknown church or account), 503 (try later)."""

    status_code: int
    outcome: ProviderEventOutcome | None


class WebhookApi(Protocol):
    """P07. Built with the pool, ``ProviderFactory``, ``Clock``, ``KeyVault`` and the other
    packages' APIs."""

    def receive(
        self,
        tenant_id: TenantId,
        account_id: ProviderAccountId,
        raw_body: bytes,
        headers: Mapping[str, str],
    ) -> WebhookReply:
        """Verify on the exact raw body, record, fetch, apply (module docstring). The body
        is never stored or logged.

        Order (decision 32): the signature is checked first with
        ``ProviderFactory.verifier_for_account`` (no key opened, nothing audited); only a
        verified event binds the account to act. A refused post writes nothing and leaves
        no audit row (it raises inside the transaction so nothing commits). I1 rate-limits
        unsigned posts per church and per address (``LimitPurpose.WEBHOOK_PER_CHURCH``,
        ``WEBHOOK_PER_ADDRESS``) before calling this, and answers 400 and 404 with identical
        bodies. An event of a kind we do not act on, or with no object id, is recorded
        ``skipped`` and answered 200. No database transaction is held open across a
        processor call (R5): record and claim, commit, fetch, then apply in a new transaction
        that re-locks the event row (review F8)."""
        ...

    def catch_up(self, tenant_id: TenantId) -> int:
        """Under ``LockName.EVENTS_CATCH_UP``: read ``list_events_since(events_cursor)`` for
        each of the church's non-pending accounts (one account that cannot be opened never
        stops the others; review F4), apply any event not yet recorded, and move
        ``provider_accounts.events_cursor`` and ``events_caught_up_at``. A ``retry_later``
        event holds the cursor only until ``EVENT_SET_ASIDE_AFTER_TRIES``; ``CursorExpired``
        resets the cursor and alerts. Visits suspended and closed churches (decision 28).
        Returns how many events it applied."""
        ...

    def settle_held(self, tenant_id: TenantId) -> int:
        """The retry of held payments (``StuckKind.HELD_ATTEMPT``; follow-ups note, item 4):
        for each held attempt due a look (at the next run after it was held, then once a
        day), read its payment, cancel it if it has taken no money, and apply what the
        processor answers as a payment event would be applied; a payment now final releases
        its item at once. Never creates a charge; no transaction open across a processor
        call (R5); each item isolated (R2). Returns how many items were released."""
        ...
