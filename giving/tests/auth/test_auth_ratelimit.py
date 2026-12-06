# SPDX-License-Identifier: AGPL-3.0-or-later
"""``DbRateLimiter``: fixed windows, every hit counted, keys never the raw value, each
scope only in its own kind of transaction, old buckets cleared."""

from __future__ import annotations

from datetime import timedelta

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from giving.auth import DbRateLimiter
from giving.auth.ratelimit import global_bucket_key
from giving.contracts.ratelimit import RATE_LIMITS, LimitPurpose, LimitScope, window_start
from giving.contracts.vault import IndexPurpose
from giving.core.errors import InvalidInput
from giving.db.tx import service_tx, tenant_tx
from giving.vault import blind_index
from tests.auth.conftest import Kit

CHURCH_PURPOSES = [p for p, lim in RATE_LIMITS.items() if lim.scope is LimitScope.CHURCH]
GLOBAL_PURPOSES = [p for p, lim in RATE_LIMITS.items() if lim.scope is LimitScope.GLOBAL]


def _limiter() -> DbRateLimiter:
    return DbRateLimiter(blind_index=blind_index)


@pytest.mark.parametrize("purpose", CHURCH_PURPOSES)
def test_a_church_limit_allows_exactly_its_hits_per_window(kit: Kit, purpose: LimitPurpose) -> None:
    church = kit.church()
    limit = RATE_LIMITS[purpose]
    limiter = _limiter()
    # Start at the beginning of a window so the whole run stays inside it.
    kit.clock.set(window_start(kit.now(), limit.window) + limit.window)
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        answers = [
            limiter.hit(conn, purpose, "192.0.2.44", now=kit.now(), vault=kit.vault)
            for _ in range(limit.max_hits + 3)
        ]
        other = limiter.hit(conn, purpose, "192.0.2.45", now=kit.now(), vault=kit.vault)
        rows = conn.execute("select bucket_key, hits from rate_buckets").fetchall()
    assert answers == [True] * limit.max_hits + [False] * 3
    assert other
    # Refused hits are counted too.
    assert sorted(int(r[1]) for r in rows) == [1, limit.max_hits + 3]
    # The key is the church's blind index of "<purpose>|<value>", never the value.
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        expected = blind_index(
            f"{purpose.value}|192.0.2.44",
            tenant_id=church.tenant_id,
            purpose=IndexPurpose.RATE_LIMIT,
            vault=kit.vault,
            conn=conn,
        )
    keys = {bytes(r[0]) for r in rows}
    assert expected in keys
    assert not any(b"192.0.2" in k for k in keys)
    # The next window starts fresh.
    kit.clock.advance(limit.window)
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        assert limiter.hit(conn, purpose, "192.0.2.44", now=kit.now(), vault=kit.vault)


def test_churches_count_separately(kit: Kit) -> None:
    a, b = kit.church(), kit.church()
    purpose = LimitPurpose.TOTP_PER_USER
    limiter = _limiter()
    for _ in range(RATE_LIMITS[purpose].max_hits):
        with tenant_tx(kit.pool, a.tenant_id) as conn:
            limiter.hit(conn, purpose, "same-value", now=kit.now(), vault=kit.vault)
    with tenant_tx(kit.pool, a.tenant_id) as conn:
        assert not limiter.hit(conn, purpose, "same-value", now=kit.now(), vault=kit.vault)
    with tenant_tx(kit.pool, b.tenant_id) as conn:
        assert limiter.hit(conn, purpose, "same-value", now=kit.now(), vault=kit.vault)


@pytest.mark.parametrize("purpose", GLOBAL_PURPOSES)
def test_a_limit_across_churches_counts_in_the_service_scope(
    kit: Kit, purpose: LimitPurpose
) -> None:
    limit = RATE_LIMITS[purpose]
    limiter = _limiter()
    value = f"198.51.100.{kit.now().microsecond % 200}-{id(kit)}"
    kit.clock.set(window_start(kit.now(), limit.window) + limit.window)
    with service_tx(kit.pool) as conn:
        answers = [
            limiter.hit(conn, purpose, value, now=kit.now(), vault=kit.vault)
            for _ in range(limit.max_hits + 1)
        ]
        key = global_bucket_key(purpose, value, kit.vault)
        row = conn.execute(
            "select hits from rate_buckets_global where bucket_key = %s", (key,)
        ).fetchone()
    assert answers == [True] * limit.max_hits + [False]
    assert row == (limit.max_hits + 1,)
    assert key == kit.vault.service_mac(f"giving-ratelimit-v1|{purpose.value}|{value}".encode())


def test_each_scope_is_refused_in_the_wrong_kind_of_transaction(kit: Kit) -> None:
    church = kit.church()
    limiter = _limiter()
    with service_tx(kit.pool) as conn, pytest.raises(InvalidInput):
        limiter.hit(conn, LimitPurpose.TOTP_PER_USER, "x", now=kit.now(), vault=kit.vault)
    with tenant_tx(kit.pool, church.tenant_id) as conn, pytest.raises(InvalidInput):
        limiter.hit(conn, GLOBAL_PURPOSES[0], "x", now=kit.now(), vault=kit.vault)


def test_buckets_older_than_two_windows_are_cleared(kit: Kit) -> None:
    church = kit.church()
    purpose = LimitPurpose.TOTP_PER_USER
    window = RATE_LIMITS[purpose].window
    limiter = _limiter()
    for _ in range(3):
        with tenant_tx(kit.pool, church.tenant_id) as conn:
            limiter.hit(conn, purpose, "u1", now=kit.now(), vault=kit.vault)
            limiter.hit(conn, purpose, "u2", now=kit.now(), vault=kit.vault)
        kit.clock.advance(window)
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        limiter.hit(conn, purpose, "u1", now=kit.now(), vault=kit.vault)
        starts = conn.execute(
            "select window_start from rate_buckets order by window_start"
        ).fetchall()
    current = window_start(kit.now(), window)
    u1 = [current - window, current]
    # u2 was last hit one window ago, which cleared its bucket from three windows ago; its
    # two later buckets stay until u2 is hit again (a limiter clears only its own key).
    u2 = [current - 2 * window, current - window]
    assert sorted(r[0] for r in starts) == sorted(u1 + u2)


@settings(max_examples=20, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(value=st.text(min_size=1, max_size=80), extra=st.integers(min_value=0, max_value=3))
def test_any_value_is_counted_under_a_keyed_hash(kit: Kit, value: str, extra: int) -> None:
    church = kit.church()
    limiter = _limiter()
    purpose = LimitPurpose.SIGN_IN_ATTEMPT_PER_ADDRESS
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        for _ in range(extra + 1):
            assert limiter.hit(conn, purpose, value, now=kit.now(), vault=kit.vault)
        rows = conn.execute("select bucket_key, hits from rate_buckets").fetchall()
    assert len(rows) == 1
    assert len(bytes(rows[0][0])) == 32
    assert rows[0][1] == extra + 1


def test_the_window_turns_on_the_clock_not_on_the_first_hit(kit: Kit) -> None:
    church = kit.church()
    purpose = LimitPurpose.TOTP_PER_USER
    limit = RATE_LIMITS[purpose]
    limiter = _limiter()
    kit.clock.set(window_start(kit.now(), limit.window) + 2 * limit.window - timedelta(seconds=1))
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        for _ in range(limit.max_hits):
            limiter.hit(conn, purpose, "u", now=kit.now(), vault=kit.vault)
    kit.clock.advance(timedelta(seconds=1))
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        assert limiter.hit(conn, purpose, "u", now=kit.now(), vault=kit.vault)


def test_purge_clears_old_buckets_of_its_own_scope_whatever_their_key(kit: Kit) -> None:
    """Review auth L2: buckets whose key is never hit again are still cleared, each after
    two of its own limit's windows (fix-round-2 C3): the one-minute webhook bucket after two
    minutes, the hourly sign-in bucket after two hours."""
    church = kit.church()
    limiter = _limiter()
    value = "198.51.100.250"
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        limiter.hit(conn, LimitPurpose.SIGN_IN_ATTEMPT_PER_ADDRESS, value, now=kit.now(),
                    vault=kit.vault)  # fmt: skip
    with service_tx(kit.pool) as conn:
        limiter.hit(conn, LimitPurpose.WEBHOOK_PER_ADDRESS, value, now=kit.now(), vault=kit.vault)
    key = global_bucket_key(LimitPurpose.WEBHOOK_PER_ADDRESS, value, kit.vault)

    def global_left() -> object:
        with service_tx(kit.pool) as conn:
            limiter.purge(conn, at=kit.now())
            return conn.execute(
                "select count(*) from rate_buckets_global where bucket_key = %s", (key,)
            ).fetchone()

    kit.clock.advance(timedelta(minutes=1))
    assert global_left() == (1,)  # its minute is the one before: kept
    kit.clock.advance(timedelta(minutes=1, seconds=1))
    assert global_left() == (0,)
    kit.clock.advance(timedelta(hours=1, minutes=57))
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        assert limiter.purge(conn, at=kit.now()) == 0  # two hours not yet passed
    kit.clock.advance(timedelta(minutes=1, seconds=1))
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        assert limiter.purge(conn, at=kit.now()) == 1
        assert conn.execute("select count(*) from rate_buckets").fetchone() == (0,)


def test_a_daily_limit_keeps_its_own_buckets_two_days_and_no_other(kit: Kit) -> None:
    """Fix-round-2 C3: the statement resend cap is three a day per giver; its bucket is kept
    for two days, while an hourly bucket of the same church goes after two hours (before,
    the one day window kept every bucket of the church two days). A bucket written before
    migration 0007 (no ``keep_until``) goes by the old rule."""
    church = kit.church()
    limiter = _limiter()
    daily = LimitPurpose.STATEMENT_RESEND_PER_GIVER
    assert RATE_LIMITS[daily].window == timedelta(days=1)
    assert RATE_LIMITS[daily].max_hits == 3
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        for _ in range(3):
            assert limiter.hit(conn, daily, "giver-1", now=kit.now(), vault=kit.vault)
        limiter.hit(conn, LimitPurpose.SIGN_IN_ATTEMPT_PER_ADDRESS, "198.51.100.7",
                    now=kit.now(), vault=kit.vault)  # fmt: skip
        conn.execute(
            "insert into rate_buckets (tenant_id, bucket_key, window_start, hits)"
            " values (%s, %s, %s, 1)",
            (church.tenant_id, b"old-bucket", kit.now() - timedelta(hours=1)),
        )
    kit.clock.advance(timedelta(hours=3))
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        assert not limiter.hit(conn, daily, "giver-1", now=kit.now(), vault=kit.vault)
        assert limiter.purge(conn, at=kit.now()) == 1  # the hourly one only
        assert conn.execute("select count(*) from rate_buckets").fetchone() == (2,)
    kit.clock.advance(timedelta(days=2))
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        assert limiter.purge(conn, at=kit.now()) == 2  # the day's bucket and the old one
        assert conn.execute("select count(*) from rate_buckets").fetchone() == (0,)


def test_purge_needs_a_church_or_service_transaction(kit: Kit) -> None:
    with kit.pool.connection() as conn, conn.transaction(), pytest.raises(InvalidInput):
        _limiter().purge(conn, at=kit.now())
