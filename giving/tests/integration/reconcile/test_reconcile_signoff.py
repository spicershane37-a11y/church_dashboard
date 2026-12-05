# SPDX-License-Identifier: AGPL-3.0-or-later
"""Month sign-off (PLAN 6.5; M7; D37): refused while a payout of the month is unchecked or
does not match, once per person, only after the month has ended, with its totals."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from psycopg.types.json import Jsonb

from giving.contracts.authz import ChurchPolicy
from giving.contracts.provider import PayoutLineCategory as C
from giving.core.errors import Conflict, InvalidInput
from giving.db.tx import tenant_tx
from giving.reconcile.service import first_of_month, next_month
from tests.fixtures.factories import insert_payout
from tests.integration.reconcile.conftest import World, pl

pytestmark = pytest.mark.db

NOV = date(2026, 11, 1)


def test_a_matched_month_is_signed_with_its_totals(world: World) -> None:
    church = world.church()
    other_fund_gift, pay2 = world.gift(church, 2_000)
    gift, pay = world.gift(church, 1_000)
    world.adjust(church, gift, "refund", -300, "re_FAKE_tot")
    church.processor.add_payout(
        [
            pl(C.CHARGE, 1_000, 59, payment=pay),
            pl(C.CHARGE, 2_000, 88, payment=pay2),
            pl(C.REFUND, -300, payment=pay, source="re_FAKE_tot"),
            pl(C.FEE, -15),
        ],
        arrival=date(2026, 11, 3),
    )
    world.reconciler.pull_payouts(church.tenant_id, since=NOV)
    officer = world.officer(church)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        assert world.reconciler.sign_off_month(conn, NOV, by=officer, at=world.clock.now()) == 1
        status = world.reconciler.signoff_status(conn, NOV)
        totals = conn.execute("select totals from month_signoffs").fetchone()
    assert status.signed == 1
    assert status.required == 1
    assert status.complete
    assert totals is not None
    assert totals[0] == {
        "version": 1,
        "payout_count": 1,
        "payout_cents": 1_000 - 59 + 2_000 - 88 - 300 - 15,
        "net_by_category_cents": {"charge": 941 + 1_912, "refund": -300, "fee": -15},
        "fees_taken_cents": 59 + 88 + 15,
        "gross_by_fund_cents": {str(church.fund_id): 1_000 + 2_000 - 300},
    }
    del other_fund_gift


def test_a_month_with_an_unchecked_or_mismatched_payout_cannot_be_signed(world: World) -> None:
    for status in ("pending", "mismatch"):
        church = world.church()
        officer = world.officer(church)
        with tenant_tx(world.pool, church.tenant_id) as conn:
            insert_payout(
                conn,
                church.tenant_id,
                world.clock,
                arrival=date(2026, 11, 9),
                reconcile_status=status,
            )
        with tenant_tx(world.pool, church.tenant_id) as conn:
            with pytest.raises(Conflict):
                world.reconciler.sign_off_month(conn, NOV, by=officer, at=world.clock.now())
            # The caller's transaction is still usable after the refusal.
            assert world.reconciler.signoff_status(conn, NOV).signed == 0


def test_two_people_sign_when_the_church_asks_for_two(world: World) -> None:
    church = world.church()
    with tenant_tx(world.pool, church.tenant_id) as conn:
        conn.execute(
            "update tenant_settings set policy = %s",
            (Jsonb(ChurchPolicy(signoffs_required=2).to_json()),),
        )
    first, second = world.officer(church), world.officer(church)
    at = world.clock.now()
    with tenant_tx(world.pool, church.tenant_id) as conn:
        assert world.reconciler.sign_off_month(conn, NOV, by=first, at=at) == 1
        assert not world.reconciler.signoff_status(conn, NOV).complete
        with pytest.raises(Conflict):
            world.reconciler.sign_off_month(conn, NOV, by=first, at=at)
        assert world.reconciler.sign_off_month(conn, NOV, by=second, at=at) == 2
        status = world.reconciler.signoff_status(conn, NOV)
    assert (status.signed, status.required, status.complete) == (2, 2, True)


def test_a_month_cannot_be_signed_before_it_ends_in_the_church_zone(world: World) -> None:
    church = world.church()  # America/New_York
    officer = world.officer(church)
    # 04:59 UTC on 1 December is still 30 November in New York.
    early = datetime(2026, 12, 1, 4, 59, tzinfo=UTC)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        with pytest.raises(Conflict):
            world.reconciler.sign_off_month(conn, NOV, by=officer, at=early)
        with pytest.raises(Conflict):
            world.reconciler.sign_off_month(conn, date(2026, 12, 1), by=officer, at=early)
        just_after = datetime(2026, 12, 1, 5, 0, tzinfo=UTC)
        assert world.reconciler.sign_off_month(conn, NOV, by=officer, at=just_after) == 1


def test_a_month_is_named_by_its_first_day(world: World) -> None:
    church = world.church()
    officer = world.officer(church)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        with pytest.raises(InvalidInput):
            world.reconciler.sign_off_month(
                conn, date(2026, 11, 2), by=officer, at=world.clock.now()
            )
        with pytest.raises(InvalidInput):
            world.reconciler.signoff_status(conn, date(2026, 11, 30))


def test_only_an_active_user_signs(world: World) -> None:
    church = world.church()
    officer = world.officer(church)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        conn.execute("update users set status = 'disabled' where id = %s", (officer,))
        with pytest.raises(Conflict):
            world.reconciler.sign_off_month(conn, NOV, by=officer, at=world.clock.now())
    other_church = world.church()
    with tenant_tx(world.pool, other_church.tenant_id) as conn, pytest.raises(Conflict):
        # Another church's person is not a user here at all.
        world.reconciler.sign_off_month(conn, NOV, by=officer, at=world.clock.now())


@pytest.mark.parametrize(
    ("day", "first", "following"),
    [
        (date(2026, 11, 17), date(2026, 11, 1), date(2026, 12, 1)),
        (date(2026, 12, 31), date(2026, 12, 1), date(2027, 1, 1)),
        (date(2027, 1, 1), date(2027, 1, 1), date(2027, 2, 1)),
    ],
)
def test_month_arithmetic(day: date, first: date, following: date) -> None:
    assert first_of_month(day) == first
    assert next_month(first) == following
