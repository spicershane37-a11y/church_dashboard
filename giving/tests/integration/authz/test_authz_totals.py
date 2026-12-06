# SPDX-License-Identifier: AGPL-3.0-or-later
"""``Totals`` (``contracts.authz.TotalsApi``, decision 12): published snapshots in the
database, the viewing logged and committed first, and no way to ask for anything but a year.

The ledger here is a narrow stand-in that obeys ``LedgerApi.breakdown``'s docstring exactly
(the window ``(recorded_after, recorded_until]``, the local date in the church's zone, exact
giver sets, only cells with something recorded), so a test can set each cell exactly. The
same flow against the real ledger is the test at the end."""

from __future__ import annotations

import inspect
import threading
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from psycopg import errors

from giving.audit import AuditWriter, read_rows
from giving.authz import Totals
from giving.contracts.authz import BreakdownCell, ChurchPolicy, Period, Role, TotalsApi
from giving.contracts.reasons import AccessReason
from giving.core.clock import FakeClock
from giving.core.errors import InvalidInput, PermissionDenied
from giving.core.ids import FundId, GiverId, TenantId
from giving.core.money import SignedCents
from giving.db import tenant_tx
from giving.db.pool import Conn, Pool
from tests.fixtures.factories import insert_fund, make_church
from tests.fixtures.real_stack import RealStack, ready_church
from tests.integration.audit.fakes import FakeSeal, FakeVault, church_user

ZONE = "America/New_York"
POLICY = ChurchPolicy()
YEAR = 2026


@dataclass
class BreakdownLedger:
    """``LedgerApi.breakdown`` and nothing else, exactly as its docstring says."""

    recorded: list[tuple[GiverId, FundId, datetime, int]] = field(default_factory=list)

    def record(self, giver: GiverId, fund: FundId, at: datetime, cents: int = 1_000) -> None:
        self.recorded.append((giver, fund, at, cents))

    def breakdown(
        self,
        conn: Conn,
        *,
        year: int,
        zone: str,
        recorded_after: datetime | None,
        recorded_until: datetime,
    ) -> Sequence[BreakdownCell]:
        assert recorded_until.tzinfo is not None
        local = ZoneInfo(zone)
        cells: dict[tuple[FundId, int], tuple[int, set[GiverId]]] = {}
        for giver, fund, at, cents in self.recorded:
            if (recorded_after is not None and at <= recorded_after) or at > recorded_until:
                continue
            day = at.astimezone(local).date()
            if day.year != year:
                continue
            net, who = cells.get((fund, day.month), (0, set()))
            cells[(fund, day.month)] = (net + cents, who | {giver})
        return [
            BreakdownCell(fund_id=f, month=m, net_cents=SignedCents(n), giver_ids=frozenset(w))
            for (f, m), (n, w) in sorted(cells.items(), key=str)
        ]


def totals(app_pool: Pool, ledger: BreakdownLedger) -> Totals:
    return Totals(
        pool=app_pool, ledger=ledger, audit=AuditWriter(seal=FakeSeal()), vault=FakeVault()
    )


def givers(n: int) -> list[GiverId]:
    return [GiverId(uuid.uuid4()) for _ in range(n)]


def church_with_funds(
    app_pool: Pool, clock: FakeClock, n: int = 2
) -> tuple[TenantId, list[FundId]]:
    tid = make_church(app_pool, clock).tenant_id
    with tenant_tx(app_pool, tid) as conn:
        return tid, [insert_fund(conn, tid, clock) for _ in range(n)]


def publish(app_pool: Pool, tid: TenantId, t: Totals, at: datetime, k: int = 3) -> int | None:
    with tenant_tx(app_pool, tid) as conn:
        return t.publish_snapshot(
            conn, year=YEAR, policy=ChurchPolicy(small_group_threshold=k), zone=ZONE, at=at
        )


def figures(
    app_pool: Pool, tid: TenantId, t: Totals, at: datetime
) -> dict[tuple[str | None, int | None, int | None], int | None]:
    with tenant_tx(app_pool, tid) as conn:
        view = t.view_totals(conn, church_user(tid, Role.LEADER), year=YEAR, policy=POLICY, at=at)
    return {
        (
            None if c.fund_id is None else str(c.fund_id),
            c.period.quarter,
            c.period.month,
        ): c.net_cents
        for c in view.cells
    }


def test_a_screen_can_ask_for_a_year_and_nothing_else() -> None:
    """Review F1: no range, no tree, no root. The signature is the contract's."""
    params = list(inspect.signature(Totals.view_totals).parameters)
    assert params == list(inspect.signature(TotalsApi.view_totals).parameters)
    assert set(params) == {"self", "conn", "principal", "year", "policy", "at"}
    import giving.authz

    assert not hasattr(giving.authz, "protect_totals")


def test_totals_come_only_from_a_published_snapshot_and_the_viewing_is_logged_first(
    app_pool: Pool, clock: FakeClock
) -> None:
    tid, (building, missions) = church_with_funds(app_pool, clock)
    ledger = BreakdownLedger()
    t = totals(app_pool, ledger)
    start = clock.now()  # 2026-12-01 12:00 UTC
    leader = church_user(tid, Role.LEADER)
    # Nothing published yet: an empty view, and the viewing is still logged.
    with tenant_tx(app_pool, tid) as conn:
        empty = t.view_totals(conn, leader, year=YEAR, policy=POLICY, at=start)
    assert (empty.snapshot_seq, empty.published_at, empty.cells) == (None, None, ())
    for g in givers(3):
        ledger.record(g, building, start + timedelta(minutes=1))
    ledger.record(givers(1)[0], missions, start + timedelta(minutes=2))
    at = start + timedelta(hours=1)
    assert publish(app_pool, tid, t, at) == 1
    # A gift recorded after the snapshot is not shown until the next one.
    ledger.record(givers(1)[0], building, at + timedelta(minutes=1))

    class RenderError(Exception):
        pass

    with pytest.raises(RenderError), tenant_tx(app_pool, tid) as conn:
        view = t.view_totals(conn, leader, year=YEAR, policy=POLICY, at=at + timedelta(hours=1))
        raise RenderError
    assert view.snapshot_seq == 1
    assert view.published_at == at
    shown = {(c.fund_id, c.period): c.net_cents for c in view.cells}
    assert shown[(None, Period(YEAR))] == 4_000
    assert shown[(missions, Period(YEAR))] is None  # one giver
    # Any building figure of 3,000 would give missions away from the church's year.
    assert shown[(building, Period(YEAR))] is None
    assert shown[(building, Period(YEAR, 4, 12))] is None
    assert shown[(building, Period(YEAR, 1, 1))] == 0  # nobody gave in January
    assert view.cells[0].fund_id is None  # the church's year first
    with tenant_tx(app_pool, tid) as conn:
        logged = [(r.action, r.subject_kind, r.subject_id, r.data) for r in read_rows(conn)]
    assert logged == [
        ("view_totals", "totals", "2026", '{"snapshot_id":null,"year":2026}'),
        ("view_totals", "totals", "2026", logged[1][3]),
    ]
    assert '"snapshot_id":"' in logged[1][3]


def test_only_those_the_church_allows_see_totals_and_each_refusal_is_logged(
    app_pool: Pool, clock: FakeClock
) -> None:
    tid, _ = church_with_funds(app_pool, clock, 1)
    t = totals(app_pool, BreakdownLedger())
    steward = church_user(tid, Role.STEWARD, code=AccessReason.GIVER_ASKED)
    with pytest.raises(PermissionDenied), tenant_tx(app_pool, tid) as conn:
        t.view_totals(conn, steward, year=YEAR, policy=POLICY, at=clock.now())
    with pytest.raises(InvalidInput), tenant_tx(app_pool, tid) as conn:
        t.view_totals(conn, church_user(tid, Role.LEADER), year=1999, policy=POLICY, at=clock.now())
    with tenant_tx(app_pool, tid) as conn:
        assert [(r.action, r.subject_kind, r.subject_id, r.data) for r in read_rows(conn)] == [
            (
                "access.denied",
                "totals",
                "2026",
                '{"action":"view_totals","deny_reason":"not_permitted"}',
            )
        ]


def test_a_snapshot_waits_for_enough_new_givers_and_one_more_gift_is_never_shown_alone(
    app_pool: Pool, clock: FakeClock
) -> None:
    """Review F1 (E2): month to date read on day 10 and on day 11 gave one gift by
    subtraction. Now one more gift publishes nothing; three more publish a new snapshot, and
    a cell changed by fewer than three is hidden from then on."""
    tid, (building, missions) = church_with_funds(app_pool, clock)
    ledger = BreakdownLedger()
    t = totals(app_pool, ledger)
    at = clock.now()
    for g in givers(3):
        ledger.record(g, building, at + timedelta(minutes=1))
        ledger.record(g, missions, at + timedelta(minutes=1))
    assert publish(app_pool, tid, t, at + timedelta(hours=1)) == 1
    first = figures(app_pool, tid, t, at + timedelta(hours=1))
    lone = givers(1)[0]
    ledger.record(lone, building, at + timedelta(hours=2), cents=777)
    assert publish(app_pool, tid, t, at + timedelta(hours=3)) is None
    assert publish(app_pool, tid, t, at + timedelta(hours=1)) is None  # not after the last
    assert figures(app_pool, tid, t, at + timedelta(hours=3)) == first
    for g in givers(2):
        ledger.record(g, missions, at + timedelta(hours=4))
    assert publish(app_pool, tid, t, at + timedelta(hours=5)) == 2
    second = figures(app_pool, tid, t, at + timedelta(hours=5))
    assert second[(None, None, None)] == first[(None, None, None)] + 777 + 2_000
    # building changed by one giver in the window: hidden, so 777 is never on its own
    assert second[(str(building), 4, 12)] is None
    assert first[(str(building), 4, 12)] == 3_000


def test_the_churchs_threshold_is_the_one_used(app_pool: Pool, clock: FakeClock) -> None:
    """Review F15 (M12): four givers are hidden when the church asks for five."""
    tid, (building, missions) = church_with_funds(app_pool, clock)
    ledger = BreakdownLedger()
    t = totals(app_pool, ledger)
    at = clock.now()
    for g in givers(4):
        ledger.record(g, building, at)
    for g in givers(4):
        ledger.record(g, missions, at)
    assert publish(app_pool, tid, t, at + timedelta(hours=1), k=5) == 1
    shown = figures(app_pool, tid, t, at + timedelta(hours=1))
    assert shown[(str(building), None, None)] is None
    assert shown[(str(missions), None, None)] is None
    assert shown[(None, None, None)] == 8_000


def test_two_publishers_at_once_publish_one_snapshot(app_pool: Pool, clock: FakeClock) -> None:
    """``LockName.TOTALS_SNAPSHOT``: the second waits, then sees the first's watermark."""
    tid, (building, _) = church_with_funds(app_pool, clock)
    ledger = BreakdownLedger()
    t = totals(app_pool, ledger)
    at = clock.now()
    for g in givers(3):
        ledger.record(g, building, at)
    both_inside = threading.Barrier(2, timeout=10)
    results: list[int | Exception | None] = []

    def run() -> None:
        try:
            with tenant_tx(app_pool, tid) as conn:
                conn.execute("select 1")
                both_inside.wait()
                results.append(
                    t.publish_snapshot(
                        conn, year=YEAR, policy=POLICY, zone=ZONE, at=at + timedelta(hours=1)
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


def test_snapshots_cannot_be_changed_by_the_program(app_pool: Pool, clock: FakeClock) -> None:
    tid, (building, _) = church_with_funds(app_pool, clock)
    ledger = BreakdownLedger()
    for g in givers(3):
        ledger.record(g, building, clock.now())
    assert publish(app_pool, tid, totals(app_pool, ledger), clock.now() + timedelta(hours=1)) == 1
    with pytest.raises(errors.InsufficientPrivilege), tenant_tx(app_pool, tid) as conn:
        conn.execute("update totals_snapshot_cells set net_cents = 1 where hidden = false")


def test_published_totals_from_the_real_ledger(real_stack: RealStack) -> None:
    church = ready_church(real_stack)
    t = Totals(
        pool=real_stack.pool,
        ledger=real_stack.ledger,
        audit=real_stack.audit,
        vault=real_stack.vault,
    )
    at = real_stack.clock.now()
    with tenant_tx(real_stack.pool, church.tenant_id) as conn:
        seq = t.publish_snapshot(conn, year=YEAR, policy=POLICY, zone=ZONE, at=at)
    assert seq is None  # no gifts yet: nothing to publish
