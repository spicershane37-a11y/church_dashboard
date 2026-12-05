# SPDX-License-Identifier: AGPL-3.0-or-later
"""Rate limits (ENGINEERING-STANDARDS S12; PLAN 4.1 "a rate limit"; review B1, M7).

Built by P09 (``giving.auth.ratelimit``); used by P09 (sign-in) and I1 (giving pages).
Counts live in ``rate_buckets`` (per church, in that church's ``tenant_tx``) and
``rate_buckets_global`` (across churches, in ``service_tx``). A bucket's key is never the
raw value (an address, an email):

* church scope: ``vault.blind_index`` with ``IndexPurpose.RATE_LIMIT`` of
  ``"<purpose>|<value>"`` under the church's index key;
* global scope: ``vault.service_mac(b"giving-ratelimit-v1|<purpose>|<value>")``.

Windows are fixed: ``window_start`` is the start of the window holding ``now`` (seconds
since the epoch rounded down to a multiple of the window). A limiter also deletes its own
buckets older than two windows.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Final, Protocol

from giving.core.errors import InvalidInput

if TYPE_CHECKING:
    from giving.contracts.vault import KeyVault
    from giving.db.pool import Conn


class LimitScope(StrEnum):
    CHURCH = "church"
    GLOBAL = "global"


class LimitPurpose(StrEnum):
    SIGN_IN_LINK_PER_EMAIL = "sign_in_link_per_email"
    SIGN_IN_LINK_PER_ADDRESS = "sign_in_link_per_address"
    SIGN_IN_ATTEMPT_PER_ADDRESS = "sign_in_attempt_per_address"
    TOTP_PER_USER = "totp_per_user"
    CHECKOUT_PER_ADDRESS = "checkout_per_address"
    CHECKOUT_PER_ADDRESS_ALL_CHURCHES = "checkout_per_address_all_churches"


@dataclass(frozen=True, slots=True)
class RateLimit:
    purpose: LimitPurpose
    scope: LimitScope
    max_hits: int
    window: timedelta


RATE_LIMITS: Final[dict[LimitPurpose, RateLimit]] = {
    limit.purpose: limit
    for limit in (
        RateLimit(LimitPurpose.SIGN_IN_LINK_PER_EMAIL, LimitScope.CHURCH, 5, timedelta(hours=1)),
        RateLimit(LimitPurpose.SIGN_IN_LINK_PER_ADDRESS, LimitScope.CHURCH, 20, timedelta(hours=1)),
        RateLimit(
            LimitPurpose.SIGN_IN_ATTEMPT_PER_ADDRESS, LimitScope.CHURCH, 30, timedelta(hours=1)
        ),
        RateLimit(LimitPurpose.TOTP_PER_USER, LimitScope.CHURCH, 5, timedelta(minutes=15)),
        RateLimit(LimitPurpose.CHECKOUT_PER_ADDRESS, LimitScope.CHURCH, 10, timedelta(hours=1)),
        RateLimit(
            LimitPurpose.CHECKOUT_PER_ADDRESS_ALL_CHURCHES,
            LimitScope.GLOBAL,
            30,
            timedelta(hours=1),
        ),
    )
}
"""Phase 0's starting numbers; P09 and I1 may tighten them, never loosen them, without a
decision note."""


def window_start(now: datetime, window: timedelta) -> datetime:
    """The start of the fixed window holding ``now`` (UTC)."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise InvalidInput("now must be timezone-aware")
    seconds = int(window.total_seconds())
    if seconds <= 0:
        raise InvalidInput("a window is at least one second")
    stamp = int(now.timestamp())
    return datetime.fromtimestamp(stamp - stamp % seconds, tz=UTC)


class RateLimiter(Protocol):
    """Count one hit and say whether it is allowed. ``conn`` is the church's ``tenant_tx``
    for a church-scope limit and a ``service_tx`` for a global one."""

    def hit(
        self,
        conn: Conn,
        purpose: LimitPurpose,
        value: str,
        *,
        now: datetime,
        vault: KeyVault,
    ) -> bool:
        """True if this hit is within ``RATE_LIMITS[purpose]``; the hit is counted either
        way. ``value`` is what is limited (an address, an email, a user id); it is only
        ever stored keyed and hashed."""
        ...
