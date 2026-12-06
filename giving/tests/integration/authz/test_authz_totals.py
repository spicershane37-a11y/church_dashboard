# SPDX-License-Identifier: AGPL-3.0-or-later
"""``Totals`` (``contracts.authz.TotalsApi``, decision 12; fix-round-2 C1): published
snapshots in the database, the viewing logged and committed first, no way to ask for
anything but a year, and **each snapshot's window is whole pulled deposits**: only money paid
out in a deposit that is paid and whose books agree is counted, a deposit is counted once per
year, too few new givers roll the deposits into the next window, and by default a year gets at
most one snapshot per calendar month.

Everything runs on the real ledger (``LedgerApi.paid_breakdown``) with payouts written as
reconcile writes them (``tests/integration/authz/books.py``)."""

from __future__ import annotations

import inspect
import threading
from datetime import UTC, date, datetime, timedelta

import pytest
from psycopg import errors

from giving.audit import read_rows
from giving.authz import Totals
from giving.contracts.authz import ChurchPolicy, Period, Role, TotalsApi, TotalsCadence
from giving.contracts.reasons import AccessReason
from giving.core.errors import InvalidInput, PermissionDenied
from giving.db import tenant_tx
from tests.integration.audit.fakes import church_user
from tests.integration.authz.books import ZONE, Books

pytestmark = pytest.mark.db

POLICY = ChurchPolicy()
YEAR = 2026


def figures(
    books: Books, year: int = YEAR
) -> dict[tuple[str | None, int | None, int | None], int | None]:
    with tenant_tx(books.pool, books.tenant_id) as conn:
        view = books.stack.totals.view_totals(
            conn, church_user(books.tenant_id, Role.LEADER), year=year, policy=POLICY,
            at=books.clock.now(),
        )  # fmt: skip
    return {
        (None if c.fund_id is None else str(c.fund_id), c.period.quarter, c.period.month):
        c.net_cents
        for c in view.cells
    }  # fmt: skip


def counted(books: Books) -> list[tuple[str, int, int]]:
    """Each payout counted, the year, and the seq of the snapshot that counted it."""
    with tenant_tx(books.pool, books.tenant_id) as conn:
        return [
            (str(p), int(y), int(s))
            for p, y, s in conn.execute(
                "select t.payout_id, t.year, s.seq from totals_payouts t"
                " join totals_snapshots s on s.id = t.snapshot_id order by s.seq, t.payout_id"
            )
        ]


def test_a_screen_can_ask_for_a_year_and_nothing_else() -> None:
    """Review F1: no range, no tree, no root. The signature is the contract's."""
    params = list(inspect.signature(Totals.view_totals).parameters)
    assert params == list(inspect.signature(TotalsApi.view_totals).parameters)
    assert set(params) == {"self", "conn", "principal", "year", "policy", "at"}
    import giving.authz

    assert not hasattr(giving.authz, "protect_totals")


def test_totals_count_only_money_in_deposits_paid_and_agreed_and_the_viewing_is_logged_first(
    books: Books,
) -> None:
    leader = church_user(books.tenant_id, Role.LEADER)
    with tenant_tx(books.pool, books.tenant_id) as conn:
        empty = books.stack.totals.view_totals(
            conn, leader, year=YEAR, policy=POLICY, at=books.clock.now()
        )
    assert (empty.snapshot_seq, empty.published_at, empty.cells) == (None, None, ())
    building = [books.gift(n) for n in range(3)]
    missions = books.gift(3, fund=1)
    unpaid = books.gift(4)  # never paid out: in no total
    assert books.publish() is None  # nothing paid out yet
    waiting = books.payout([*building, missions], status="in_transit")
    assert books.publish() is None  # not yet in the bank
    with tenant_tx(books.pool, books.tenant_id) as conn:
        conn.execute("update payouts set processor_status = 'paid', reconcile_status ="
                     " 'mismatch', mismatch_cents = 1 where id = %s", (waiting,))  # fmt: skip
    assert books.publish() is None  # in the bank, but the books do not agree yet
    with tenant_tx(books.pool, books.tenant_id) as conn:
        conn.execute("update payouts set reconcile_status = 'matched', mismatch_cents = 0"
                     " where id = %s", (waiting,))  # fmt: skip
    at = books.clock.now()
    assert books.publish(at=at) == 1
    assert counted(books) == [(str(waiting), YEAR, 1)]
    del unpaid

    class RenderError(Exception):
        pass

    with pytest.raises(RenderError), tenant_tx(books.pool, books.tenant_id) as conn:
        view = books.stack.totals.view_totals(
            conn, leader, year=YEAR, policy=POLICY, at=books.clock.now()
        )
        raise RenderError
    assert view.snapshot_seq == 1
    assert view.published_at == at
    shown = {(c.fund_id, c.period): c.net_cents for c in view.cells}
    assert shown[(None, Period(YEAR))] == 4_000  # the unpaid gift is in no total
    assert shown[(books.funds[1], Period(YEAR))] is None  # one giver
    assert shown[(books.funds[0], Period(YEAR))] is None  # else missions by difference
    assert shown[(books.funds[0], Period(YEAR, 1, 1))] == 0  # nobody gave in January
    assert view.cells[0].fund_id is None  # the church's year first
    with tenant_tx(books.pool, books.tenant_id) as conn:
        logged = [(r.action, r.subject_kind, r.subject_id, r.data) for r in read_rows(conn)]
    views = [entry for entry in logged if entry[0] == "view_totals"]
    assert views[0] == ("view_totals", "totals", "2026", '{"snapshot_id":null,"year":2026}')
    assert '"snapshot_id":"' in views[1][3]  # logged although the page then failed


def test_only_those_the_church_allows_see_totals_and_each_refusal_is_logged(
    books: Books,
) -> None:
    steward = church_user(books.tenant_id, Role.STEWARD, code=AccessReason.GIVER_ASKED)
    totals = books.stack.totals
    with pytest.raises(PermissionDenied), tenant_tx(books.pool, books.tenant_id) as conn:
        totals.view_totals(conn, steward, year=YEAR, policy=POLICY, at=books.clock.now())
    with pytest.raises(InvalidInput), tenant_tx(books.pool, books.tenant_id) as conn:
        totals.view_totals(conn, church_user(books.tenant_id, Role.LEADER), year=1999,
                           policy=POLICY, at=books.clock.now())  # fmt: skip
    with tenant_tx(books.pool, books.tenant_id) as conn:
        assert [(r.action, r.subject_kind, r.subject_id, r.data) for r in read_rows(conn)] == [
            (
                "access.denied",
                "totals",
                "2026",
                '{"action":"view_totals","deny_reason":"not_permitted"}',
            )
        ]


def test_a_window_is_whole_deposits_and_too_few_new_givers_roll_into_the_next(
    books: Books,
) -> None:
    """Review F1 (E2): one more gift never moves a figure alone. A deposit from one new giver
    publishes nothing; it rolls into the next window, which then counts it with the next
    deposits (each deposit counted once); a cell changed by fewer than three is hidden."""
    first = books.payout([books.gift(n) for n in range(3)] + [books.gift(n, 1) for n in range(3)])
    assert books.publish() == 1
    before = figures(books)
    lone = books.payout([books.gift(9, cents=1_000)])
    assert books.publish() is None
    assert figures(books) == before
    two = books.payout([books.gift(n, 1) for n in (10, 11)])
    assert books.publish() == 2
    after = figures(books)
    assert after[(None, None, None)] == before[(None, None, None)] + 3_000
    assert after[(str(books.funds[0]), 4, 12)] is None  # one giver changed it in the window
    assert before[(str(books.funds[0]), 4, 12)] == 3_000
    assert counted(books) == sorted(
        [(str(first), YEAR, 1)] + [(str(p), YEAR, 2) for p in (lone, two)],
        key=lambda row: (row[2], row[0]),
    )
    assert books.publish() is None  # nothing new: no empty window


def test_by_default_a_year_gets_at_most_one_snapshot_a_month(books: Books) -> None:
    books.clock.set(datetime(2026, 12, 3, 17, tzinfo=UTC))
    books.payout([books.gift(n) for n in range(3)])
    assert books.publish(cadence=TotalsCadence.MONTHLY) == 1
    books.payout([books.gift(n) for n in range(3, 6)])
    late = [books.gift(n) for n in range(6, 9)]  # paid out in January
    assert books.publish(cadence=TotalsCadence.MONTHLY) is None  # same month
    # The last minute of December in the church's zone (January in UTC): still waits.
    assert books.publish(cadence=TotalsCadence.MONTHLY, year=2026,
                         at=datetime(2027, 1, 1, 4, 59, tzinfo=UTC)) is None  # fmt: skip
    assert books.publish(cadence=TotalsCadence.MONTHLY, year=2026,
                         at=datetime(2027, 1, 1, 5, 0, tzinfo=UTC)) == 2  # fmt: skip
    # Per deposit, the church may publish again at once (a change needing two officers).
    books.clock.set(datetime(2027, 1, 2, 17, tzinfo=UTC))
    books.payout(late)
    assert books.publish(cadence=TotalsCadence.MONTHLY, year=2026) is None
    assert books.publish(cadence=TotalsCadence.PER_DEPOSIT, year=2026) == 3


def test_a_deposit_across_the_year_end_is_counted_in_the_year_it_is_dated(books: Books) -> None:
    """Fix-round-3 item 3: a deposit's money is counted in the month (and year) the deposit
    is dated, never split by the gifts' own dates. Gifts of 31 December and 1 January paid
    out together on 4 January are all January 2027's."""
    books.clock.set(datetime(2026, 12, 31, 16, tzinfo=UTC))
    december = [books.gift(n) for n in range(3)]
    books.clock.set(datetime(2027, 1, 1, 16, tzinfo=UTC))
    january = [books.gift(n) for n in range(3, 6)]
    both = books.payout([*december, *january], arrival=date(2027, 1, 4))
    assert books.publish(year=2026) is None  # nothing deposited in 2026
    assert books.publish(year=2027) == 1
    assert sorted(counted(books)) == [(str(both), 2027, 1)]
    shown = figures(books, 2027)
    assert shown[(None, None, None)] == 6_000
    fund = str(books.funds[0])
    assert shown[(fund, 1, 1)] == 6_000  # January: the deposit's month
    assert shown[(fund, 1, 2)] == 0


def test_a_years_snapshot_records_only_the_deposits_dated_in_it(books: Books) -> None:
    """The 2026 snapshot counts (and records as counted) the 2026 deposit only; the 2027
    deposit waits for 2027's."""
    early = books.payout([books.gift(n) for n in range(3)], arrival=date(2026, 12, 30))
    late = books.payout([books.gift(n) for n in range(3, 6)], arrival=date(2027, 1, 4))
    assert books.publish(year=2026) == 1
    assert sorted(counted(books)) == [(str(early), 2026, 1)]
    assert books.publish(year=2027) == 1
    assert sorted(counted(books)) == sorted([(str(early), 2026, 1), (str(late), 2027, 1)])


def test_two_deposits_of_one_window_are_each_in_their_own_month(books: Books) -> None:
    """One window, two deposits: one dated 30 November holding December gifts' money is
    November's; one dated 1 December is December's."""
    books.payout([books.gift(n) for n in range(3)], arrival=date(2026, 11, 30))
    books.payout([books.gift(n) for n in range(3, 6)], arrival=date(2026, 12, 1))
    assert books.publish() == 1
    shown = figures(books)
    fund = str(books.funds[0])
    assert (shown[(fund, 4, 11)], shown[(fund, 4, 12)]) == (3_000, 3_000)


def test_refunds_on_a_deposit_are_counted_with_it(books: Books) -> None:
    gifts = [books.gift(n) for n in range(3)]
    refunds = tuple(books.refund(g) for g in gifts)
    books.payout(gifts, refunds)
    assert books.publish() == 1
    assert figures(books)[(None, None, None)] == 3 * (1_000 - 300)


def test_the_churchs_threshold_is_the_one_used(books: Books) -> None:
    """Review F15 (M12): four givers are hidden when the church asks for five."""
    books.payout([books.gift(n) for n in range(4)] + [books.gift(n, 1) for n in range(4, 8)])
    assert books.publish(k=5) == 1
    shown = figures(books)
    assert shown[(str(books.funds[0]), None, None)] is None
    assert shown[(str(books.funds[1]), None, None)] is None
    assert shown[(None, None, None)] == 8_000


def test_two_publishers_at_once_publish_one_snapshot(books: Books) -> None:
    """``LockName.TOTALS_SNAPSHOT``: the second waits, then sees the deposits counted."""
    books.payout([books.gift(n) for n in range(3)])
    both_inside = threading.Barrier(2, timeout=10)
    results: list[int | Exception | None] = []
    policy = ChurchPolicy(totals_cadence=TotalsCadence.PER_DEPOSIT)

    def run() -> None:
        try:
            with tenant_tx(books.pool, books.tenant_id) as conn:
                conn.execute("select 1")
                both_inside.wait()
                results.append(
                    books.stack.totals.publish_snapshot(
                        conn,
                        year=YEAR,
                        policy=policy,
                        zone=ZONE,
                        at=books.clock.now() + timedelta(hours=1),
                    )
                )
        except errors.UniqueViolation as exc:
            results.append(exc)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(results, key=str) == [1, None]


def test_snapshots_and_what_they_counted_cannot_be_changed_by_the_program(books: Books) -> None:
    books.payout([books.gift(n) for n in range(3)])
    assert books.publish() == 1
    for sql in (
        "update totals_snapshot_cells set net_cents = 1 where hidden = false",
        "update totals_payouts set year = 2027",
        "delete from totals_payouts",
    ):
        with (
            pytest.raises(errors.InsufficientPrivilege),
            tenant_tx(books.pool, books.tenant_id) as conn,
        ):
            conn.execute(sql)
