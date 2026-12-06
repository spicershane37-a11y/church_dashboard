# SPDX-License-Identifier: AGPL-3.0-or-later
"""Funds, totals by fund and period, and the lines of a giver's statement (P03)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from giving.contracts.ledger import AdjustmentKind, AttemptKind, FundStatus, GiftStatus, NewGift
from giving.contracts.reasons import GiftEventReason
from giving.core.clock import FakeClock
from giving.core.errors import Conflict, InvalidInput, NotFound
from giving.core.ids import FundId, GiftId, GiverId, PayoutId, new_uuid
from giving.core.money import Cents, SignedCents
from giving.db.pool import Conn, Pool
from tests.fixtures.factories import fake_ref, insert_giver, insert_payout, insert_schedule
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


def test_a_fund_with_a_repeating_gift_being_set_up_is_not_archived(world: World) -> None:
    """Decision 34, in the ledger itself (join note item 6; the web asks first as well). Active
    and paused schedules: ``tests/integration/scheduler/test_scheduler_schedules.py``."""
    with world.tx() as conn:
        insert_schedule(conn, world.tenant_id, world.giver_id, world.fund_id, world.clock)
        assert world.ledger.fund_has_live_schedules(conn, world.fund_id)
        with pytest.raises(Conflict, match="live repeating"):
            world.ledger.archive_fund(conn, world.fund_id, at=world.clock.now())
    with world.tx() as conn:
        assert [f.id for f in world.ledger.list_funds(conn)] == [world.fund_id]  # still open
        conn.execute(
            "update schedules set status = 'cancelled', cancelled_at = %s where fund_id = %s",
            (world.clock.now(), world.fund_id),
        )
        assert not world.ledger.fund_has_live_schedules(conn, world.fund_id)
        world.ledger.archive_fund(conn, world.fund_id, at=world.clock.now())
        assert world.ledger.list_funds(conn) == []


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
            payment=card_payment(when, amount=amount),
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


def test_a_correction_in_a_later_year_lowers_that_years_statement(world: World) -> None:
    """Decision 11 and the ``statement_lines`` contract (review ledger L8): a statement
    takes off every correction whatever its date; the year's totals do not."""
    with world.tx() as conn:
        gift = give(world, conn, 2000, utc(10))
        refund(world, conn, gift, 300, datetime(2027, 2, 1, 15, tzinfo=UTC), "re_FAKE_later")
        lines = world.ledger.statement_lines(conn, world.giver_id, 2026)
        totals = world.ledger.totals_by_fund(conn, start=date(2026, 1, 1), end=date(2027, 1, 1))
    assert [line.amount_cents for line in lines] == [1700]
    assert [(t.gifts_cents, t.adjustments_cents) for t in totals] == [(2000, 0)]


# --- The standard breakdown (decision 12; contract-gaps 48) ------------------------------------

Cells = dict[tuple[FundId, int], tuple[int, frozenset[GiverId]]]


def cells(world: World, conn: Conn, year: int, after: datetime | None, until: datetime) -> Cells:
    found = world.ledger.breakdown(
        conn, year=year, zone=ZONE, recorded_after=after, recorded_until=until
    )
    return {(c.fund_id, c.month): (c.net_cents, c.giver_ids) for c in found}


def test_the_breakdown_counts_what_was_recorded_by_month_with_exact_givers(
    world: World,
) -> None:
    with world.tx() as conn:
        other_fund = world.ledger.create_fund(
            conn, name="Test Fund Bbb", description=None, at=world.clock.now()
        )
        someone = insert_giver(conn, world.tenant_id, world.clock)
        me = world.giver_id
        give(world, conn, 1000, utc(2, month=11))
        give(world, conn, 2000, utc(3, month=11), giver=someone)
        give(world, conn, 3000, utc(4, month=11))  # the same giver again: still two givers
        give(world, conn, 400, utc(5, month=11), fund=other_fund)
        give(world, conn, 700, utc(6, month=11), succeed=False)  # not money
        # 1 December 04:00 UTC is still 30 November in New York.
        late = give(world, conn, 50, utc(1, hour=4), giver=someone)
        december = give(world, conn, 900, utc(2))
        refund(world, conn, december, 100, utc(3), "re_FAKE_b1")
        # A correction counts by when it was recorded, not when the processor dated it.
        world.ledger.record_adjustment(
            conn,
            late,
            kind=AdjustmentKind.REFUND,
            amount_cents=SignedCents(-50),
            processor_ref="re_FAKE_b2",
            occurred_at=utc(1, hour=4),
            zone=ZONE,
            at=utc(4),
        )
        give(world, conn, 6000, datetime(2027, 1, 1, 6, tzinfo=UTC))  # next year in New York
        everything = cells(world, conn, 2026, None, utc(31, hour=23))
        window = cells(world, conn, 2026, utc(2, month=11), utc(1, hour=4))
        next_year = cells(world, conn, 2027, None, datetime(2027, 2, 1, tzinfo=UTC))
    assert everything == {
        (world.fund_id, 11): (1000 + 2000 + 3000 + 50, frozenset({me, someone})),
        (other_fund, 11): (400, frozenset({me})),
        (world.fund_id, 12): (900 - 100 - 50, frozenset({me, someone})),
    }
    # (after, until]: the first gift's own moment is outside, the late one's is inside.
    assert window == {
        (world.fund_id, 11): (2000 + 3000 + 50, frozenset({me, someone})),
        (other_fund, 11): (400, frozenset({me})),
    }
    assert next_year == {(world.fund_id, 1): (6000, frozenset({me}))}


def test_a_cell_that_nets_to_zero_is_still_a_cell_with_its_givers(world: World) -> None:
    """P10's region rule needs every fund-month with anything recorded, even when a gift and
    its full refund cancel out in the month (fix-authz-audit section 4): a net-zero group
    left out would not be counted against the threshold."""
    with world.tx() as conn:
        gift = give(world, conn, 800, utc(2))
        refund(world, conn, gift, 800, utc(3), "re_FAKE_z1")
        found = cells(world, conn, 2026, None, utc(31, hour=23))
    assert found == {(world.fund_id, 12): (0, frozenset({world.giver_id}))}


def test_a_late_success_counts_when_it_was_recorded_not_when_it_is_dated(world: World) -> None:
    """Totals by recorded time (``TotalsApi``): a month stops changing when it ends."""
    with world.tx() as conn:
        gift = world.new_gift(conn, 5000)
        world.ledger.move_gift(
            conn,
            gift.id,
            GiftStatus.SUCCEEDED,
            reason=GiftEventReason.PAYMENT_SUCCEEDED,
            at=utc(2),
            zone=ZONE,
            payment=card_payment(utc(29, month=11)),
        )
        assert world.ledger.get_gift(conn, gift.id).effective_date == date(2026, 11, 29)
        found = cells(world, conn, 2026, None, utc(31))
    assert found == {(world.fund_id, 12): (5000, frozenset({world.giver_id}))}


def test_a_breakdown_needs_a_year_a_zone_and_a_window(world: World) -> None:
    now = world.clock.now()
    wrongs: list[dict[str, object]] = [
        {"year": 0},
        {"year": True},
        {"zone": "Not/AZone"},
        {"recorded_until": now.replace(tzinfo=None)},
        {"recorded_after": now.replace(tzinfo=None)},
        {"recorded_after": now},
        {"recorded_after": now + timedelta(seconds=1)},
    ]
    with world.tx() as conn:
        for wrong in wrongs:
            args: dict[str, object] = {
                "year": 2026,
                "zone": ZONE,
                "recorded_after": None,
                "recorded_until": now,
                **wrong,
            }
            with pytest.raises(InvalidInput):
                world.ledger.breakdown(conn, **args)  # type: ignore[arg-type]
        empty = world.ledger.breakdown(
            conn, year=2026, zone=ZONE, recorded_after=now - timedelta(days=1), recorded_until=now
        )
    assert list(empty) == []


def _payout(
    world: World,
    conn: Conn,
    lines: list[tuple[str, GiftId | None, object]],
    arrival: date = date(2026, 12, 20),
) -> PayoutId:
    """A pulled payout whose lines name gifts (``charge``) or corrections, as reconcile
    writes them."""
    payout = PayoutId(insert_payout(conn, world.tenant_id, world.clock,  # type: ignore[arg-type]
                                    arrival=arrival))  # fmt: skip
    for category, gift, adjustment in lines:
        conn.execute(
            "insert into payout_lines (tenant_id, payout_id, processor_ref, category,"
            " gross_cents, fee_cents, net_cents, gift_id, adjustment_id, created_at)"
            " values (%s, %s, %s, %s, 0, 0, 0, %s, %s, %s)",
            (world.tenant_id, payout, fake_ref("txn"), category, gift, adjustment,
             world.clock.now()),
        )  # fmt: skip
    return payout


def test_the_paid_breakdown_counts_each_deposit_in_its_own_month(world: World) -> None:
    """Fix-round-2 C1 and fix-round-3 item 3 (``LedgerApi.paid_breakdown``): a gift by its
    charge line, a correction by its own line, payout by payout, **all in the month the
    deposit is dated**, never split by the gifts' own dates; a gift on no payout, a deposit
    of another year and a line that only names a gift without being its charge count
    nothing."""
    with world.tx() as conn:
        someone = insert_giver(conn, world.tenant_id, world.clock)
        me = world.giver_id
        first = give(world, conn, 1000, utc(2))
        second = give(world, conn, 2000, utc(3), giver=someone)
        late = give(world, conn, 50, utc(1, hour=4), giver=someone)  # 30 November locally
        give(world, conn, 700, utc(4))  # never paid out
        december = give(world, conn, 6000, utc(30))  # deposited on 2 January
        refund(world, conn, first, 100, utc(5), "re_FAKE_p1")
        ((adjustment,),) = conn.execute("select id from adjustments").fetchall()
        one = _payout(world, conn, [("charge", first, None), ("charge", late, None),
                                     ("refund", None, adjustment)])  # fmt: skip
        two = _payout(world, conn, [("charge", second, None), ("other", first, None)],
                      arrival=date(2026, 11, 30))  # fmt: skip
        three = _payout(world, conn, [("charge", december, None)], arrival=date(2027, 1, 2))
        found = world.ledger.paid_breakdown(conn, year=2026, zone=ZONE,
                                            payout_ids=[one, two, three])  # fmt: skip
        only_two = world.ledger.paid_breakdown(conn, year=2026, zone=ZONE, payout_ids=[two])
        in_2027 = world.ledger.paid_breakdown(conn, year=2027, zone=ZONE, payout_ids=[one, three])
        with pytest.raises(InvalidInput):
            world.ledger.paid_breakdown(conn, year=0, zone=ZONE, payout_ids=[one])

    def shown(cells: object) -> dict[tuple[FundId, int], tuple[int, frozenset[GiverId]]]:
        return {(c.fund_id, c.month): (c.net_cents, c.giver_ids) for c in cells}  # type: ignore[attr-defined]

    assert set(found) == {one, two}
    # A November gift and a December refund in a December deposit: all December.
    assert shown(found[one]) == {(world.fund_id, 12): (1000 + 50 - 100, frozenset({me, someone}))}
    # A December gift (by the gift's date) in a deposit dated 30 November: November.
    assert shown(found[two]) == {(world.fund_id, 11): (2000, frozenset({someone}))}
    assert set(only_two) == {two}
    # A December 2026 gift deposited on 2 January 2027: January 2027, never 2026.
    assert set(in_2027) == {three}
    assert shown(in_2027[three]) == {(world.fund_id, 1): (6000, frozenset({me}))}


# --- Unsettled gifts hold a statement back (decision 11) ---------------------------------------

_REASON_TO = {
    GiftStatus.PENDING: GiftEventReason.CHECKOUT_OPENED,
    GiftStatus.PROCESSING: GiftEventReason.PROCESSOR_ACCEPTED,
    GiftStatus.UNKNOWN: GiftEventReason.OUTCOME_UNKNOWN,
    GiftStatus.CANCELLED: GiftEventReason.GIVER_CANCELLED,
    GiftStatus.FAILED: GiftEventReason.PAYMENT_FAILED,
}


def made(world: World, conn: Conn, when: datetime, to: GiftStatus | None = None) -> GiftId:
    gift = world.ledger.create_gift(
        conn, NewGift(world.giver_id, world.fund_id, world.account_id, Cents(100)), at=when
    )
    if to is not None:
        world.ledger.move_gift(conn, gift.id, to, reason=_REASON_TO[to], at=when, zone=ZONE)
    return gift.id


def test_unsettled_gifts_are_counted_for_every_year_they_could_be_dated_in(
    world: World,
) -> None:
    count = world.ledger.unsettled_gifts_in_year
    with world.tx() as conn:
        assert count(conn, year=2025, zone=ZONE) == 0
        made(world, conn, utc(10, month=6), GiftStatus.PROCESSING)
        made(world, conn, utc(11, month=6), GiftStatus.UNKNOWN)
        made(world, conn, utc(12, month=6), GiftStatus.PENDING)
        made(world, conn, utc(13, month=6))  # created, nothing asked yet: not counted
        made(world, conn, utc(14, month=6), GiftStatus.CANCELLED)
        made(world, conn, utc(15, month=6), GiftStatus.FAILED)
        give(world, conn, 100, utc(16, month=6))
        assert count(conn, year=2026, zone=ZONE) == 3
        assert count(conn, year=2027, zone=ZONE) == 0
        assert count(conn, year=2025, zone=ZONE) == 0
        # A gift being charged right now counts, whatever its status says.
        charging = made(world, conn, utc(17, month=6))
        world.ledger.start_attempt(
            conn, charging, kind=AttemptKind.SAVED_CHARGE, at=utc(17, month=6)
        )
        assert count(conn, year=2026, zone=ZONE) == 4
        # Opened at 22:00 on 31 December in New York: it may be dated either year.
        made(world, conn, datetime(2027, 1, 1, 3, tzinfo=UTC), GiftStatus.PENDING)
        assert count(conn, year=2026, zone=ZONE) == 5
        assert count(conn, year=2027, zone=ZONE) == 1
        # Opened at 01:00 on 1 January: the processor's clock may still say 31 December.
        made(world, conn, datetime(2027, 1, 1, 6, tzinfo=UTC), GiftStatus.PENDING)
        assert count(conn, year=2026, zone=ZONE) == 6
        assert count(conn, year=2027, zone=ZONE) == 2
        # The latest attempt dates a gift: a retry started in January moves it on.
        old = made(world, conn, datetime(2025, 12, 20, 15, tzinfo=UTC), GiftStatus.FAILED)
        assert count(conn, year=2025, zone=ZONE) == 0
        world.ledger.start_attempt(
            conn, old, kind=AttemptKind.SAVED_CHARGE, at=datetime(2026, 1, 10, 15, tzinfo=UTC)
        )
        assert count(conn, year=2025, zone=ZONE) == 0
        assert count(conn, year=2026, zone=ZONE) == 7
        with pytest.raises(InvalidInput):
            count(conn, year=0, zone=ZONE)
        with pytest.raises(InvalidInput):
            count(conn, year=2026, zone="Not/AZone")


def test_a_gift_stuck_from_an_earlier_year_holds_only_its_own(world: World) -> None:
    count = world.ledger.unsettled_gifts_in_year
    with world.tx() as conn:
        stuck = made(world, conn, datetime(2025, 3, 1, 15, tzinfo=UTC))
        world.ledger.start_attempt(
            conn, stuck, kind=AttemptKind.SAVED_CHARGE, at=datetime(2025, 3, 1, 15, tzinfo=UTC)
        )
        assert (count(conn, year=2025, zone=ZONE), count(conn, year=2026, zone=ZONE)) == (1, 0)
