# SPDX-License-Identifier: AGPL-3.0-or-later
"""Funds, totals by fund and period, and the lines of a giver's statement (P03)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from giving.contracts.ledger import AdjustmentKind, FundStatus, GiftStatus, NewGift
from giving.contracts.reasons import GiftEventReason
from giving.core.clock import FakeClock
from giving.core.errors import Conflict, InvalidInput, NotFound
from giving.core.ids import FundId, GiftId, GiverId, new_uuid
from giving.core.money import Cents, SignedCents
from giving.db.pool import Conn, Pool
from tests.fixtures.factories import insert_giver
from tests.integration.ledger.support import ZONE, World, card_payment, make_world


@pytest.fixture
def world(app_pool: Pool, clock: FakeClock) -> World:
    return make_world(app_pool, clock)


# --- Funds ------------------------------------------------------------------------------------


def test_funds_are_made_tidy_listed_by_name_and_archived_once(world: World) -> None:
    with world.tx() as conn:
        building = world.ledger.create_fund(
            conn, name="  Test Fund Building ", description="  For the roof. ", at=world.clock.now()
        )
        missions = world.ledger.create_fund(
            conn, name="test fund missions", description="   ", at=world.clock.now()
        )
        funds = world.ledger.list_funds(conn)
        assert [f.name for f in funds] == [
            "Test Fund Building",
            "Test Fund General",
            "test fund missions",
        ]
        assert funds[0].description == "For the roof."
        assert funds[2].description is None
        world.clock.advance(timedelta(days=1))
        world.ledger.archive_fund(conn, building, at=world.clock.now())
        world.ledger.archive_fund(conn, building, at=world.clock.now())
        assert [f.id for f in world.ledger.list_funds(conn)] == [world.fund_id, missions]
        every = world.ledger.list_funds(conn, include_archived=True)
        assert [f.status for f in every] == [
            FundStatus.ARCHIVED,
            FundStatus.ACTIVE,
            FundStatus.ACTIVE,
        ]
        with pytest.raises(NotFound):
            world.ledger.archive_fund(conn, FundId(new_uuid()), at=world.clock.now())


@pytest.mark.parametrize(
    ("name", "description"),
    [("", None), ("   ", None), ("x" * 101, None), ("Test Fund Long", "y" * 1001)],
)
def test_bad_fund_names_and_descriptions_are_refused(
    world: World, name: str, description: str | None
) -> None:
    with world.tx() as conn, pytest.raises(InvalidInput):
        world.ledger.create_fund(conn, name=name, description=description, at=world.clock.now())


def test_a_fund_name_is_used_once_whatever_its_case(world: World) -> None:
    with world.tx() as conn:
        with pytest.raises(Conflict):
            world.ledger.create_fund(
                conn, name="TEST FUND GENERAL", description=None, at=world.clock.now()
            )
        with pytest.raises(InvalidInput):
            world.ledger.create_fund(
                conn,
                name="Test Fund Naive",
                description=None,
                at=world.clock.now().replace(tzinfo=None),
            )
        with pytest.raises(InvalidInput):
            world.ledger.archive_fund(
                conn, world.fund_id, at=world.clock.now().replace(tzinfo=None)
            )
        assert len(world.ledger.list_funds(conn)) == 1  # the transaction is still usable


# --- Totals and statements --------------------------------------------------------------------


def give(
    world: World,
    conn: Conn,
    amount: int,
    when: datetime,
    *,
    fund: FundId | None = None,
    giver: GiverId | None = None,
    succeed: bool = True,
) -> GiftId:
    gift = world.ledger.create_gift(
        conn,
        NewGift(giver or world.giver_id, fund or world.fund_id, world.account_id, Cents(amount)),
        at=when,
    )
    if succeed:
        world.ledger.move_gift(
            conn,
            gift.id,
            GiftStatus.SUCCEEDED,
            reason=GiftEventReason.PAYMENT_SUCCEEDED,
            at=when,
            zone=ZONE,
            payment=card_payment(when),
        )
    return gift.id


def refund(world: World, conn: Conn, gift: GiftId, amount: int, when: datetime, ref: str) -> None:
    world.ledger.record_adjustment(
        conn,
        gift,
        kind=AdjustmentKind.REFUND,
        amount_cents=SignedCents(-amount),
        processor_ref=ref,
        occurred_at=when,
        zone=ZONE,
        at=when,
    )


def utc(day: int, hour: int = 15, month: int = 12, year: int = 2026) -> datetime:
    return datetime(year, month, day, hour, 0, tzinfo=UTC)


def test_totals_count_succeeded_gifts_and_corrections_by_their_own_dates(world: World) -> None:
    with world.tx() as conn:
        other_fund = world.ledger.create_fund(
            conn, name="Test Fund Aaa", description=None, at=world.clock.now()
        )
        empty_fund = world.ledger.create_fund(
            conn, name="Test Fund Zzz", description=None, at=world.clock.now()
        )
        someone = insert_giver(conn, world.tenant_id, world.clock)
        a = give(world, conn, 1000, utc(2))
        give(world, conn, 2000, utc(3), giver=someone)
        give(world, conn, 3000, utc(4))  # the same giver as the first
        give(world, conn, 700, utc(5), succeed=False)  # never succeeded: not money
        give(world, conn, 400, utc(6), fund=other_fund)
        give(world, conn, 9000, utc(1, hour=4))  # 30 November in New York: before the period
        give(world, conn, 8000, utc(8, hour=4))  # 7 December in New York: the end is not in it
        early = give(world, conn, 5000, utc(20, month=11))  # before the period ...
        refund(world, conn, early, 500, utc(3), "re_FAKE_in")  # ... refunded in it
        refund(world, conn, a, 100, utc(9), "re_FAKE_out")  # refunded after the period
        totals = world.ledger.totals_by_fund(conn, start=date(2026, 12, 1), end=date(2026, 12, 7))
    by_fund = {t.fund_id: t for t in totals}
    assert [t.fund_id for t in totals] == [other_fund, world.fund_id]  # by fund name
    assert empty_fund not in by_fund
    general = by_fund[world.fund_id]
    assert (general.gifts_cents, general.adjustments_cents, general.net_cents) == (
        6000,
        -500,
        5500,
    )
    assert (general.gift_count, general.giver_count) == (3, 2)
    small = by_fund[other_fund]
    assert (small.gifts_cents, small.net_cents, small.gift_count, small.giver_count) == (
        400,
        400,
        1,
        1,
    )


def test_a_period_ends_after_it_starts(world: World) -> None:
    with world.tx() as conn:
        assert world.ledger.totals_by_fund(conn, start=date(2026, 1, 1), end=date(2026, 1, 1)) == []
        with pytest.raises(InvalidInput):
            world.ledger.totals_by_fund(conn, start=date(2026, 1, 2), end=date(2026, 1, 1))


def test_a_statement_lists_the_givers_gifts_of_the_year_after_corrections(world: World) -> None:
    with world.tx() as conn:
        someone = insert_giver(conn, world.tenant_id, world.clock)
        new_year = give(world, conn, 1000, datetime(2027, 1, 1, 4, 0, tzinfo=UTC))  # 2026 in NY
        part = give(world, conn, 2000, utc(10))
        whole = give(world, conn, 3000, utc(11))
        give(world, conn, 4000, utc(12), giver=someone)
        give(world, conn, 500, utc(13), succeed=False)
        give(world, conn, 600, datetime(2026, 1, 1, 4, 0, tzinfo=UTC))  # 2025 in New York
        refund(world, conn, part, 500, utc(15), "re_FAKE_p")
        refund(world, conn, whole, 3000, utc(15), "re_FAKE_w")
        lines = world.ledger.statement_lines(conn, world.giver_id, 2026)
    assert [(line.gift_id, line.effective_date, line.amount_cents) for line in lines] == [
        (part, date(2026, 12, 10), 1500),
        (new_year, date(2026, 12, 31), 1000),
    ]
    assert {line.fund_id for line in lines} == {world.fund_id}


@pytest.mark.parametrize("year", [0, 9999, True, "2026"])
def test_a_statement_year_is_a_year(world: World, year: object) -> None:
    with world.tx() as conn, pytest.raises(InvalidInput):
        world.ledger.statement_lines(conn, world.giver_id, year)  # type: ignore[arg-type]
