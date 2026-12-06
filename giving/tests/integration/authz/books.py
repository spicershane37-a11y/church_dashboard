# SPDX-License-Identifier: AGPL-3.0-or-later
"""A church's books for the totals and deposits tests (``authz.totals``, ``authz.deposits``):
givers, gifts moved to succeeded, refunds, and pulled payouts whose lines name them, written
as the ledger and reconcile write them; the totals published and the deposits decided by the
real ``Totals`` and ``Deposits`` of the stack (R6)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from giving.contracts.authz import ChurchPolicy, TotalsCadence
from giving.core.clock import FakeClock
from giving.core.ids import FundId, GiftId, GiverId, PayoutId, TenantId
from giving.db import tenant_tx
from giving.db.pool import Pool
from tests.fixtures.factories import (
    fake_ref,
    insert_gift,
    insert_giver,
    insert_payout,
    succeed_gift,
)
from tests.fixtures.real_stack import RealStack

ZONE = "America/New_York"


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
        reconcile_status: str | None = None,
        arrival: date = date(2026, 12, 1),
    ) -> PayoutId:
        """A pulled payout of ``gifts`` (1,000 each) and ``refunds`` (-300 each). Its books
        agree (``matched``) unless it holds a charge no gift explains (``mismatch``)."""
        state = reconcile_status or ("mismatch" if unknown_charge else "matched")
        with tenant_tx(self.pool, self.tenant_id) as conn:
            made = insert_payout(conn, self.tenant_id, self.clock, arrival=arrival,
                                 reconcile_status=state)  # fmt: skip
            pid = PayoutId(made)  # type: ignore[arg-type]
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

    def publish(
        self,
        *,
        k: int = 3,
        cadence: TotalsCadence = TotalsCadence.PER_DEPOSIT,
        year: int | None = None,
        at: datetime | None = None,
    ) -> int | None:
        """The totals job's publish (``Totals.publish_snapshot``) for ``year`` (the clock's),
        per deposit unless asked otherwise."""
        when = at or self.clock.now()
        policy = ChurchPolicy(small_group_threshold=k, totals_cadence=cadence)
        with tenant_tx(self.pool, self.tenant_id) as conn:
            seq = self.stack.totals.publish_snapshot(
                conn, year=year or when.year, policy=policy, zone=ZONE, at=when
            )
        self.clock.advance(timedelta(minutes=1))
        return seq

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
