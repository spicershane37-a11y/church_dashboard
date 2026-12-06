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

import ipaddress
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
    # Added after the Phase 1 reviews (decision 32, contract-gaps 21, review auth L5).
    WEBHOOK_PER_CHURCH = "webhook_per_church"  # posts to one church's hook address
    WEBHOOK_PER_ADDRESS = "webhook_per_address"  # posts from one network address, any church
    RETURN_PAGE_PER_ADDRESS = "return_page_per_address"  # the public checkout return page
    SIGN_IN_LINK_PER_EMAIL_ALL_CHURCHES = "sign_in_link_per_email_all_churches"
    # Added by the remaining screens (build-notes/screens.md).
    STATEMENT_RESEND_PER_GIVER = "statement_resend_per_giver"  # copies to one giver's inbox
    STATEMENT_RESEND_PER_USER = "statement_resend_per_user"  # copies one steward asks for
    CHURCH_EXPORT_PER_USER = "church_export_per_user"  # downloads of the church's data
    SETTLE_CHECK_PER_USER = "settle_check_per_user"  # asking the processor about a stuck gift
    # Added after the confirming review (CONFIRM N1, N2, N5).
    # A "Stop this change" post with a token that stopped nothing, from one address (CONFIRM-2
    # X4: a real token is checked first and never counted or refused) and from anywhere.
    STOP_LINK_PER_ADDRESS = "stop_link_per_address"
    STOP_LINK_FAILED_ALL = "stop_link_failed_all"
    UNCONFIRMED_GIFT_PER_EMAIL = "unconfirmed_gift_per_email"  # gifts nobody signed in for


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
        RateLimit(LimitPurpose.WEBHOOK_PER_CHURCH, LimitScope.CHURCH, 600, timedelta(minutes=1)),
        RateLimit(LimitPurpose.WEBHOOK_PER_ADDRESS, LimitScope.GLOBAL, 120, timedelta(minutes=1)),
        RateLimit(LimitPurpose.RETURN_PAGE_PER_ADDRESS, LimitScope.CHURCH, 60, timedelta(hours=1)),
        RateLimit(
            LimitPurpose.SIGN_IN_LINK_PER_EMAIL_ALL_CHURCHES,
            LimitScope.GLOBAL,
            10,
            timedelta(hours=1),
        ),
        # Three copies of a statement a day per giver, as first intended (fix-round-2 C3: the
        # limiter keeps each bucket for its own window, so a day window no longer keeps the
        # hourly buckets for two days).
        RateLimit(LimitPurpose.STATEMENT_RESEND_PER_GIVER, LimitScope.CHURCH, 3, timedelta(days=1)),
        RateLimit(
            LimitPurpose.STATEMENT_RESEND_PER_USER, LimitScope.CHURCH, 20, timedelta(hours=1)
        ),
        RateLimit(LimitPurpose.CHURCH_EXPORT_PER_USER, LimitScope.CHURCH, 5, timedelta(hours=1)),
        RateLimit(LimitPurpose.SETTLE_CHECK_PER_USER, LimitScope.CHURCH, 30, timedelta(hours=1)),
        RateLimit(LimitPurpose.STOP_LINK_PER_ADDRESS, LimitScope.CHURCH, 10, timedelta(hours=1)),
        RateLimit(LimitPurpose.STOP_LINK_FAILED_ALL, LimitScope.GLOBAL, 1000, timedelta(hours=1)),
        # A receipt goes to the address a gift was given under: this keeps one person from
        # flooding someone's inbox with receipts of small gifts in their name (CONFIRM N5).
        RateLimit(
            LimitPurpose.UNCONFIRMED_GIFT_PER_EMAIL, LimitScope.CHURCH, 10, timedelta(days=1)
        ),
    )
}
"""Phase 0's starting numbers; P09 and I1 may tighten them, never loosen them, without a
decision note. A network address is limited by its /64 for IPv6 (review auth L2): the caller
passes ``address_key(address)``. Webhook limits count **unsigned** posts only (a verified
event is not counted against its church) and are checked by I1 before ``receive``; the
per-church bucket is keyed by the account id in the address, so a flood at one church cannot
exhaust another's (decision 32)."""


def address_key(address: str) -> str:
    """The value a per-address limit counts: an IPv4 address as it is, an IPv6 address as its
    /64 network, so one host cannot escape the limit by rotating its interface id."""
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError as exc:
        raise InvalidInput("not a network address") from exc
    if parsed.version == 6:
        return str(ipaddress.ip_network(f"{parsed}/64", strict=False))
    return str(parsed)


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

    def allows(
        self,
        conn: Conn,
        purpose: LimitPurpose,
        value: str,
        *,
        now: datetime,
        vault: KeyVault,
    ) -> bool:
        """True if one more hit would be within ``RATE_LIMITS[purpose]``; **counts nothing**.
        For a limit on only some requests, known after the work (the webhook's unsigned posts,
        decision 32): look first, then ``hit`` only for the requests it limits."""
        ...
