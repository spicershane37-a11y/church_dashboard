# SPDX-License-Identifier: AGPL-3.0-or-later
"""Any sequence of legal moves leaves the totals equal to the sum of the events (BUILD.md
P03), and the database's own commit-time checks agree.

Two figures are checked against two independent sources (review ledger L7):

* the standard breakdown (``breakdown``, decision 12) against the history alone: every
  ``gift_events`` row that moved a gift to ``succeeded`` counts that gift's amount on the
  local date of the event, every correction on the local date it was recorded. Nothing is
  read from the gift's own status or date;
* the tax-date totals (``totals_by_fund``) against a model kept by the test: a card gift on
  the day the processor took it, a bank gift on the day the debit began, both card and bank
  payments drawn, with processor times that differ from ours.

Each example runs in a savepoint that is rolled back, after forcing the deferred checks
(``set constraints all immediate``), so thousands of examples share one church.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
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
from giving.contracts.reasons import GiftEventReason
from giving.core.clock import FakeClock, local_date
from giving.core.ids import FundId, GiftId, GiverId
from giving.core.money import Cents, SignedCents
from giving.db.pool import Conn, Pool
from tests.conftest import EPOCH
from tests.fixtures.factories import insert_giver
from tests.integration.ledger.support import (
    REASON_FOR,
    ZONE,
    World,
    bank_payment,
    card_payment,
    make_world,
)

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


Cell = tuple[FundId, int, int]  # fund, year, month


def breakdown_from_history(conn: Conn) -> dict[Cell, tuple[int, frozenset[GiverId]]]:
    """Money by fund and recorded month worked out from the history tables alone."""
    rows = conn.execute(
        "select g.fund_id, g.giver_id, g.total_cents, e.occurred_at from gift_events e"
        " join gifts g on g.id = e.gift_id where e.to_status = 'succeeded'"
        " union all"
        " select g.fund_id, g.giver_id, a.amount_cents, a.recorded_at from adjustments a"
        " join gifts g on g.id = a.gift_id"
    ).fetchall()
    cells: dict[Cell, tuple[int, frozenset[GiverId]]] = {}
    for fund, giver, amount, at in rows:
        day = local_date(at, ZONE)
        key = (FundId(fund), day.year, day.month)
        net, givers = cells.get(key, (0, frozenset()))
        cells[key] = (net + int(amount), givers | {GiverId(giver)})
    return cells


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
    taken_back_of: dict[GiftId, int] = defaultdict(int)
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
                reason = REASON_FOR[to]
                if status[gift_id] is GiftStatus.UNKNOWN and to is not GiftStatus.CANCELLED:
                    reason = GiftEventReason.RESOLVER_FOUND_PAYMENT
                payment = None
                if to is GiftStatus.SUCCEEDED:
                    began = when - timedelta(hours=data.draw(st.integers(0, 96), label="began"))
                    taken = when - timedelta(minutes=data.draw(st.integers(0, 600), label="took"))
                    pay = data.draw(st.sampled_from([card_payment, bank_payment]), label="kind")
                    payment = replace(
                        pay(began, f"pi_FAKE_p{step}_{gift_id}", meta[gift_id][1]),
                        succeeded_at=taken,
                    )
                moved = w.ledger.move_gift(
                    conn, gift_id, to, reason=reason, at=when, zone=ZONE, payment=payment
                )
                status[gift_id] = to
                if payment is not None:
                    dated = taken if pay is card_payment else began
                    model_dates[gift_id] = local_date(dated, ZONE)
                    assert moved.effective_date == model_dates[gift_id]
            else:
                done = [g for g, s in status.items() if s is GiftStatus.SUCCEEDED]
                if not done:
                    continue
                gift_id = data.draw(st.sampled_from(done))
                kind = data.draw(st.sampled_from(list(AdjustmentKind)))
                size = data.draw(st.integers(1, meta[gift_id][1]))
                amount = ADJUSTMENT_SIGN[kind] * size
                if meta[gift_id][1] + taken_back_of[gift_id] + amount < 0:
                    continue  # more than the gift: refused (tested in the adjustments tests)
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
                taken_back_of[gift_id] += amount

        # The database's commit-time rule (status = latest event) holds now, not only at
        # the commit that never comes.
        conn.execute("set constraints all immediate")
        for gift_id, expected in status.items():
            assert w.ledger.get_gift(conn, gift_id).status is expected

        # The breakdown equals the history, cell for cell, with the exact givers.
        history = breakdown_from_history(conn)
        for year in sorted({y for _f, y, _m in history} | {FIRST_DAY.year}):
            cells = w.ledger.breakdown(
                conn, year=year, zone=ZONE, recorded_after=None, recorded_until=when
            )
            got = {(c.fund_id, year, c.month): (c.net_cents, c.giver_ids) for c in cells}
            assert got == {k: v for k, v in history.items() if k[1] == year}

        # The tax-date totals equal the model.
        first_day = min([FIRST_DAY, *model_dates.values()])
        last_day = local_date(when, ZONE) + timedelta(days=1)
        start = first_day + timedelta(days=data.draw(st.integers(0, 3), label="start"))
        end = max(start, last_day - timedelta(days=data.draw(st.integers(0, 3), label="end")))
        totals = w.ledger.totals_by_fund(conn, start=start, end=end)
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
        got_totals = {t.fund_id: [t.gifts_cents, t.adjustments_cents, t.gift_count] for t in totals}
        assert got_totals == dict(model)
        for t in totals:
            assert t.net_cents == t.gifts_cents + t.adjustments_cents
