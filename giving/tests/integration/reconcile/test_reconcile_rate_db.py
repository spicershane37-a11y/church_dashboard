# SPDX-License-Identifier: AGPL-3.0-or-later
"""The nonprofit rate check against the ``rate_check`` row (PLAN 3.2): what P05 reads, what
the officer records, and what P07's fee observations do to it."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from giving.contracts.provider import CardBrand, MethodKind
from giving.contracts.settings import STANDARD_CARD_RATE, FeeRate, FeeRates, fee_rate_for
from giving.contracts.states import RateState
from giving.core.errors import InvalidInput
from giving.core.money import BasisPoints, Cents
from giving.db.tx import tenant_tx
from giving.reconcile import repository
from tests.integration.reconcile.conftest import World, card_payment

pytestmark = pytest.mark.db

NONPROFIT = FeeRate(BasisPoints(220), Cents(30))
APPROVED = date(2026, 12, 1)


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
    assert row.verified_on == APPROVED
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
