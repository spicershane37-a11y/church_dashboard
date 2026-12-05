# SPDX-License-Identifier: AGPL-3.0-or-later
"""The nonprofit rate check against the ``rate_check`` row (PLAN 3.2): what P05 reads, what
the officer records, and what P07's fee observations do to it."""

from __future__ import annotations

from datetime import date, timedelta

import psycopg
import pytest

from giving.contracts.provider import CardBrand, MethodKind
from giving.contracts.settings import STANDARD_CARD_RATE, FeeRate, FeeRates, fee_rate_for
from giving.contracts.states import RateState
from giving.core.errors import Conflict, InvalidInput
from giving.core.money import BasisPoints, Cents
from giving.db.tx import tenant_tx
from giving.reconcile import repository
from tests.conftest import TestDatabase
from tests.integration.reconcile.conftest import Church, World, card_payment

pytestmark = pytest.mark.db

NONPROFIT = FeeRate(BasisPoints(220), Cents(30))
APPROVED = date(2026, 11, 30)


def test_the_rate_check_verifies_on_two_clean_gifts_and_alarms_on_one_mismatch(
    world: World,
) -> None:
    church = world.church()
    r = world.reconciler
    with tenant_tx(world.pool, church.tenant_id) as conn:
        assert r.get_rate_check(conn).state is RateState.NOT_APPLIED
        check = r.record_rate_decision(
            conn, entered_card_rate=NONPROFIT, approved_on=APPROVED, at=world.clock.now()
        )
        assert check.state is RateState.CHURCH_SAYS_APPROVED
        # Until verified, cover-the-fee keeps the standard rate (P05 reads this).
        assert fee_rate_for(MethodKind.CARD, None, FeeRates(), check) == STANDARD_CARD_RATE

    def observe(fee: int | None, **changes: object) -> None:
        world.clock.advance(timedelta(minutes=10))
        payment = card_payment(
            f"pi_FAKE_rate{world.clock.now().minute:02d}{world.clock.now().hour:02d}",
            1_000,
            world.clock,
            fee_cents=None if fee is None else Cents(fee),
            **changes,
        )
        with tenant_tx(world.pool, church.tenant_id) as conn:
            r.observe_payment_fee(conn, payment, at=world.clock.now())

    observe(None)  # the fee has not arrived
    observe(0)  # billed separately: never free
    observe(99, card_brand=CardBrand.AMEX)
    observe(99, card_country="CA")
    observe(52)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        row = repository.read_rate(conn)
        assert (row.state, row.clean_match_count) == (RateState.CHURCH_SAYS_APPROVED, 1)
    observe(52)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        check = r.get_rate_check(conn)
        row = repository.read_rate(conn)
    assert check.state is RateState.VERIFIED
    assert row.verified_on == date(2026, 12, 1)
    assert fee_rate_for(MethodKind.CARD, None, FeeRates(), check) == NONPROFIT
    assert world.outbox.sent == []

    observe(59)  # the standard rate again: the program ended, or the church fell below 80%
    with tenant_tx(world.pool, church.tenant_id) as conn:
        check = r.get_rate_check(conn)
        row = repository.read_rate(conn)
    assert check.state is RateState.MISMATCH
    assert row.last_mismatch_payment_ref is not None
    assert fee_rate_for(MethodKind.CARD, None, FeeRates(), check) == STANDARD_CARD_RATE
    assert world.outbox.alerts() == [("rate_mismatch", str(church.tenant_id))]


def test_a_decision_with_a_future_date_is_refused_and_nothing_changes(world: World) -> None:
    church = world.church()
    with tenant_tx(world.pool, church.tenant_id) as conn:
        with pytest.raises(InvalidInput):
            world.reconciler.record_rate_decision(
                conn,
                entered_card_rate=NONPROFIT,
                approved_on=date(2026, 12, 2),
                at=world.clock.now(),
            )
        assert world.reconciler.get_rate_check(conn).state is RateState.NOT_APPLIED


def test_rate_checks_are_per_church(world: World) -> None:
    one, two = world.church(), world.church()
    with tenant_tx(world.pool, one.tenant_id) as conn:
        world.reconciler.record_rate_decision(
            conn, entered_card_rate=NONPROFIT, approved_on=APPROVED, at=world.clock.now()
        )
    with tenant_tx(world.pool, two.tenant_id) as conn:
        assert world.reconciler.get_rate_check(conn).state is RateState.NOT_APPLIED


# --- After the review --------------------------------------------------------------------------


def _decided(world: World, church: Church) -> None:
    with tenant_tx(world.pool, church.tenant_id) as conn:
        world.reconciler.record_rate_decision(
            conn, entered_card_rate=NONPROFIT, approved_on=APPROVED, at=world.clock.now()
        )


def test_the_same_payment_counts_once_even_after_a_new_decision(world: World) -> None:
    # Contract-gaps 32: rate_check_payments, not a time heuristic.
    church = world.church()
    _decided(world, church)
    payment = card_payment("pi_FAKE_once", 1_000, world.clock, fee_cents=Cents(52))
    for _ in range(3):
        with tenant_tx(world.pool, church.tenant_id) as conn:
            world.reconciler.observe_payment_fee(conn, payment, at=world.clock.now())
    world.clock.advance(timedelta(minutes=1))
    _decided(world, church)  # the count starts again, but the payment was counted already
    with tenant_tx(world.pool, church.tenant_id) as conn:
        world.reconciler.observe_payment_fee(conn, payment, at=world.clock.now())
        row = repository.read_rate(conn)
        counted = conn.execute("select payment_ref from rate_check_payments").fetchall()
    assert row.clean_match_count == 0
    assert counted == [("pi_FAKE_once",)]
    # A payment made before the approval was recorded but after the approval day counts.
    other = card_payment("pi_FAKE_other", 1_000, world.clock, fee_cents=Cents(52))
    with tenant_tx(world.pool, church.tenant_id) as conn:
        world.reconciler.observe_payment_fee(conn, other, at=world.clock.now())
        row = repository.read_rate(conn)
    assert (row.clean_match_count, row.last_counted_payment_ref) == (1, "pi_FAKE_other")


def test_a_match_and_a_mismatch_at_the_same_time_never_lose_the_alarm(
    world: World, test_db: TestDatabase
) -> None:
    # Review F3, decision 9: the row is locked before it is read, so the second waits for
    # the first and judges the row as the first left it.
    church = world.church()
    _decided(world, church)
    good = card_payment("pi_FAKE_good", 1_000, world.clock, fee_cents=Cents(52))
    bad = card_payment("pi_FAKE_bad", 1_000, world.clock, fee_cents=Cents(59))
    with tenant_tx(world.pool, church.tenant_id) as first:
        world.reconciler.observe_payment_fee(first, bad, at=world.clock.now())
        # A second observer cannot read the row to write it while the first holds it.
        with psycopg.connect(test_db.app_url, autocommit=False) as other:
            other.execute("select set_config('app.tenant_id', %s, true)", (str(church.tenant_id),))
            other.execute("set local lock_timeout = '200ms'")
            with pytest.raises(psycopg.errors.LockNotAvailable):
                repository.read_rate(other, lock=True)
    with tenant_tx(world.pool, church.tenant_id) as second:
        world.reconciler.observe_payment_fee(second, good, at=world.clock.now())
        row = repository.read_rate(second)
    assert row.state is RateState.MISMATCH
    assert row.last_mismatch_payment_ref == "pi_FAKE_bad"


@pytest.mark.parametrize("call", ["observe", "decide", "applied"])
def test_every_writer_of_the_rate_check_locks_its_row(
    world: World, test_db: TestDatabase, call: str
) -> None:
    church = world.church()
    if call == "observe":
        _decided(world, church)
    with psycopg.connect(test_db.app_url, autocommit=False) as holder:
        holder.execute("select set_config('app.tenant_id', %s, true)", (str(church.tenant_id),))
        repository.read_rate(holder, lock=True)
        with tenant_tx(world.pool, church.tenant_id) as conn:
            conn.execute("set local lock_timeout = '200ms'")
            with pytest.raises(psycopg.errors.LockNotAvailable):
                if call == "observe":
                    payment = card_payment("pi_FAKE_l", 1_000, world.clock, fee_cents=Cents(52))
                    world.reconciler.observe_payment_fee(conn, payment, at=world.clock.now())
                elif call == "decide":
                    world.reconciler.record_rate_decision(
                        conn,
                        entered_card_rate=NONPROFIT,
                        approved_on=APPROVED,
                        at=world.clock.now(),
                    )
                else:
                    world.reconciler.record_rate_applied(
                        conn, applied_on=APPROVED, at=world.clock.now()
                    )


def test_an_officer_records_the_application(world: World) -> None:
    # Contract-gaps 35.
    church = world.church()
    with tenant_tx(world.pool, church.tenant_id) as conn:
        check = world.reconciler.record_rate_applied(
            conn, applied_on=APPROVED, at=world.clock.now()
        )
        row = repository.read_rate(conn)
        assert check.state is RateState.APPLIED
        assert row.applied_on == APPROVED
        with pytest.raises(Conflict):
            world.reconciler.record_rate_applied(conn, applied_on=APPROVED, at=world.clock.now())


def test_a_gift_under_the_minimum_never_verifies(world: World) -> None:
    # Decision 9: two 499-cent gifts at the nonprofit fee say nothing.
    church = world.church()
    _decided(world, church)
    for ref in ("pi_FAKE_s1", "pi_FAKE_s2"):
        small = card_payment(ref, 499, world.clock, fee_cents=Cents(41))
        with tenant_tx(world.pool, church.tenant_id) as conn:
            world.reconciler.observe_payment_fee(conn, small, at=world.clock.now())
    with tenant_tx(world.pool, church.tenant_id) as conn:
        assert world.reconciler.get_rate_check(conn).state is RateState.CHURCH_SAYS_APPROVED
