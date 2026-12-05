# SPDX-License-Identifier: AGPL-3.0-or-later
"""Gift, attempt, schedule, fund, giver, payment method, authorization and adjustment states,
and the gift status machine (decisions D18 to D20, ENGINEERING-STANDARDS M2 to M5).

The values of every enumeration here are exactly the values the database's ``CHECK``
constraints allow (migration 0001); a test compares them. The gift status machine below is
enforced twice: by ``ledger`` code (P03) and by a trigger in the database, whose table of
allowed moves is generated from ``GIFT_TRANSITIONS`` and compared by a test.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Final

from giving.core.errors import InvalidInput
from giving.core.ids import GiftId


class GiftStatus(StrEnum):
    """Where one gift (one row per gift; one row per due date of a schedule) stands.

    ``created``     our row exists; nothing has been asked of the processor yet
    ``pending``     the processor has been asked and is waiting on the giver (an open hosted
                    checkout)
    ``processing``  the processor accepted it; the money is not confirmed (bank debits take
                    about four business days)
    ``succeeded``   the processor confirmed it. Final: the gift row never changes again
                    (amount, fee cover, fund and giver are frozen by a trigger); refunds,
                    disputes and returns are ``adjustments``.
    ``failed``      the processor said no. It stays ``failed`` while retries
                    (``contracts.scheduler``) are tried; each retry is a new attempt row, and
                    its result moves the gift on (a retry that fails again leaves it here).
    ``unknown``     a charge was sent and we could not learn the result (decision D19). Only
                    the resolver moves it, after asking the processor; never by retrying.
    ``cancelled``   it will not be charged (schedule stopped, checkout abandoned). Final.
    """

    CREATED = "created"
    PENDING = "pending"
    PROCESSING = "processing"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    UNKNOWN = "unknown"
    CANCELLED = "cancelled"


_G = GiftStatus

GIFT_TRANSITIONS: Final[frozenset[tuple[GiftStatus, GiftStatus]]] = frozenset(
    {
        (_G.CREATED, _G.PENDING),
        (_G.CREATED, _G.PROCESSING),
        (_G.CREATED, _G.SUCCEEDED),
        (_G.CREATED, _G.FAILED),
        (_G.CREATED, _G.UNKNOWN),
        (_G.CREATED, _G.CANCELLED),
        (_G.PENDING, _G.PROCESSING),
        (_G.PENDING, _G.SUCCEEDED),
        (_G.PENDING, _G.FAILED),
        (_G.PENDING, _G.UNKNOWN),
        (_G.PENDING, _G.CANCELLED),
        (_G.PROCESSING, _G.SUCCEEDED),
        (_G.PROCESSING, _G.FAILED),
        (_G.FAILED, _G.PENDING),
        (_G.FAILED, _G.PROCESSING),
        (_G.FAILED, _G.SUCCEEDED),
        (_G.FAILED, _G.UNKNOWN),
        (_G.FAILED, _G.CANCELLED),
        (_G.UNKNOWN, _G.PENDING),
        (_G.UNKNOWN, _G.PROCESSING),
        (_G.UNKNOWN, _G.SUCCEEDED),
        (_G.UNKNOWN, _G.FAILED),
        (_G.UNKNOWN, _G.CANCELLED),
    }
)
"""Every allowed move ``(from, to)``. Anything not listed, including staying put, is refused.

Not listed on purpose: anything out of ``succeeded`` or ``cancelled`` (final);
``processing`` to ``unknown``, ``pending`` or ``cancelled`` (the processor already has it; we
wait for its answer); anything back to ``created``.
"""

GIFT_FINAL: Final[frozenset[GiftStatus]] = frozenset({_G.SUCCEEDED, _G.CANCELLED})


def gift_transition_allowed(current: GiftStatus, new: GiftStatus) -> bool:
    """Whether a gift may move from ``current`` to ``new``."""
    return (current, new) in GIFT_TRANSITIONS


class AttemptStatus(StrEnum):
    """One try at charging a gift (a ``gift_attempts`` row; one per try).

    The row is written as ``started`` **before** the processor is asked (ENGINEERING-STANDARDS
    M4). ``not_sent``: the resolver established that the processor never received it.
    """

    STARTED = "started"
    SUCCEEDED = "succeeded"
    PROCESSING = "processing"
    REQUIRES_ACTION = "requires_action"
    FAILED = "failed"
    UNKNOWN = "unknown"
    NOT_SENT = "not_sent"


def idempotency_key_for(gift_id: GiftId, attempt_no: int) -> str:
    """The processor request label for attempt ``attempt_no`` (1, 2, ...) of a gift.

    Derived only from our own rows, so after a crash the same attempt gets the same key and
    the processor answers with the first result instead of charging again (decision D18).
    The database checks ``gift_attempts.idempotency_key`` equals this.
    """
    if isinstance(attempt_no, bool) or not isinstance(attempt_no, int) or attempt_no < 1:
        raise InvalidInput("attempt numbers start at 1")
    return f"gift-{gift_id}-attempt-{attempt_no}"


class Cadence(StrEnum):
    """How often a recurring gift is due (PLAN 4.2)."""

    WEEKLY = "weekly"  # anchor: ISO weekday 1 (Monday) to 7 (Sunday)
    BIWEEKLY = "biweekly"  # every two weeks; anchor: ISO weekday, counted from start_date
    SEMIMONTHLY = "semimonthly"  # twice a month; anchors: two days of the month, first < second
    MONTHLY = "monthly"  # anchor: day of the month 1 to 31; the 29th-31st fall back to the last day


class ScheduleStatus(StrEnum):
    ACTIVE = "active"
    PAUSED = "paused"  # by the giver, or by the church's "pause all recurring" switch
    CANCELLED = "cancelled"  # final
    BLOCKED = "blocked"  # the payment method can no longer be used; the giver must act


class FundStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"  # kept for history and statements; offered to nobody


class GiverStatus(StrEnum):
    ACTIVE = "active"
    DISABLED = "disabled"
    ERASED = "erased"  # identity removed on request; gift rows remain for the church's books


class PaymentMethodStatus(StrEnum):
    ACTIVE = "active"
    BLOCKED = "blocked"  # a failure code in contracts.scheduler.BLOCKS_PAYMENT_METHOD
    REMOVED = "removed"  # the giver removed it; detached at the processor


class AuthorizationKind(StrEnum):
    """What the giver agreed to (the wording drafts are in PLAN 4.4)."""

    RECURRING_BANK = "recurring_bank"
    RECURRING_CARD = "recurring_card"
    ONE_TIME_BANK = "one_time_bank"
    SAVED_BANK = "saved_bank"  # stage 6, not built in this build


class AdjustmentKind(StrEnum):
    """A correction learned from the processor. It never edits the gift (decision D20)."""

    REFUND = "refund"
    DISPUTE = "dispute"
    DISPUTE_REVERSAL = "dispute_reversal"
    RETURN = "return"  # a bank debit that came back after it had succeeded


ADJUSTMENT_SIGN: Final[dict[AdjustmentKind, int]] = {
    AdjustmentKind.REFUND: -1,
    AdjustmentKind.DISPUTE: -1,
    AdjustmentKind.DISPUTE_REVERSAL: 1,
    AdjustmentKind.RETURN: -1,
}
"""The sign of ``adjustments.amount_cents`` for each kind (the database checks it)."""
