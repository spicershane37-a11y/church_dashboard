# SPDX-License-Identifier: AGPL-3.0-or-later
"""Items that keep failing, and setting them aside (DECISIONS-AFTER-REVIEW R1, R2).

**R2: one stuck item never blocks the ones behind it.** Every sweep, catch-up and delivery loop
handles each item in its own transaction (or savepoint), and when an item fails it calls
``record_failure`` instead of raising out of the loop. After ``SET_ASIDE_AFTER_TRIES`` failures
the item is **set aside**: sweeps skip it (``is_set_aside``), and the caller queues an officer
alert (``AlertCode.ITEM_SET_ASIDE``, subject the item's id) in the same transaction, once,
when ``StuckState.newly_set_aside`` is true.

**R1: nothing fails silently.** The reconcile self-check counts set-aside items and reports
them every day until a person resolves them (``resolve``).

The table is ``stuck_items`` (migration 0002). Its one writer is ``giving.db.stuck``, a
shared module every package calls; no package writes the table itself.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Final, Protocol

if TYPE_CHECKING:
    from giving.db.pool import Conn

SET_ASIDE_AFTER_TRIES: Final = 5


class StuckKind(StrEnum):
    """What kind of thing is stuck; ``subject_id`` is our id (or the processor's) of it."""

    CHECKOUT_EXPIRY = "checkout_expiry"  # P05 expire_abandoned: a gift or schedule
    SCHEDULED_GIFT = "scheduled_gift"  # P06 the daily run: a gift
    UNKNOWN_ATTEMPT = "unknown_attempt"  # P06 the resolver: an attempt
    PROVIDER_EVENT = "provider_event"  # P07: an event id
    PAYOUT = "payout"  # P08 a payout reference
    OUTBOX_EMAIL = "outbox_email"  # P11: an outbox row
    STATEMENT = "statement"  # P11: a statement
    SIGN_IN_REQUEST = "sign_in_request"  # P09: a queued request
    EVENTS_CATCH_UP = "events_catch_up"  # P07 catch-up of one processor account (integration)
    PAYOUT_ACCOUNT = "payout_account"  # P08 a processor account whose payouts cannot be
    #                                    listed (its id; migration 0004, was PAYOUT "account:")
    OPS_JOB = "ops_job"  # I1 an operations job that failed for this church (the job's name)
    HELD_ATTEMPT = "held_attempt"  # an attempt kept blocking because its failed payment could
    #                                not be shown canceled (its id; migration 0005): set aside
    #                                at once, resolved by the self-check once it is final
    MONEY_HELD = "money_held"  # a gift money arrived for that could not be taken as it (an
    #                            unmatched payment naming it): set aside at once, never tried
    #                            again (fix-round-3 item 1, migration 0008); resolved when the
    #                            steward explains the payment


HELD_ATTEMPT_CODE: Final = "cancel_not_confirmed"
"""The error code of a ``HELD_ATTEMPT`` item: its payment failed and could not be shown
canceled at the processor, so it may still take the money."""

HELD_RETRIED_CODE: Final = "cancel_retried"
"""The error code of a ``HELD_ATTEMPT`` item the daily retry asked about and could not
release yet (``WebhookService.settle_held``; follow-ups note, item 4)."""

MONEY_HELD_CODE: Final = "money_arrived"
"""The error code of a ``MONEY_HELD`` item: money naming the gift arrived and was recorded
as an unmatched payment; nothing more is tried for that gift or due date."""

HELD_RETRY_EVERY: Final = timedelta(days=1)
"""How often the retry asks again about a held payment it could not release. One newly held
is asked about at the job's next run (hourly)."""


@dataclass(frozen=True, slots=True)
class StuckState:
    tries: int
    set_aside: bool
    newly_set_aside: bool  # this failure set it aside: alert now, once


@dataclass(frozen=True, slots=True)
class StuckItem:
    kind: StuckKind
    subject_id: str
    tries: int
    last_error_code: str
    first_failed_at: datetime
    set_aside_at: datetime | None


class StuckItemsApi(Protocol):
    """``giving.db.stuck``. Every function takes the church's ``tenant_tx``."""

    def record_failure(
        self, conn: Conn, *, kind: StuckKind, subject_id: str, error_code: str, at: datetime
    ) -> StuckState:
        """Count one failure of the item (``error_code``: a code such as an exception's class
        name in lower case, never a message)."""
        ...

    def is_set_aside(self, conn: Conn, *, kind: StuckKind, subject_id: str) -> bool: ...

    def resolve(self, conn: Conn, *, kind: StuckKind, subject_id: str, at: datetime) -> None:
        """The item later succeeded, or a person dealt with it."""
        ...

    def set_aside_now(
        self, conn: Conn, *, kind: StuckKind, subject_id: str, error_code: str, at: datetime
    ) -> bool:
        """Record the item as set aside at once, with no tries left to count: it needs a
        person now (a held attempt, migration 0005). True when this call set it aside (alert
        then, once); False when it was set aside already."""
        ...

    def set_aside_items(self, conn: Conn) -> list[StuckItem]:
        """Every item set aside and not resolved, for the self-check and the officers."""
        ...

    def due_again(
        self, conn: Conn, *, kind: StuckKind, retried_code: str, retried_before: datetime
    ) -> list[str]:
        """The subjects of ``kind`` set aside that a job should look at again now: every one
        not looked at since it was set aside (its last code is not ``retried_code``), and
        every one last looked at (with ``retried_code``) at or before ``retried_before``.
        Oldest first (the daily retry of held payments; follow-ups note, item 4)."""
        ...
