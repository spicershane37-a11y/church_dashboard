# SPDX-License-Identifier: AGPL-3.0-or-later
"""``contracts.ratelimit.RateLimiter``, counted in the database (P09).

Fixed windows. A hit is always counted, allowed or not, so hammering a limit keeps it shut
until the window turns. Bucket keys are never the raw value:

* church scope: the church's blind index (``IndexPurpose.RATE_LIMIT``) of
  ``"<purpose>|<value>"``, in that church's ``tenant_tx``;
* global scope: ``vault.service_mac(b"giving-ratelimit-v1|<purpose>|<value>")``, in a
  ``service_tx``.

Each bucket is kept for two of **its own limit's** windows (``keep_until``, migration 0007;
fix-round-2 C3): a hit clears its own key's older buckets, and ``purge`` deletes every
bucket kept no longer, whatever its key (review auth L2). Before, a scope's buckets were all
kept for two of its longest windows, so one daily limit kept every hourly bucket for two
days; buckets written before 0007 are still cleared by that old rule.
``AuthService.purge_expired`` does the church's daily; I1 runs it in a ``service_tx`` daily
for the buckets across churches.

A church-scope limit asked for outside a church's transaction, or a global one outside a
``service_tx``, is a programming error and raises ``InvalidInput``; it never silently
counts nothing.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Final

from giving.auth import repo
from giving.contracts.ratelimit import RATE_LIMITS, LimitPurpose, LimitScope, window_start
from giving.contracts.vault import IndexPurpose
from giving.core.errors import InvalidInput

if TYPE_CHECKING:
    from giving.contracts.vault import BlindIndexFunction, KeyVault
    from giving.core.ids import TenantId
    from giving.db.pool import Conn

GLOBAL_KEY_PREFIX = b"giving-ratelimit-v1|"


def _longest(scope: LimitScope) -> timedelta:
    return max(limit.window for limit in RATE_LIMITS.values() if limit.scope is scope)


KEEP_CHURCH_BUCKETS: Final = 2 * _longest(LimitScope.CHURCH)
KEEP_GLOBAL_BUCKETS: Final = 2 * _longest(LimitScope.GLOBAL)
"""How long a bucket written before migration 0007 (no ``keep_until``) is kept."""
KEPT_WINDOWS: Final = 2
"""A bucket is kept for this many of its own windows (the current and the one before)."""


def global_bucket_key(purpose: LimitPurpose, value: str, vault: KeyVault) -> bytes:
    return vault.service_mac(GLOBAL_KEY_PREFIX + f"{purpose.value}|{value}".encode())


class DbRateLimiter:
    """Implements ``contracts.ratelimit.RateLimiter``. ``blind_index`` is P02's
    ``vault.blind_index``."""

    def __init__(self, *, blind_index: BlindIndexFunction) -> None:
        self._blind_index = blind_index

    def hit(
        self,
        conn: Conn,
        purpose: LimitPurpose,
        value: str,
        *,
        now: datetime,
        vault: KeyVault,
    ) -> bool:
        limit = RATE_LIMITS[purpose]
        start = window_start(now, limit.window)
        expired_before = start - limit.window
        keep_until = start + KEPT_WINDOWS * limit.window
        if limit.scope is LimitScope.CHURCH:
            tenant_id, key = self._church_key(conn, purpose, value, vault)
            hits = repo.hit_church_bucket(conn, tenant_id, key, start, expired_before, keep_until)
        else:
            key = self._global_key(conn, purpose, value, vault)
            hits = repo.hit_global_bucket(conn, key, start, expired_before, keep_until)
        return hits <= limit.max_hits

    def allows(
        self,
        conn: Conn,
        purpose: LimitPurpose,
        value: str,
        *,
        now: datetime,
        vault: KeyVault,
    ) -> bool:
        limit = RATE_LIMITS[purpose]
        start = window_start(now, limit.window)
        if limit.scope is LimitScope.CHURCH:
            tenant_id, key = self._church_key(conn, purpose, value, vault)
            hits = repo.church_bucket_hits(conn, tenant_id, key, start)
        else:
            hits = repo.global_bucket_hits(
                conn, self._global_key(conn, purpose, value, vault), start
            )
        return hits < limit.max_hits

    def _church_key(
        self, conn: Conn, purpose: LimitPurpose, value: str, vault: KeyVault
    ) -> tuple[TenantId, bytes]:
        tenant_id = repo.transaction_church(conn)
        if tenant_id is None:
            raise InvalidInput("a church rate limit needs the church's transaction")
        key = self._blind_index(
            f"{purpose.value}|{value}",
            tenant_id=tenant_id,
            purpose=IndexPurpose.RATE_LIMIT,
            vault=vault,
            conn=conn,
        )
        return tenant_id, key

    @staticmethod
    def _global_key(conn: Conn, purpose: LimitPurpose, value: str, vault: KeyVault) -> bytes:
        if not repo.is_service_transaction(conn):
            raise InvalidInput("a rate limit across churches needs a service transaction")
        return global_bucket_key(purpose, value, vault)

    def purge(self, conn: Conn, *, at: datetime) -> int:
        """Delete old buckets of the transaction's scope (the church's in its ``tenant_tx``,
        those across churches in a ``service_tx``); returns how many."""
        tenant_id = repo.transaction_church(conn)
        if tenant_id is not None:
            return repo.delete_old_church_buckets(conn, tenant_id, at, at - KEEP_CHURCH_BUCKETS)
        if not repo.is_service_transaction(conn):
            raise InvalidInput("purging buckets needs a church's or a service transaction")
        return repo.delete_old_global_buckets(conn, at, at - KEEP_GLOBAL_BUCKETS)
