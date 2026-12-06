# SPDX-License-Identifier: AGPL-3.0-or-later
"""``Deposits.decide_splits`` on the database (follow-ups note items 1 and 2): each payout's
split is decided once, when it is ready (paid, every money line one of the ledger's entries,
every entry in a published and settled window), by ``plan_splits``; until then and when
hidden it is shown total only. The rule itself is proved by the oracle
(``tests/property/authz/test_authz_deposits_oracle.py``); these tests check the reading of
the books and the storing."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

import psycopg
import pytest

from giving.contracts.authz import ChurchPolicy, Role
from giving.core.clock import FakeClock
from giving.core.ids import FundId, GiftId, GiverId, PayoutId, TenantId
from giving.db import tenant_tx
from giving.db.pool import Pool
from tests.fixtures.factories import (
    fake_ref,
    insert_fund,
    insert_gift,
    insert_giver,
    insert_payout,
    make_church,
    succeed_gift,
)
from tests.fixtures.real_stack import RealStack
from tests.integration.audit.fakes import church_user

pytestmark = pytest.mark.db

ZONE = "America/New_York"
POLICY = ChurchPolicy()


@dataclass
class Books:
    pool: Pool
    clock: FakeClock
    stack: RealStack
    tenant_id: TenantId
    funds: list[FundId]
    givers: list[GiverId] = field(default_factory=list)

    def giver(self, n: int) -> GiverId:
        while len(self.givers) <= n:
            with tenant_tx(self.pool, self.tenant_id) as conn:
                self.givers.append(insert_giver(conn, self.tenant_id, self.clock))
        return self.givers[n]

    def gift(self, giver: int, fund: int = 0, cents: int = 1_000) -> GiftId:
        with tenant_tx(self.pool, self.tenant_id) as conn:
            gift = insert_gift(conn, self.tenant_id, self.giver(giver), self.funds[fund],
                               self.clock, amount_cents=cents)  # fmt: skip
            succeed_gift(conn, gift, self.clock)
        self.clock.advance(timedelta(minutes=1))
        return gift

    def refund(self, gift: GiftId, cents: int = 300) -> str:
        now = self.clock.now()
        with tenant_tx(self.pool, self.tenant_id) as conn:
            row = conn.execute(
                "insert into adjustments (tenant_id, gift_id, kind, amount_cents, processor_ref,"
                " occurred_at, recorded_at, effective_date) values (%s, %s, 'refund', %s, %s,"
                " %s, %s, %s) returning id::text",
                (self.tenant_id, gift, -cents, fake_ref("re"), now, now, now.date()),
            ).fetchone()
        assert row is not None
        self.clock.advance(timedelta(minutes=1))
        return str(row[0])

    def payout(
        self,
        gifts: list[GiftId],
        refunds: tuple[str, ...] = (),
        *,
        status: str = "paid",
        unknown_charge: bool = False,
    ) -> PayoutId:
        with tenant_tx(self.pool, self.tenant_id) as conn:
            pid = PayoutId(insert_payout(conn, self.tenant_id, self.clock,
                                         arrival=date(2026, 12, 1)))  # type: ignore[arg-type]  # fmt: skip
            conn.execute("update payouts set processor_status = %s where id = %s", (status, pid))
            lines = [("charge", 1_000, gift, None) for gift in gifts]
            lines += [("refund", -300, None, refund) for refund in refunds]
            if unknown_charge:
                lines.append(("charge", 1_000, None, None))
            lines.append(("fee", -50, None, None))
            for category, gross, gift, adjustment in lines:
                conn.execute(
                    "insert into payout_lines (tenant_id, payout_id, processor_ref, category,"
                    " gross_cents, fee_cents, net_cents, gift_id, adjustment_id, created_at)"
                    " values (%s, %s, %s, %s, %s, 0, %s, %s, %s, %s)",
                    (self.tenant_id, pid, fake_ref("txn"), category, gross, gross, gift,
                     adjustment, self.clock.now()),
                )  # fmt: skip
        return pid

    def snapshot(self) -> None:
        """A totals snapshot published now (as ``Totals.publish_snapshot`` stores it)."""
        now = self.clock.now()
        with tenant_tx(self.pool, self.tenant_id) as conn:
            row = conn.execute(
                "select coalesce(max(seq), 0) + 1 from totals_snapshots where year = %s",
                (now.year,),
            ).fetchone()
            assert row is not None
            conn.execute(
                "insert into totals_snapshots (tenant_id, year, seq, watermark_at, published_at)"
                " values (%s, %s, %s, %s, %s)",
                (self.tenant_id, now.year, row[0], now, now),
            )
        self.clock.advance(timedelta(minutes=1))

    def decide(self, threshold: int = 3) -> int:
        with tenant_tx(self.pool, self.tenant_id) as conn:
            return self.stack.deposits.decide_splits(
                conn,
                policy=ChurchPolicy(small_group_threshold=threshold),
                zone=ZONE,
                at=self.clock.now(),
            )

    def splits(self) -> dict[PayoutId, tuple[str, int]]:
        with tenant_tx(self.pool, self.tenant_id) as conn:
            return {
                PayoutId(p): (str(s), int(t))
                for p, s, t in conn.execute(
                    "select payout_id, split, threshold from deposit_splits"
                )
            }


@pytest.fixture
def books(real_stack: RealStack) -> Books:
    clock = real_stack.clock
    tid = make_church(real_stack.pool, clock).tenant_id
    with tenant_tx(real_stack.pool, tid) as conn:
        funds = [insert_fund(conn, tid, clock), insert_fund(conn, tid, clock)]
    return Books(real_stack.pool, clock, real_stack, tid, funds)


def test_a_deposit_is_decided_once_its_window_is_published_and_then_never_again(
    books: Books,
) -> None:
    gifts = [books.gift(n) for n in range(3)]
    pid = books.payout(gifts)
    assert books.decide() == 0  # the gifts' totals are not published yet
    assert books.splits() == {}
    books.snapshot()
    assert books.decide() == 1
    assert books.splits() == {pid: ("shown", 3)}
    assert books.decide(threshold=5) == 0  # decided for good
    assert books.splits() == {pid: ("shown", 3)}
    with (
        pytest.raises(psycopg.errors.InsufficientPrivilege),
        tenant_tx(books.pool, books.tenant_id) as conn,
    ):
        conn.execute("update deposit_splits set split = 'hidden'")


def test_a_window_with_money_not_yet_paid_out_waits(books: Books) -> None:
    gifts = [books.gift(n) for n in range(4)]
    first = books.payout(gifts[:3])
    books.snapshot()
    assert books.decide() == 0  # the fourth gift of the window is on no payout yet
    second = books.payout(gifts[3:])
    assert books.decide() == 2
    # The fourth gift alone in its deposit: hidden, and the other with it, or its fund comes
    # out of the window's total by difference (rules 2 and 3).
    assert books.splits() == {first: ("hidden", 3), second: ("hidden", 3)}


def test_a_payout_not_paid_or_with_money_the_ledger_does_not_hold_is_never_decided(
    books: Books,
) -> None:
    in_transit = books.payout([books.gift(n) for n in range(3)], status="in_transit")
    unknown = books.payout([books.gift(n) for n in range(3, 6)], unknown_charge=True)
    books.snapshot()
    assert books.decide() == 0
    assert books.splits() == {}
    with tenant_tx(books.pool, books.tenant_id) as conn:
        conn.execute("update payouts set processor_status = 'paid' where id = %s", (in_transit,))
    # The unknown charge's deposit still waits: a giver's money no gift explains. (The two
    # deposits share the window, so the paid one waits for nothing but itself.)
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
    books.snapshot()
    more = [books.gift(n, fund=1) for n in range(3, 6)]
    three = tuple(books.refund(g) for g in more)
    apart = books.payout(more, three)
    books.snapshot()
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
