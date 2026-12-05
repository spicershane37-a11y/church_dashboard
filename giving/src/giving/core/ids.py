# SPDX-License-Identifier: AGPL-3.0-or-later
"""Typed ids. Every id is a random version 4 UUID, so ids reveal nothing (no order, no count).

The ``NewType`` wrappers stop one kind of id being passed where another is expected; mypy
enforces it. Build ids from outside input only with ``parse_id``.
"""

from __future__ import annotations

import uuid
from typing import NewType

from giving.core.errors import InvalidId

TenantId = NewType("TenantId", uuid.UUID)
"""A church."""
GiverId = NewType("GiverId", uuid.UUID)
UserId = NewType("UserId", uuid.UUID)
"""A church person who is not acting as a giver (officer, steward, bookkeeper...)."""
FundId = NewType("FundId", uuid.UUID)
GiftId = NewType("GiftId", uuid.UUID)
AttemptId = NewType("AttemptId", uuid.UUID)
ScheduleId = NewType("ScheduleId", uuid.UUID)
PaymentMethodId = NewType("PaymentMethodId", uuid.UUID)
AuthorizationId = NewType("AuthorizationId", uuid.UUID)
AdjustmentId = NewType("AdjustmentId", uuid.UUID)
ProviderAccountId = NewType("ProviderAccountId", uuid.UUID)
ProviderEventRowId = NewType("ProviderEventRowId", uuid.UUID)
PayoutId = NewType("PayoutId", uuid.UUID)
PayoutLineId = NewType("PayoutLineId", uuid.UUID)
StatementId = NewType("StatementId", uuid.UUID)
OutboxEmailId = NewType("OutboxEmailId", uuid.UUID)
SessionId = NewType("SessionId", uuid.UUID)
LoginTokenId = NewType("LoginTokenId", uuid.UUID)
TenantKeyId = NewType("TenantKeyId", uuid.UUID)
SchedulerRunId = NewType("SchedulerRunId", uuid.UUID)
MonthSignoffId = NewType("MonthSignoffId", uuid.UUID)
UnmatchedPaymentId = NewType("UnmatchedPaymentId", uuid.UUID)
StuckItemId = NewType("StuckItemId", uuid.UUID)
SignInRequestId = NewType("SignInRequestId", uuid.UUID)
TotalsSnapshotId = NewType("TotalsSnapshotId", uuid.UUID)


def new_uuid() -> uuid.UUID:
    """A new random id (UUID version 4, from the operating system's secure random source)."""
    return uuid.uuid4()


def parse_id(text: str) -> uuid.UUID:
    """Parse the canonical text form of a UUID (36 characters, lower or upper case hex).

    Wrap the result in the right type: ``TenantId(parse_id(s))``. Braces, URNs and the
    32-character form without hyphens are refused, so there is one spelling of each id.
    """
    if len(text) != 36:
        raise InvalidId("not an id")
    try:
        value = uuid.UUID(text)
    except ValueError as exc:
        raise InvalidId("not an id") from exc
    if str(value) != text.lower():
        raise InvalidId("not an id")
    return value
