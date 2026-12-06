# SPDX-License-Identifier: AGPL-3.0-or-later
"""The R1 mutation review's MEDIUM SQL gaps in the money paths, closed at the join of fixes A
and B (``R1-mutation.md``, ``join-A-B.md``). Each test passes on the real code and failed on
its hand-made SQL mutant in a scratch copy (R1's ids)."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from giving.contracts.provider import PayoutStatus
from giving.core.clock import UTC, FakeClock
from giving.core.ids import PayoutId
from giving.db import tenant_tx
from giving.db.pool import Pool
from giving.reconcile import repository as reconcile_repo
from giving.tenancy import repository as tenancy_repo
from tests.fixtures.factories import (
    fake_ref,
    insert_fund,
    insert_gift,
    insert_giver,
    insert_payout,
    make_church,
    populate_church,
)

pytestmark = pytest.mark.db

NOV, DEC, JAN = date(2026, 11, 1), date(2026, 12, 1), date(2027, 1, 1)
AT = datetime(2026, 12, 1, 15, tzinfo=UTC)


def _line(
    conn: object, tid: object, payout: object, category: str, gross: int, **link: object
) -> None:
    conn.execute(  # type: ignore[attr-defined]
        "insert into payout_lines (tenant_id, payout_id, processor_ref, category, gross_cents,"
        " fee_cents, net_cents, gift_id, adjustment_id, created_at)"
        " values (%s, %s, %s, %s, %s, 0, %s, %s, %s, %s)",
        (tid, payout, fake_ref("txn"), category, gross, gross, link.get("gift"),
         link.get("adjustment"), AT),
    )  # fmt: skip


def _refund(conn: object, tid: object, gift: object, cents: int) -> object:
    row = conn.execute(  # type: ignore[attr-defined]
        "insert into adjustments (tenant_id, gift_id, kind, amount_cents, processor_ref,"
        " occurred_at, recorded_at, effective_date)"
        " values (%s, %s, 'refund', %s, %s, %s, %s, %s) returning id",
        (tid, gift, cents, fake_ref("re"), AT, AT, AT.date()),
    ).fetchone()
    return row[0]


def test_a_months_totals_hold_only_its_own_payouts_and_never_the_payout_line(
    app_pool: Pool, clock: FakeClock
) -> None:
    # SQL mutants reconcile/repository.py:561 payouts "< end" -> "<=" (100055), :579 by fund
    # "< end" -> "<=" (100057), :570 by category drop "category <> 'payout'" (100056): a
    # payout arriving on the 1st of the next month, or the payout line itself, counted in the
    # month signed.
    world = populate_church(app_pool, clock)  # its gift; November is signed off
    tid = world.church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        december = insert_payout(conn, tid, clock, arrival=DEC + timedelta(days=14))
        _line(conn, tid, december, "refund", -50, adjustment=_refund(conn, tid, world.gift_id, -50))
        _line(conn, tid, december, "payout", 50)  # the payout itself, as the processor lists it
        january = insert_payout(conn, tid, clock, arrival=JAN)
        _line(conn, tid, january, "refund", -25, adjustment=_refund(conn, tid, world.gift_id, -25))
        totals, _ = reconcile_repo.month_totals(conn, DEC, JAN)
    assert totals["payout_count"] == 1
    assert totals["gross_by_fund_cents"] == {str(world.fund_id): -50}
    assert totals["net_by_category_cents"] == {"refund": -50}


def test_the_same_payout_status_change_seen_twice_is_recorded_once(
    app_pool: Pool, clock: FakeClock
) -> None:
    # SQL mutant reconcile/repository.py:226 drop "on conflict ... do nothing" (100052): the
    # second sighting raised instead of answering False.
    church = make_church(app_pool, clock)
    tid = church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        payout = PayoutId(insert_payout(conn, tid, clock, arrival=NOV))  # type: ignore[arg-type]
        change = {"from_status": PayoutStatus.PAID, "to_status": PayoutStatus.FAILED}
        assert reconcile_repo.record_status_change(conn, tid, payout, **change, at=clock.now())
        later = clock.now() + timedelta(hours=1)
        assert not reconcile_repo.record_status_change(conn, tid, payout, **change, at=later)
        ((count,),) = conn.execute("select count(*) from payout_status_changes").fetchall()
    assert count == 1


def test_the_time_zone_is_fixed_by_a_succeeded_gift_only(app_pool: Pool, clock: FakeClock) -> None:
    # SQL mutant tenancy/repository.py:108 drop "status = 'succeeded'" (100071, LOW-MEDIUM):
    # a gift that never succeeded fixed the church's time zone too.
    church = make_church(app_pool, clock)
    tid = church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        fund, giver = insert_fund(conn, tid, clock), insert_giver(conn, tid, clock)
        insert_gift(conn, tid, giver, fund, clock, status="created")
        assert tenancy_repo.has_succeeded_gift(conn) is False
