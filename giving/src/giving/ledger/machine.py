# SPDX-License-Identifier: AGPL-3.0-or-later
"""The gift status machine, every move written out (BUILD.md P03).

``contracts.ledger.GIFT_TRANSITIONS`` is the authority: the table below lists all 49
``(from, to)`` pairs, each allowed or refused with the reason, and a test proves it agrees
with the contract pair for pair and that no pair is missing or listed twice. The database
refuses the same moves with ``gift_transition_allowed`` (migration 0001); the ledger refuses
them first, in code, so a refused move never reaches the database.

The second table says which event reasons (``contracts.reasons.GiftEventReason``) may
explain a move to which status, taken from the comments on the reason codes. It keeps the
history honest: a gift cannot be recorded as ``succeeded`` because a checkout "expired".
"""

from __future__ import annotations

from typing import Final

from giving.contracts.ledger import GiftStatus
from giving.contracts.reasons import GiftEventReason
from giving.core.errors import Conflict, InvalidInput

_C = GiftStatus.CREATED
_PE = GiftStatus.PENDING
_PR = GiftStatus.PROCESSING
_S = GiftStatus.SUCCEEDED
_F = GiftStatus.FAILED
_U = GiftStatus.UNKNOWN
_X = GiftStatus.CANCELLED

ALLOW: Final = True
REFUSE: Final = False

# (from, to, allowed, why). Read across: every status a gift can be in, then every status
# it might be asked to move to.
GIFT_MOVE_TABLE: Final[tuple[tuple[GiftStatus, GiftStatus, bool, str], ...]] = (
    (_C, _C, REFUSE, "staying put is not a move; move_gift returns the gift unchanged"),
    (_C, _PE, ALLOW, "the giver was sent to a hosted checkout page"),
    (_C, _PR, ALLOW, "a saved bank debit was accepted"),
    (_C, _S, ALLOW, "a saved card was charged"),
    (_C, _F, ALLOW, "the first charge was declined"),
    (_C, _U, ALLOW, "the first charge got no answer (D19)"),
    (_C, _X, ALLOW, "stopped before anything was asked of the processor"),
    (_PE, _C, REFUSE, "nothing goes back to created"),
    (_PE, _PE, REFUSE, "staying put is not a move"),
    (_PE, _PR, ALLOW, "the giver paid by bank on the hosted page"),
    (_PE, _S, ALLOW, "the giver paid by card on the hosted page"),
    (_PE, _F, ALLOW, "the payment on the hosted page failed"),
    (_PE, _U, ALLOW, "the answer was lost"),
    (_PE, _X, ALLOW, "the hosted page expired or the giver gave up"),
    (_PR, _C, REFUSE, "nothing goes back to created"),
    (_PR, _PE, REFUSE, "the processor already has it; wait for its answer"),
    (_PR, _PR, REFUSE, "staying put is not a move"),
    (_PR, _S, ALLOW, "the bank debit cleared"),
    (_PR, _F, ALLOW, "the bank debit failed before success"),
    (_PR, _U, REFUSE, "the processor already has it; its answer will come"),
    (_PR, _X, REFUSE, "the processor already has it; it cannot be called back"),
    (_S, _C, REFUSE, "succeeded is final"),
    (_S, _PE, REFUSE, "succeeded is final"),
    (_S, _PR, REFUSE, "succeeded is final"),
    (_S, _S, REFUSE, "staying put is not a move"),
    (_S, _F, REFUSE, "succeeded is final; a return is an adjustment"),
    (_S, _U, REFUSE, "succeeded is final"),
    (_S, _X, REFUSE, "succeeded is final; a refund is an adjustment"),
    (_F, _C, REFUSE, "nothing goes back to created"),
    (_F, _PE, ALLOW, "a retry by hosted checkout"),
    (_F, _PR, ALLOW, "a retry by bank debit was accepted"),
    (_F, _S, ALLOW, "a retry succeeded"),
    (_F, _F, REFUSE, "staying put; a retry that fails again leaves it here"),
    (_F, _U, ALLOW, "a retry got no answer"),
    (_F, _X, ALLOW, "no more retries; the gift will not be taken"),
    (_U, _C, REFUSE, "nothing goes back to created"),
    (_U, _PE, ALLOW, "the resolver learned it waits on the giver"),
    (_U, _PR, ALLOW, "the resolver learned the debit is on its way"),
    (_U, _S, ALLOW, "the resolver found the payment, or a person decided"),
    (_U, _F, ALLOW, "the resolver proved it failed or was never sent"),
    (_U, _U, REFUSE, "staying put is not a move"),
    (_U, _X, ALLOW, "a person decided it will not be taken"),
    (_X, _C, REFUSE, "cancelled is final"),
    (_X, _PE, REFUSE, "cancelled is final"),
    (_X, _PR, REFUSE, "cancelled is final"),
    (_X, _S, REFUSE, "cancelled is final; a late payment is an unmatched payment"),
    (_X, _F, REFUSE, "cancelled is final"),
    (_X, _U, REFUSE, "cancelled is final"),
    (_X, _X, REFUSE, "staying put is not a move"),
)

GIFT_MOVES: Final[dict[tuple[GiftStatus, GiftStatus], bool]] = {
    (current, new): allowed for current, new, allowed, _why in GIFT_MOVE_TABLE
}


def check_gift_move(current: GiftStatus, new: GiftStatus) -> None:
    """Raise ``Conflict`` unless a gift may move from ``current`` to ``new``."""
    if not GIFT_MOVES[(current, new)]:
        raise Conflict(f"a gift cannot move from {current.value} to {new.value}")


_R = GiftEventReason
_CANCEL_ONLY: Final = frozenset({_X})

REASON_TARGETS: Final[dict[GiftEventReason, frozenset[GiftStatus]]] = {
    _R.GIFT_CREATED: frozenset(),  # only create_gift writes it, as the first event
    _R.CHECKOUT_OPENED: frozenset({_PE}),
    _R.CHECKOUT_EXPIRED: _CANCEL_ONLY,
    _R.PROCESSOR_ACCEPTED: frozenset({_PR}),
    _R.PAYMENT_SUCCEEDED: frozenset({_S}),
    _R.PAYMENT_FAILED: frozenset({_F}),
    _R.OUTCOME_UNKNOWN: frozenset({_U}),
    _R.RESOLVER_FOUND_PAYMENT: frozenset({_PE, _PR, _S, _F}),
    _R.RESOLVER_NOT_SENT: frozenset({_F}),
    _R.GIVER_CANCELLED: _CANCEL_ONLY,
    _R.SCHEDULE_CANCELLED: _CANCEL_ONLY,
    _R.PAYMENT_METHOD_BLOCKED: _CANCEL_ONLY,
    _R.NOT_WANTED_AT_CHARGE_TIME: _CANCEL_ONLY,
    _R.SWITCHED_OFF: _CANCEL_ONLY,
    _R.OVER_DAILY_CEILING: _CANCEL_ONLY,
    _R.PERSON_DECIDED: frozenset({_S, _F, _X}),
    _R.OUTCOME_NEVER_CONFIRMED: frozenset({_F}),  # decision 2
    _R.RETRY_EXPIRED: _CANCEL_ONLY,  # decision 4
}
"""The statuses each reason may move a gift to."""

REASON_SOURCES: Final[dict[GiftEventReason, frozenset[GiftStatus]]] = {
    _R.RESOLVER_FOUND_PAYMENT: frozenset({_U}),
    _R.RESOLVER_NOT_SENT: frozenset({_U}),
    _R.PERSON_DECIDED: frozenset({_U}),
    _R.OUTCOME_NEVER_CONFIRMED: frozenset({_U}),
    _R.RETRY_EXPIRED: frozenset({_F}),
}
"""Reasons that only explain a move out of a particular status: the resolver and a
person settle ``unknown`` gifts and nothing else."""


def check_reason_target(reason: GiftEventReason, new: GiftStatus) -> None:
    """Raise ``InvalidInput`` unless ``reason`` can explain a move to ``new``."""
    if new not in REASON_TARGETS[reason]:
        raise InvalidInput(f"{reason.value} does not explain a move to {new.value}")


def check_reason(reason: GiftEventReason, current: GiftStatus, new: GiftStatus) -> None:
    """Raise ``InvalidInput`` unless ``reason`` can explain a move from ``current`` to
    ``new``."""
    check_reason_target(reason, new)
    sources = REASON_SOURCES.get(reason)
    if sources is not None and current not in sources:
        raise InvalidInput(f"{reason.value} does not explain a move from {current.value}")
