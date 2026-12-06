# SPDX-License-Identifier: AGPL-3.0-or-later
"""Month sign-off (PLAN 6.5; M7; D37): refused while a payout of the month is unchecked or
does not match, once per person, only after the month has ended and a payout pull has seen
it settled (review F5), under the payouts lock (review F6), with totals that add up (F15)."""

from __future__ import annotations

from datetime import UTC, date, datetime

import psycopg
import pytest
from psycopg.types.json import Jsonb

from giving.contracts.authz import ChurchPolicy
from giving.contracts.provider import PayoutLineCategory as C
from giving.core.errors import Conflict, InvalidInput
from giving.core.ids import TenantId, UserId
from giving.db.pool import Conn
from giving.db.tx import tenant_tx
from giving.reconcile import repository
from giving.reconcile.service import first_of_month, next_month
from tests.conftest import TestDatabase
from tests.fixtures.factories import insert_payout
from tests.integration.reconcile.conftest import Church, World, pl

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
            pl(C.FEE, -15, billed_separately=True),
        ],
        arrival=date(2026, 11, 3),
    )
    world.settle(church)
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
        "version": 2,
        "payout_count": 1,
        "payout_cents": 1_000 - 59 + 2_000 - 88 - 300 - 15,
        "net_by_category_cents": {"charge": 941 + 1_912, "refund": -300, "fee": -15},
        "fees_taken_cents": 59 + 88 + 15,
        "gross_by_fund_cents": {str(church.fund_id): 1_000 + 2_000 - 300},
        "linked_fee_cents": 59 + 88,
        "unlinked_net_cents": -15,
    }
    del other_fund_gift


def test_a_month_with_an_unchecked_or_mismatched_payout_cannot_be_signed(world: World) -> None:
    for status in ("pending", "mismatch"):
        church = world.church()
        world.settle(church)
        officer = world.officer(church)
        with tenant_tx(world.pool, church.tenant_id) as conn:
            insert_payout(
                conn,
                church.tenant_id,
                world.clock,
                arrival=date(2026, 11, 9),
                reconcile_status=status,
                amount_cents=0,  # adds up: only the database refuses it
            )
        with tenant_tx(world.pool, church.tenant_id) as conn:
            with pytest.raises(Conflict, match="unchecked"):
                world.reconciler.sign_off_month(conn, NOV, by=officer, at=world.clock.now())
            # The caller's transaction is still usable after the refusal.
            assert world.reconciler.signoff_status(conn, NOV).signed == 0


def test_two_people_sign_when_the_church_asks_for_two(world: World) -> None:
    church = world.church()
    with tenant_tx(world.pool, church.tenant_id) as conn:
        conn.execute(  # migration 0009: only through policy_set (a change one officer may make)
            "select policy_set(%s, %s)",
            (Jsonb(ChurchPolicy(signoffs_required=2).to_json()), world.clock.now()),
        )
    first, second = world.officer(church), world.officer(church)
    world.settle(church)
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
    world.settle(church)
    # 04:59 UTC on 1 December is still 30 November in New York.
    early = datetime(2026, 12, 1, 4, 59, tzinfo=UTC)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        with pytest.raises(Conflict):
            world.reconciler.sign_off_month(conn, NOV, by=officer, at=early)
        with pytest.raises(Conflict):
            world.reconciler.sign_off_month(conn, date(2026, 12, 1), by=officer, at=early)
        just_after = datetime(2026, 12, 1, 5, 0, tzinfo=UTC)
        assert world.reconciler.sign_off_month(conn, NOV, by=officer, at=just_after) == 1


def _sign(world: World, church: Church, officer: UserId) -> int:
    with tenant_tx(world.pool, church.tenant_id) as conn:
        return world.reconciler.sign_off_month(conn, NOV, by=officer, at=world.clock.now())


def test_a_month_is_signed_only_after_a_pull_has_seen_it_settled(world: World) -> None:
    # Review F5: a payout for the 30th the processor already reports, not pulled yet, must
    # not slip past the sign-off.
    church = world.church()
    officer = world.officer(church)
    _, pay = world.gift(church, 1_000)
    early = church.processor.add_payout(
        [pl(C.CHARGE, 1_000, 59, payment=pay)], arrival=date(2026, 11, 3)
    )
    world.reconciler.pull_payouts(church.tenant_id, since=NOV)  # on 1 December, 12:00 UTC
    with pytest.raises(Conflict, match="pulled"):
        _sign(world, church, officer)
    # A day after the month ended in New York (2 December, 05:00 UTC), still no new pull.
    world.clock.set(datetime(2026, 12, 2, 5, 1, tzinfo=UTC))
    with pytest.raises(Conflict, match="pulled"):
        _sign(world, church, officer)
    # The pull now finds the payout of the 30th: it is recorded and judged before any sign-off.
    _, late_pay = world.gift(church, 2_000)
    church.processor.add_payout(
        [pl(C.CHARGE, 2_000, 88, payment=late_pay)], arrival=date(2026, 11, 30)
    )
    world.reconciler.pull_payouts(church.tenant_id, since=NOV)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        assert conn.execute("select count(*) from payouts").fetchone() == (2,)
    assert _sign(world, church, officer) == 1
    del early


def test_a_pull_before_the_settle_time_is_not_enough(world: World) -> None:
    church = world.church()
    officer = world.officer(church)
    church.processor.add_payout([], arrival=date(2026, 12, 1))
    world.clock.set(datetime(2026, 12, 2, 4, 59, tzinfo=UTC))  # 23:59 on 1 December, NY
    world.reconciler.pull_payouts(church.tenant_id, since=NOV)
    world.clock.set(datetime(2026, 12, 3, 12, 0, tzinfo=UTC))
    with pytest.raises(Conflict, match="pulled"):
        _sign(world, church, officer)
    world.reconciler.pull_payouts(church.tenant_id, since=NOV)
    assert _sign(world, church, officer) == 1


def test_every_payout_of_the_month_must_have_been_seen_since_it_settled(world: World) -> None:
    # A payout of the month the last pull did not list (its account could not be read):
    # another payout seen after the month is not enough.
    church = world.church()
    officer = world.officer(church)
    church.processor.add_payout([], arrival=date(2026, 11, 3))
    world.reconciler.pull_payouts(church.tenant_id, since=NOV)
    world.clock.set(datetime(2026, 12, 3, 12, 0, tzinfo=UTC))
    church.processor.payouts = []
    church.processor.add_payout([], arrival=date(2026, 12, 2))
    world.reconciler.pull_payouts(church.tenant_id, since=date(2026, 12, 1))
    with pytest.raises(Conflict, match="pulled"):
        _sign(world, church, officer)


def test_a_month_with_no_payout_at_all_is_signed_after_a_pull(world: World) -> None:
    """Review F5's limit is gone (migration 0003, ``payout_pulls``): a church whose
    processor paid nothing out since the month ended can sign it once a complete pull ran
    after the month settled; before that pull it cannot."""
    church = world.church()
    officer = world.officer(church)
    world.clock.set(datetime(2026, 12, 2, 5, 1, tzinfo=UTC))  # settled in New York
    with pytest.raises(Conflict, match="pulled"):
        _sign(world, church, officer)
    world.reconciler.pull_payouts(church.tenant_id, since=NOV)
    assert _sign(world, church, officer) == 1


def test_a_pull_that_could_not_read_a_payout_of_the_account_is_not_enough(world: World) -> None:
    """Only a pull that read and recorded every payout of the account counts: one payout
    whose lines could not be listed leaves that pull out of sign-off's proof."""
    church = world.church()
    officer = world.officer(church)
    stuck = church.processor.add_payout([], arrival=date(2026, 11, 3))
    church.processor.unlistable.add(stuck.payout_ref)
    world.clock.set(datetime(2026, 12, 3, 12, 0, tzinfo=UTC))
    world.reconciler.pull_payouts(church.tenant_id, since=NOV)
    with pytest.raises(Conflict, match="pulled"):
        _sign(world, church, officer)
    church.processor.unlistable.clear()
    world.reconciler.pull_payouts(church.tenant_id, since=NOV)
    assert _sign(world, church, officer) == 1


def test_the_payouts_lock_is_taken_before_the_totals_are_read(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Review F6: a payout recorded meanwhile would be in the frozen month but not its totals.
    church = world.church()
    officer = world.officer(church)
    world.settle(church)
    order: list[str] = []
    lock, totals = repository.lock_payouts, repository.month_totals

    def spy_lock(conn: Conn, tenant_id: TenantId) -> None:
        order.append("lock")
        lock(conn, tenant_id)

    def spy_totals(conn: Conn, start: date, end: date) -> tuple[dict[str, object], bool]:
        order.append("totals")
        return totals(conn, start, end)

    monkeypatch.setattr(repository, "lock_payouts", spy_lock)
    monkeypatch.setattr(repository, "month_totals", spy_totals)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        world.reconciler.sign_off_month(conn, NOV, by=officer, at=world.clock.now())
        held = conn.execute(
            "select count(*) from pg_locks where locktype = 'advisory' and granted"
            " and pid = pg_backend_pid()"
        ).fetchone()
    assert order == ["lock", "totals"]
    assert held is not None
    assert held[0] >= 1


def test_a_payout_written_while_another_signs_waits_for_the_sign_off(world: World) -> None:
    # The lock itself: a second transaction adding a payout waits until the sign-off ends.
    church = world.church()
    officer = world.officer(church)
    world.settle(church)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        world.reconciler.sign_off_month(conn, NOV, by=officer, at=world.clock.now())
        with world.pool.connection() as other:
            other.execute("set lock_timeout = '200ms'")
            with pytest.raises(psycopg.errors.LockNotAvailable):
                other.execute("select lock_church_payouts(%s)", (church.tenant_id,))


def test_a_month_whose_lines_do_not_add_up_is_not_signed(
    world: World, test_db: TestDatabase
) -> None:
    # Review F15: PLAN 6.5's identity, checked at sign-off. A payout marked matched whose
    # line was changed behind the program's back no longer adds up.
    church = world.church()
    officer = world.officer(church)
    _, pay = world.gift(church, 1_000)
    summary = church.processor.add_payout(
        [pl(C.CHARGE, 1_000, 59, payment=pay)], arrival=date(2026, 11, 3)
    )
    world.settle(church)
    with psycopg.connect(test_db.admin_url) as admin:
        admin.execute("set local session_replication_role = replica")
        admin.execute(
            "update payout_lines set gross_cents = 1001, net_cents = 942 where payment_ref = %s",
            (pay,),
        )
    with pytest.raises(Conflict, match="add up"):
        _sign(world, church, officer)
    del summary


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


@pytest.mark.parametrize("month", [date(9999, 12, 1), date(2201, 1, 1), date(1999, 12, 1)])
def test_a_month_out_of_range_is_refused_plainly(world: World, month: date) -> None:
    """I2-D8: ``9999-12`` (whose next month is year 10000) broke the page; any month outside
    the years the program works in is refused as input, before any arithmetic."""
    church = world.church()
    officer = world.officer(church)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        with pytest.raises(InvalidInput):
            world.reconciler.sign_off_month(conn, month, by=officer, at=world.clock.now())
        with pytest.raises(InvalidInput):
            world.reconciler.signoff_status(conn, month)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        assert world.reconciler.signoff_status(conn, date(2200, 12, 1)).signed == 0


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
