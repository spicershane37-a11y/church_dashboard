# SPDX-License-Identifier: AGPL-3.0-or-later
"""The retry rules for recurring gifts, as data (PLAN 4.2, ENGINEERING-STANDARDS M5, M9).

PLAN 4.2: "Bank: only for 'not enough money', at most twice. Card: a few spaced tries on soft
declines only. Never after 'stop', 'revoked', 'closed' or 'unauthorized'. An email to the
giver after every failure, with a link to fix it. No silent catching up of missed gifts."

The day counts below are Phase 0's choice; PLAN does not fix them. They are an open
question for the church (``docs/build-notes/phase0.md``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from giving.contracts.provider import FailureCode, MethodKind


@dataclass(frozen=True, slots=True)
class RetryRule:
    """When a failed recurring charge of one method kind is tried again.

    ``retry_on``: the failure codes that allow a retry; every other code ends the gift as
    ``failed``. ``days_after_failure[n]`` is how many days after failure number ``n + 1``
    the next try is made, in the church's time zone; its length is the most retries allowed.
    """

    method_kind: MethodKind
    retry_on: frozenset[FailureCode]
    days_after_failure: tuple[int, ...]

    @property
    def max_retries(self) -> int:
        return len(self.days_after_failure)


_F = FailureCode

RETRY_RULES: Final[dict[MethodKind, RetryRule]] = {
    MethodKind.BANK: RetryRule(
        method_kind=MethodKind.BANK,
        retry_on=frozenset({_F.INSUFFICIENT_FUNDS}),
        days_after_failure=(3, 5),
    ),
    MethodKind.CARD: RetryRule(
        method_kind=MethodKind.CARD,
        retry_on=frozenset(
            {
                _F.INSUFFICIENT_FUNDS,
                _F.GENERIC_DECLINE,
                _F.DO_NOT_HONOR,
                _F.TRY_AGAIN_LATER,
                _F.PROCESSING_ERROR,
            }
        ),
        days_after_failure=(1, 3, 5),
    ),
}

BLOCKS_PAYMENT_METHOD: Final[frozenset[FailureCode]] = frozenset(
    {
        _F.EXPIRED_CARD,
        _F.LOST_OR_STOLEN,
        _F.FRAUD_SUSPECTED,
        _F.CARD_NOT_SUPPORTED,
        _F.ACCOUNT_CLOSED,
        _F.NO_ACCOUNT,
        _F.INVALID_ACCOUNT,
        _F.DEBIT_NOT_AUTHORIZED,
        _F.AUTHORIZATION_REVOKED,
        _F.PAYMENT_STOPPED,
        _F.ACCOUNT_FROZEN,
    }
)
"""Failures after which the payment method is marked ``blocked`` and every schedule using it
becomes ``blocked``; the giver is emailed to choose another way to give. Never retried."""

EMAIL_GIVER_AFTER_EVERY_FAILURE: Final = True
CATCH_UP_MISSED_GIFTS: Final = False
"""A due date that passed while a schedule was paused, blocked, switched off or over the
daily ceiling is skipped, never charged later."""


def next_retry_in_days(method_kind: MethodKind, failure: FailureCode, failures: int) -> int | None:
    """Days until the next try after the ``failures``-th failure (1 for the first) of a gift,
    or ``None`` if it must not be tried again."""
    rule = RETRY_RULES[method_kind]
    if failure in BLOCKS_PAYMENT_METHOD or failure not in rule.retry_on:
        return None
    if not 1 <= failures <= rule.max_retries:
        return None
    return rule.days_after_failure[failures - 1]
