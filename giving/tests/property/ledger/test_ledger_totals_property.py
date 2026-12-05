# SPDX-License-Identifier: AGPL-3.0-or-later
"""Any sequence of legal moves leaves the totals equal to the sum of the events (BUILD.md
P03), and the database's own commit-time checks agree.

Each example runs in a savepoint that is rolled back, after forcing the deferred checks
(``set constraints all immediate``), so thousands of examples share one church.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from giving.contracts.ledger import (
    ADJUSTMENT_SIGN,
    GIFT_TRANSITIONS,
    AdjustmentKind,
    GiftStatus,
    NewGift,
)
from giving.core.clock import FakeClock, local_date
from giving.core.ids import FundId, GiftId, GiverId
from giving.core.money import Cents, SignedCents
from giving.db.pool import Conn, Pool
from tests.conftest import EPOCH
from tests.fixtures.factories import insert_giver
from tests.integration.ledger.support import REASON_FOR, ZONE, World, card_payment, make_world

FIRST_DAY = local_date(EPOCH, ZONE)


@pytest.fixture(scope="module")
def world(app_pool: Pool) -> tuple[World, list[FundId], list[GiverId]]:
    w = make_world(app_pool, FakeClock(EPOCH))
    with w.tx() as conn:
        funds = [w.fund_id] + [
            w.ledger.create_fund(conn, name=f"Test Fund P{n}", description=None, at=EPOCH)
            for n in (1, 2)
        ]
        givers = [w.giver_id, insert_giver(conn, w.tenant_id, w.clock)]
    return w, funds, givers


def totals_from_events(conn: Conn, start: date, end: date) -> dict[FundId, int]:
    """Money by fund worked out from the event history alone: a gift counts when its
    latest event moved it to succeeded."""
    rows = conn.execute(
        "select g.fund_id, sum(g.total_cents)::bigint from gifts g"
        " where g.effective_date >= %s and g.effective_date < %s and 'succeeded' = ("
        "   select e.to_status from gift_events e where e.gift_id = g.id"
        "   order by e.seq desc limit 1)"
        " group by g.fund_id",
        (start, end),
    ).fetchall()
    return {FundId(fund): int(total) for fund, total in rows}


@settings(
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
    deadline=None,
)
@given(data=st.data())
def test_any_legal_moves_leave_totals_equal_to_the_events(
    world: tuple[World, list[FundId], list[GiverId]], data: st.DataObject
) -> None:
    w, funds, givers = world
    status: dict[GiftId, GiftStatus] = {}
    meta: dict[GiftId, tuple[FundId, int]] = {}
    model_dates: dict[GiftId, date] = {}
    adjustments: dict[FundId, list[tuple[date, int]]] = defaultdict(list)
    with w.tx() as conn, conn.transaction(force_rollback=True):
        when = EPOCH
        for step in range(data.draw(st.integers(1, 25), label="steps")):
            when += timedelta(hours=data.draw(st.integers(0, 30), label="hours"))
            action = data.draw(st.sampled_from(["create", "move", "move", "adjust"]))
            if action == "create" or not status:
                fund = data.draw(st.sampled_from(funds))
                amount = data.draw(st.integers(1, 100_000))
                gift = w.ledger.create_gift(
                    conn,
                    NewGift(data.draw(st.sampled_from(givers)), fund, w.account_id, Cents(amount)),
                    at=when,
                )
                status[gift.id] = GiftStatus.CREATED
                meta[gift.id] = (fund, amount)
            elif action == "move":
                # Creation order, not sorted: ids are random, draws must not depend on them.
                gift_id = data.draw(st.sampled_from(list(status)))
                legal = sorted(t for f, t in GIFT_TRANSITIONS if f is status[gift_id])
                if not legal:
                    continue
                to = data.draw(st.sampled_from(legal))
                moved = w.ledger.move_gift(
                    conn,
                    gift_id,
                    to,
                    reason=REASON_FOR[to],
                    at=when,
                    zone=ZONE,
                    payment=card_payment(when, f"pi_FAKE_p{step}_{gift_id}")
                    if to is GiftStatus.SUCCEEDED
                    else None,
                )
                status[gift_id] = to
                if to is GiftStatus.SUCCEEDED:
                    model_dates[gift_id] = local_date(when, ZONE)
                    assert moved.effective_date == model_dates[gift_id]
            else:
                done = [g for g, s in status.items() if s is GiftStatus.SUCCEEDED]
                if not done:
                    continue
                gift_id = data.draw(st.sampled_from(done))
                kind = data.draw(st.sampled_from(list(AdjustmentKind)))
                size = data.draw(st.integers(1, meta[gift_id][1]))
                amount = ADJUSTMENT_SIGN[kind] * size
                made = w.ledger.record_adjustment(
                    conn,
                    gift_id,
                    kind=kind,
                    amount_cents=SignedCents(amount),
                    processor_ref=f"x_FAKE_{step}",
                    occurred_at=when,
                    zone=ZONE,
                    at=when,
                )
                assert made is not None
                adjustments[meta[gift_id][0]].append((local_date(when, ZONE), amount))

        # The database's commit-time rule (status = latest event) holds now, not only at
        # the commit that never comes.
        conn.execute("set constraints all immediate")
        for gift_id, expected in status.items():
            assert w.ledger.get_gift(conn, gift_id).status is expected

        last_day = local_date(when, ZONE) + timedelta(days=1)
        start = FIRST_DAY + timedelta(days=data.draw(st.integers(0, 3), label="start"))
        end = max(start, last_day - timedelta(days=data.draw(st.integers(0, 3), label="end")))
        totals = w.ledger.totals_by_fund(conn, start=start, end=end)

        from_events = totals_from_events(conn, start, end)
        model: dict[FundId, list[int]] = defaultdict(lambda: [0, 0, 0])
        for gift_id, day in model_dates.items():
            if start <= day < end:
                fund, amount = meta[gift_id]
                model[fund][0] += amount
                model[fund][2] += 1
        for fund, items in adjustments.items():
            for day, amount in items:
                if start <= day < end:
                    model[fund][1] += amount
        assert {t.fund_id: t.gifts_cents for t in totals if t.gift_count} == from_events
        got = {t.fund_id: [t.gifts_cents, t.adjustments_cents, t.gift_count] for t in totals}
        assert got == dict(model)
        for t in totals:
            assert t.net_cents == t.gifts_cents + t.adjustments_cents
