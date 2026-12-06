# SPDX-License-Identifier: AGPL-3.0-or-later
"""``Deposits.decide_splits`` on the database (follow-ups note items 1 and 2): each payout's
split is decided once, when it is ready (paid, every money line one of the ledger's entries,
every entry in a published window: a totals snapshot counted its deposit), by
``plan_splits``; until then and when hidden it is shown total only. The rule itself is
proved by the oracle (``tests/property/authz/test_authz_deposits_oracle.py``); these tests
check the reading of the books and the storing."""

from __future__ import annotations

import psycopg
import pytest

from giving.contracts.authz import ChurchPolicy, Role
from giving.db import tenant_tx
from tests.fixtures.factories import fake_ref
from tests.integration.audit.fakes import church_user
from tests.integration.authz.books import Books

pytestmark = pytest.mark.db

ZONE = "America/New_York"
POLICY = ChurchPolicy()


def test_a_deposit_is_decided_once_its_window_is_published_and_then_never_again(
    books: Books,
) -> None:
    gifts = [books.gift(n) for n in range(3)]
    pid = books.payout(gifts)
    assert books.decide() == 0  # the gifts' totals are not published yet
    assert books.splits() == {}
    assert books.publish() == 1
    assert books.decide() == 1
    assert books.splits() == {pid: ("shown", 3)}
    assert books.decide(threshold=5) == 0  # decided for good
    assert books.splits() == {pid: ("shown", 3)}
    with (
        pytest.raises(psycopg.errors.InsufficientPrivilege),
        tenant_tx(books.pool, books.tenant_id) as conn,
    ):
        conn.execute("update deposit_splits set split = 'hidden'")


def test_each_entry_is_placed_in_its_deposits_month(books: Books) -> None:
    """Fix-round-3 item 3: the planner places each entry in the cell the totals counted it
    in: the snapshot that counted its deposit, in the year and month the deposit is dated,
    whatever the gift's own date."""
    from datetime import date

    from giving.authz.deposits import read_entries

    gifts = [books.gift(n) for n in range(3)]  # recorded in December
    books.payout(gifts, arrival=date(2026, 11, 30))
    with tenant_tx(books.pool, books.tenant_id) as conn:
        before, _ = read_entries(conn, ZONE)
    assert {e.cell for e in before} == {None}  # not counted yet
    assert books.publish() == 1
    with tenant_tx(books.pool, books.tenant_id) as conn:
        entries, _ = read_entries(conn, ZONE)
    assert {e.cell for e in entries} == {(2026, 1, 11)}


def test_money_not_paid_out_is_in_no_window_and_a_lone_deposit_rolls_into_the_next(
    books: Books,
) -> None:
    """Fix-round-2 C1: a totals window is whole pulled deposits. The fourth gift, not yet
    paid out, is in no total and no window; paid out alone it is too few givers, so its
    deposit waits (no cell, not decided) and rolls into the next window with two more."""
    gifts = [books.gift(n) for n in range(4)]
    first = books.payout(gifts[:3])
    assert books.publish() == 1
    assert books.decide() == 1
    assert books.splits() == {first: ("shown", 3)}
    second = books.payout(gifts[3:])
    assert books.publish() is None  # one giver: rolled into the next window
    assert books.decide() == 0  # its money is in no published window yet
    third = books.payout([books.gift(n) for n in (4, 5)])
    assert books.publish() == 2
    assert books.decide() == 2
    # Each is from fewer than three givers: hidden (rule 1); together they are the window.
    assert books.splits() == {
        first: ("shown", 3), second: ("hidden", 3), third: ("hidden", 3)
    }  # fmt: skip


def test_a_payout_not_paid_or_with_money_the_ledger_does_not_hold_is_never_decided(
    books: Books,
) -> None:
    in_transit = books.payout([books.gift(n) for n in range(3)], status="in_transit")
    unknown = books.payout([books.gift(n) for n in range(3, 6)], unknown_charge=True)
    assert books.publish() is None  # neither counts in the totals yet
    assert books.decide() == 0
    assert books.splits() == {}
    with tenant_tx(books.pool, books.tenant_id) as conn:
        conn.execute("update payouts set processor_status = 'paid' where id = %s", (in_transit,))
    assert books.publish() == 1
    # The unknown charge's deposit still waits: a giver's money no gift explains, and its
    # books do not agree, so its gifts are in no total either.
    assert books.decide() == 1
    assert set(books.splits()) == {in_transit}
    assert unknown not in books.splits()
    # Hidden by hand (an operator), it is read back with only the entries the ledger holds,
    # and nothing else changes.
    with tenant_tx(books.pool, books.tenant_id) as conn:
        conn.execute(
            "insert into deposit_splits (tenant_id, payout_id, split, threshold, decided_at)"
            " values (%s, %s, 'hidden', 3, %s)",
            (books.tenant_id, unknown, books.clock.now()),
        )
    assert books.decide() == 0
    assert books.splits()[unknown] == ("hidden", 3)


def test_corrections_are_folded_or_shown_apart_as_their_givers_allow(books: Books) -> None:
    gifts = [books.gift(n) for n in range(3)]
    one = books.refund(gifts[0])
    folded = books.payout(gifts, (one,))
    assert books.publish() == 1
    more = [books.gift(n, fund=1) for n in range(3, 6)]
    three = tuple(books.refund(g) for g in more)
    apart = books.payout(more, three)
    assert books.publish() == 2
    assert books.decide() == 2
    assert books.splits() == {folded: ("shown", 3), apart: ("shown_corrections_apart", 3)}
    officer = church_user(books.tenant_id, Role.OFFICER)
    with tenant_tx(books.pool, books.tenant_id) as conn:
        view = books.stack.deposits.view_deposit(
            conn, officer, str(folded), policy=POLICY, at=books.clock.now()
        )
        view_apart = books.stack.deposits.view_deposit(
            conn, officer, str(apart), policy=POLICY, at=books.clock.now()
        )
    assert view.corrections_cents is None
    assert [row.gross_cents for row in view.funds] == [2_700]  # 3,000 less the one refund
    assert view_apart.corrections_cents == -900
    assert [row.gross_cents for row in view_apart.funds] == [3_000]


def test_a_line_naming_a_gift_that_is_not_its_charge_does_not_place_it(books: Books) -> None:
    """Fix-round-2 C1: an entry lies in the window of the deposit holding its own charge
    (or correction) line; a processor line that only names the gift (an adjustment of the
    processor's own, say) in another deposit does not move it there."""
    gifts = [books.gift(n) for n in range(3)]
    paid = books.payout(gifts)
    other = books.payout([books.gift(n) for n in range(3, 6)])
    with tenant_tx(books.pool, books.tenant_id) as conn:
        conn.execute(
            "insert into payout_lines (tenant_id, payout_id, processor_ref, category,"
            " gross_cents, fee_cents, net_cents, gift_id, created_at)"
            " values (%s, %s, %s, 'other', -1, 0, -1, %s, %s)",
            (books.tenant_id, other, fake_ref("txn"), gifts[0], books.clock.now()),
        )
    assert books.publish() == 1
    assert books.decide() == 2
    assert books.splits()[paid] == ("shown", 3)
