# SPDX-License-Identifier: AGPL-3.0-or-later
"""``contracts.ratelimit.RateLimiter``, counted in the database (P09).

Fixed windows. A hit is always counted, allowed or not, so hammering a limit keeps it shut
until the window turns. Bucket keys are never the raw value:

* church scope: the church's blind index (``IndexPurpose.RATE_LIMIT``) of
  ``"<purpose>|<value>"``, in that church's ``tenant_tx``;
* global scope: ``vault.service_mac(b"giving-ratelimit-v1|<purpose>|<value>")``, in a
  ``service_tx``.

A church-scope limit asked for outside a church's transaction, or a global one outside a
``service_tx``, is a programming error and raises ``InvalidInput``; it never silently
counts nothing.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from giving.auth import repo
from giving.contracts.ratelimit import RATE_LIMITS, LimitPurpose, LimitScope, window_start
from giving.contracts.vault import IndexPurpose
from giving.core.errors import InvalidInput

if TYPE_CHECKING:
    from giving.contracts.vault import BlindIndexFunction, KeyVault
    from giving.db.pool import Conn

GLOBAL_KEY_PREFIX = b"giving-ratelimit-v1|"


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
        if limit.scope is LimitScope.CHURCH:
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
            hits = repo.hit_church_bucket(conn, tenant_id, key, start, expired_before)
        else:
            if not repo.is_service_transaction(conn):
                raise InvalidInput("a rate limit across churches needs a service transaction")
            key = global_bucket_key(purpose, value, vault)
            hits = repo.hit_global_bucket(conn, key, start, expired_before)
        return hits <= limit.max_hits
