# SPDX-License-Identifier: AGPL-3.0-or-later
"""Totals by fund and period, small groups hidden: ``contracts.authz.TotalsApi``
(decision 12, ADR 0035; review authz F1, F3, F13, F15).

**What is shown.** One standard breakdown per church and year, read from the ledger
(``LedgerApi.breakdown``): net cents by fund and calendar month in the church's zone, counted
by the date each gift or correction was **recorded**. Screens never see live figures: they
see the latest **published snapshot** (``totals_snapshots``, ``totals_snapshot_cells``). There
is no parameter for a date range, a tree, a root or a figure series: ``view_totals`` takes a
year.

**The shape is one tree**, the same in every snapshot::

    all funds, year
      fund, year                     (one per fund)
        fund, quarter                (four)
          fund, month                (three each)

Each node's money is the sum of its children's, so the figures form a laminar family. All
funds together is shown for the year only: all funds by month as well would add a second
hierarchy over the same gifts, and figures from two hierarchies together are no longer a
tree (the region argument below would not hold).

**When a snapshot is published** (``publish_snapshot``, a daily job): only when at least
``k`` (``policy.small_group_threshold``) distinct givers have something recorded since the
previous snapshot's watermark (exact count), so the all-funds year figure moves only by the
giving of at least ``k`` people.

**Which cells are shown.** A cell is shown in snapshot ``n`` only if

1. the snapshot's own tree (cumulative to its watermark) passes the region rule below;
2. the change tree (what was recorded in the window since snapshot ``n-1``, with the exact
   set of givers who changed each cell) passes the same rule; an unchanged cell has no
   givers in the window and counts as safe;
3. it was shown in snapshot ``n-1`` of the same year (once hidden, hidden until the year
   ends). A fund that had nothing recorded before had no cells then: its cells count as
   shown (they were zero, from nobody).

**The region rule, with exact giver sets (review F3).** In a laminar family every
combination of shown figures is a combination of their *regions*: a shown node minus its
nearest shown descendants. The regions do not overlap, so a combination tells something
about a group of givers only if some single region does. The rule: **every shown node's
region comes from no giver at all, or from at least ``k`` givers**, where a region's givers
are the union of the exact giver sets (from the ledger) of the months in it. Never a count
and never a lower bound. A node whose region is too small has its smallest nearest shown
descendant that anyone gave to hidden too (complementary hiding), until every region is
safe. Hiding only
merges regions, and the union of two safe regions is safe, so this ends.

**Why no difference between any shown figures, across snapshots, isolates fewer than k
givers.** By (3), a cell shown in snapshot ``m`` was shown in every earlier snapshot of the
year, so each figure a viewer can see is a sum of that cell's changes in windows in which the
cell was shown. Different windows hold different recorded entries, so any combination of the
figures of snapshots ``1..n`` splits into one combination of shown cells' changes per
window, over that window's entries only. If the whole combination depended only on a group
of fewer than ``k`` givers, so would each window's part, which (2) rules out. The property
test ``tests/property/authz/test_authz_totals_properties.py`` checks this against an
independent oracle over every combination and every group.

What this does **not** cover: figures shown anywhere else (deposits by fund, statements,
the processor's own dashboard), knowledge from outside the program (a giver telling others
what they gave), and the timing of publication itself. See
``docs/build-notes/fix-authz-audit.md``.
"""

from __future__ import annotations

import itertools
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Final

from giving.authz.decide import decide
from giving.authz.guard import raise_for
from giving.authz.readlog import CommittedLog, church_of
from giving.contracts.audit import AuditFunction, SubjectRef
from giving.contracts.authz import (
    Action,
    BreakdownCell,
    ChurchPolicy,
    Decision,
    Effect,
    Period,
    Principal,
    Resource,
    ResourceKind,
    TotalsCell,
    TotalsView,
    require_decision_for,
)
from giving.contracts.scheduler import ADVISORY_XACT_LOCK, LockName, lock_text
from giving.core.ids import FundId, GiverId

if TYPE_CHECKING:
    from giving.contracts.ledger import LedgerApi
    from giving.contracts.vault import KeyVault
    from giving.db.pool import Conn, Pool

type CellKey = tuple[FundId | None, int | None, int | None]
"""``(fund or None for all funds, quarter or None, month or None)``."""

ROOT: Final[CellKey] = (None, None, None)
_NOBODY: Final[frozenset[GiverId]] = frozenset()


def _quarter(month: int) -> int:
    return (month - 1) // 3 + 1


def _children(funds: Iterable[FundId]) -> dict[CellKey, list[CellKey]]:
    tree: dict[CellKey, list[CellKey]] = {ROOT: []}
    for fund in funds:
        year: CellKey = (fund, None, None)
        tree[ROOT].append(year)
        tree[year] = []
        for quarter in range(1, 5):
            node: CellKey = (fund, quarter, None)
            tree[year].append(node)
            tree[node] = [(fund, quarter, m) for m in range(quarter * 3 - 2, quarter * 3 + 1)]
    return tree


def _order(key: CellKey) -> tuple[int, str, int, int]:
    fund, quarter, month = key
    return (fund is not None, str(fund), quarter or 0, month or 0)


@dataclass(frozen=True, slots=True)
class _Tree:
    """One figure series over the standard tree: each month's exact giver set."""

    children: Mapping[CellKey, Sequence[CellKey]]
    months: Mapping[CellKey, frozenset[GiverId]]

    def givers(self, node: CellKey) -> frozenset[GiverId]:
        kids = self.children.get(node)
        if not kids:
            return self.months.get(node, _NOBODY)
        return frozenset().union(*(self.givers(kid) for kid in kids))

    def region(self, node: CellKey, hidden: set[CellKey]) -> frozenset[GiverId]:
        """The givers of ``node``'s region: its months not under a shown descendant."""
        kids = self.children.get(node)
        if not kids:
            return self.months.get(node, _NOBODY)
        found: set[GiverId] = set()
        stack = [kid for kid in kids if kid in hidden]
        while stack:
            part = stack.pop()
            below = self.children.get(part)
            if below:
                stack.extend(kid for kid in below if kid in hidden)
            else:
                found |= self.months.get(part, _NOBODY)
        return frozenset(found)

    def nearest_shown(self, node: CellKey, hidden: set[CellKey]) -> list[CellKey]:
        out: list[CellKey] = []
        for kid in self.children.get(node, ()):
            out.extend(self.nearest_shown(kid, hidden) if kid in hidden else [kid])
        return out


def _months(cells: Iterable[BreakdownCell]) -> dict[CellKey, frozenset[GiverId]]:
    found: dict[CellKey, frozenset[GiverId]] = {}
    for cell in cells:
        key: CellKey = (cell.fund_id, _quarter(cell.month), cell.month)
        found[key] = found.get(key, _NOBODY) | cell.giver_ids
    return found


def _protect(
    trees: Sequence[_Tree], nodes: Sequence[CellKey], hidden: set[CellKey], k: int
) -> None:
    """Hide, in place, every node a small group is behind in any of ``trees``, and then
    complementary nodes until every shown node's region is safe in every tree."""
    for tree in trees:
        hidden.update(node for node in nodes if 0 < len(tree.givers(node)) < k)
    changed = True
    while changed:
        changed = False
        for tree in trees:
            for node in nodes:
                if node in hidden or not 0 < len(tree.region(node, hidden)) < k:
                    continue
                # The node's givers are its region's and its nearest shown parts'; the region
                # is too small and the node is not, so some part has givers. Hiding a part
                # nobody gave to would change nothing.
                parts = sorted(
                    (p for p in tree.nearest_shown(node, hidden) if tree.givers(p)),
                    key=lambda part: (len(tree.givers(part)), _order(part)),
                )
                hidden.add(parts[0])
                changed = True


def plan_snapshot(
    *,
    previous: Mapping[CellKey, bool] | None,
    cumulative: Sequence[BreakdownCell],
    window: Sequence[BreakdownCell],
    k: int,
) -> dict[CellKey, int | None] | None:
    """The cells of the next snapshot (``None`` for a hidden one), or ``None`` when the
    window does not hold ``k`` distinct givers. ``previous`` maps the last snapshot's cells to
    whether each was hidden (``None``: this is the year's first). Pure; the module docstring
    gives the rules. Used by ``Totals.publish_snapshot`` and by the property tests."""
    if len(frozenset().union(*(cell.giver_ids for cell in window))) < k:
        return None
    funds = {cell.fund_id for cell in cumulative} | {
        key[0] for key in (previous or {}) if key[0] is not None
    }
    children = _children(sorted(funds, key=str))
    nodes = sorted({*children, *itertools.chain.from_iterable(children.values())}, key=_order)
    trees = [_Tree(children, _months(cumulative)), _Tree(children, _months(window))]
    hidden = {key for key, was_hidden in (previous or {}).items() if was_hidden}
    _protect(trees, nodes, hidden, k)
    money: dict[CellKey, int] = {}
    for cell in cumulative:
        for key in (
            (cell.fund_id, _quarter(cell.month), cell.month),
            (cell.fund_id, _quarter(cell.month), None),
            (cell.fund_id, None, None),
            ROOT,
        ):
            money[key] = money.get(key, 0) + cell.net_cents
    return {node: None if node in hidden else money.get(node, 0) for node in nodes}


_LATEST = (
    "select id, seq, watermark_at, published_at from totals_snapshots"
    " where year = %s order by seq desc limit 1"
)
_YEARS = "select distinct on (year) year, id from totals_snapshots order by year, seq desc"
_CELLS = (
    "select fund_id, quarter, month, hidden, net_cents from totals_snapshot_cells"
    " where snapshot_id = %s"
)
_NEW_SNAPSHOT = (
    "insert into totals_snapshots (tenant_id, year, seq, watermark_at, published_at)"
    " values (%s, %s, %s, %s, %s) returning id"
)
_NEW_CELL = (
    "insert into totals_snapshot_cells"
    " (tenant_id, snapshot_id, fund_id, quarter, month, hidden, net_cents)"
    " values (%s, %s, %s, %s, %s, %s, %s)"
)


class Totals:
    """``contracts.authz.TotalsApi`` (module docstring). ``ledger`` supplies
    ``LedgerApi.breakdown``; ``audit`` and ``vault`` write the viewing entries, committed
    before the figures are read (decision 15)."""

    def __init__(
        self, *, pool: Pool, ledger: LedgerApi, audit: AuditFunction, vault: KeyVault
    ) -> None:
        self._ledger = ledger
        self._log = CommittedLog(pool=pool, audit=audit, vault=vault)

    def view_totals(
        self, conn: Conn, principal: Principal, *, year: int, policy: ChurchPolicy, at: datetime
    ) -> TotalsView:
        Period(year)
        tenant_id = church_of(conn)
        resource = Resource(kind=ResourceKind.TOTALS, tenant_id=tenant_id, ref=str(year))
        decision = decide(principal, Action.VIEW_TOTALS, resource, policy)
        if decision.effect is Effect.DENY:
            self._log.refused(tenant_id, principal, Action.VIEW_TOTALS, resource, decision, at=at)
            raise_for(decision)
        latest = conn.execute(_LATEST, (year,)).fetchone()
        self._log.write(
            tenant_id,
            actor=principal,
            action=Action.VIEW_TOTALS,
            subject=SubjectRef(kind="totals", id=str(year)),
            data={"year": year, "snapshot_id": None if latest is None else str(latest[0])},
            at=at,
        )
        if latest is None:
            return TotalsView(year=year, snapshot_seq=None, published_at=None, cells=())
        rows = conn.execute(_CELLS, (latest[0],)).fetchall()
        cells = sorted(
            (
                TotalsCell(
                    fund_id=None if fund is None else FundId(fund),
                    period=Period(year, quarter, month),
                    net_cents=net,
                    hidden=hidden,
                )
                for fund, quarter, month, hidden, net in rows
            ),
            key=lambda c: _order((c.fund_id, c.period.quarter, c.period.month)),
        )
        return TotalsView(
            year=year, snapshot_seq=int(latest[1]), published_at=latest[3], cells=tuple(cells)
        )

    def export_cells(self, conn: Conn, *, decision: Decision) -> list[tuple[int, TotalsCell]]:
        """The latest published snapshot of every year, cell by cell, for the church export:
        exactly what the totals screen shows (hidden cells carry no figure). ``decision``
        is the export's own (``EXPORT_CHURCH_DATA`` on ``CHURCH_EXPORT``), already logged."""
        require_decision_for(
            decision,
            tenant_id=church_of(conn),
            actions=frozenset({Action.EXPORT_CHURCH_DATA}),
            kind=ResourceKind.CHURCH_EXPORT,
        )
        cells: list[tuple[int, TotalsCell]] = []
        for year, snapshot_id in conn.execute(_YEARS).fetchall():
            for fund, quarter, month, hidden, net in conn.execute(
                _CELLS, (snapshot_id,)
            ).fetchall():
                cells.append(
                    (
                        int(year),
                        TotalsCell(
                            fund_id=None if fund is None else FundId(fund),
                            period=Period(int(year), quarter, month),
                            net_cents=net,
                            hidden=hidden,
                        ),
                    )
                )
        return cells

    def publish_snapshot(
        self, conn: Conn, *, year: int, policy: ChurchPolicy, zone: str, at: datetime
    ) -> int | None:
        Period(year)
        tenant_id = church_of(conn)
        conn.execute(ADVISORY_XACT_LOCK, (lock_text(LockName.TOTALS_SNAPSHOT, tenant_id),))
        latest = conn.execute(_LATEST, (year,)).fetchone()
        previous: dict[CellKey, bool] | None = None
        since: datetime | None = None
        if latest is not None:
            # A watermark at or before the last is no new snapshot: its window is empty, so
            # the publication rule below refuses it (removal proof T8 in the hand-back).
            since = latest[2]
            previous = {
                (None if fund is None else FundId(fund), quarter, month): bool(hidden)
                for fund, quarter, month, hidden, _ in conn.execute(_CELLS, (latest[0],))
            }
        window = self._ledger.breakdown(
            conn, year=year, zone=zone, recorded_after=since, recorded_until=at
        )
        cumulative = self._ledger.breakdown(
            conn, year=year, zone=zone, recorded_after=None, recorded_until=at
        )
        planned = plan_snapshot(
            previous=previous,
            cumulative=cumulative,
            window=window,
            k=policy.small_group_threshold,
        )
        if planned is None:
            return None
        seq = 1 if latest is None else int(latest[1]) + 1
        [(snapshot_id,)] = conn.execute(_NEW_SNAPSHOT, (tenant_id, year, seq, at, at)).fetchall()
        with conn.cursor() as cursor:
            cursor.executemany(
                _NEW_CELL,
                [
                    (tenant_id, snapshot_id, fund, quarter, month, net is None, net)
                    for (fund, quarter, month), net in planned.items()
                ],
            )
        return seq
