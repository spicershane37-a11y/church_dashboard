# SPDX-License-Identifier: AGPL-3.0-or-later
"""Hardening review R2: database rules that no test proved by removal (R7).

Each test passes on the real schema and fails when its rule is removed from the migration
(the removal and the run are recorded in docs/build-notes/hardening/R2-security-list.md):

* decision 16, in ``role_grant``: a steward is made only by **another** officer;
* decision 16, ``user_roles_steward_waits_a_day``: a steward takes effect 24 hours later;
* M3: a gift's amount is positive (``gifts.amount_cents > 0``);
* M4: an attempt row is written only as ``started``, before the processor is asked
  (``gift_attempts_guard``).
"""

from __future__ import annotations

from datetime import timedelta

import psycopg
import pytest

from giving.core.clock import FakeClock
from giving.db import tenant_tx
from giving.db.pool import Pool
from tests.fixtures.factories import (
    account_for,
    grant_role_row,
    idempotency_key_for,
    insert_fund,
    insert_gift,
    insert_giver,
    insert_user,
    make_church,
)

pytestmark = pytest.mark.db

STEWARD_GRANT = "select role_grant(%s, 'steward', %s, 'user', %s, %s, %s)"


def test_the_database_refuses_a_steward_who_grants_themselves(
    app_pool: Pool, clock: FakeClock
) -> None:
    church = make_church(app_pool, clock)
    with tenant_tx(app_pool, church.tenant_id) as conn:
        officer = insert_user(conn, church.tenant_id, clock)
        grant_role_row(conn, officer, "officer", clock)
    now = clock.now()
    with (
        pytest.raises(psycopg.errors.InsufficientPrivilege),
        tenant_tx(app_pool, church.tenant_id) as conn,
    ):
        conn.execute(STEWARD_GRANT, (officer, officer, str(officer), now + timedelta(days=1), now))


def test_the_database_refuses_a_steward_who_takes_effect_within_a_day(
    app_pool: Pool, clock: FakeClock
) -> None:
    church = make_church(app_pool, clock)
    with tenant_tx(app_pool, church.tenant_id) as conn:
        officer = insert_user(conn, church.tenant_id, clock)
        other = insert_user(conn, church.tenant_id, clock)
        grant_role_row(conn, officer, "officer", clock)
    now = clock.now() + timedelta(days=8)  # fix A (0009): the granter an officer of a week
    clock.set(now)  # by the database's clock too (migration 0012)
    for early in (timedelta(hours=1), timedelta(hours=23, minutes=59)):
        with (
            pytest.raises(psycopg.errors.CheckViolation, match="steward_waits_a_day"),
            tenant_tx(app_pool, church.tenant_id) as conn,
        ):
            conn.execute(STEWARD_GRANT, (other, officer, str(officer), now + early, now))
    with tenant_tx(app_pool, church.tenant_id) as conn:  # exactly a day is allowed
        conn.execute(STEWARD_GRANT, (other, officer, str(officer), now + timedelta(days=1), now))


@pytest.mark.parametrize("amount", [0, -1, -5000])
def test_the_database_refuses_a_gift_that_is_not_positive(
    app_pool: Pool, clock: FakeClock, amount: int
) -> None:
    church = make_church(app_pool, clock)
    with tenant_tx(app_pool, church.tenant_id) as conn:
        giver = insert_giver(conn, church.tenant_id, clock)
        fund = insert_fund(conn, church.tenant_id, clock)
    with (
        pytest.raises(psycopg.errors.CheckViolation),
        tenant_tx(app_pool, church.tenant_id) as conn,
    ):
        insert_gift(conn, church.tenant_id, giver, fund, clock, amount_cents=amount)


@pytest.mark.parametrize("status", ["succeeded", "processing", "unknown", "failed", "not_sent"])
def test_the_database_refuses_an_attempt_not_written_as_started(
    app_pool: Pool, clock: FakeClock, status: str
) -> None:
    church = make_church(app_pool, clock)
    with tenant_tx(app_pool, church.tenant_id) as conn:
        giver = insert_giver(conn, church.tenant_id, clock)
        fund = insert_fund(conn, church.tenant_id, clock)
        gift = insert_gift(conn, church.tenant_id, giver, fund, clock)
    with (
        pytest.raises(psycopg.errors.RaiseException, match="written as started"),
        tenant_tx(app_pool, church.tenant_id) as conn,
    ):
        conn.execute(
            "insert into gift_attempts (tenant_id, gift_id, attempt_no, kind,"
            " provider_account_id, amount_cents, idempotency_key, started_at, status)"
            " values (%s, %s, 1, 'saved_charge', %s, 5000, %s, %s, %s)",
            (church.tenant_id, gift, account_for(conn, church.tenant_id, clock),
             idempotency_key_for(gift, 1), clock.now(), status),
        )  # fmt: skip
