# SPDX-License-Identifier: AGPL-3.0-or-later
"""The three authz small-group planner survivors R1 left unverified (``R1-mutation.md``:
``authz/deposits.py:284``, ``authz/totals.py:226``), looked at for the join of fixes A and B
(``join-A-B.md``). Neither can change what an officer is shown, and both are now killed by a
test of the pure planner:

* deposits 3862 / 3863 (the key of an unsettled window built from the wrong cell columns):
  in the books, an entry with a cell is always on a payout the planner is given (its cell
  comes from that payout's snapshot), so ``unsettled`` is always empty and the check never
  fires; under the mutants it could not fire either. Kept as a check: with an entry the
  planner cannot place on a payout, the real rule holds the window's deposits back.
* totals 4262 (the previous snapshot's funds read from the quarter column): the extra
  "funds" are the numbers 1 to 4; they add empty subtrees that hide nothing and show only
  zeros, and storing them would fail on the fund column (no snapshot published). Never a
  disclosure; now caught by the node set."""

from __future__ import annotations

import uuid

from giving.authz.deposits import Entry, Payout, Split, plan_splits
from giving.authz.totals import ROOT, plan_snapshot
from giving.contracts.authz import BreakdownCell
from giving.core.ids import FundId, GiverId, PayoutId
from giving.core.money import SignedCents

G = [GiverId(uuid.UUID(int=0x500 + n)) for n in range(4)]
F = FundId(uuid.UUID(int=0x600))
P = PayoutId(uuid.UUID(int=0x700))
CELL = (2026, 1, 12)


def test_a_window_with_an_entry_on_no_payout_holds_its_deposits_back() -> None:
    # mutants authz/deposits.py:284 "e.cell[0], e.cell[1]" with 0 -> 1 or 1 -> 0
    on_payout = [Entry(f"g:{n}", G[n], F, CELL, False) for n in range(3)]
    elsewhere = Entry("g:3", G[3], F, CELL, False)  # in the same window, on no payout given
    payout = Payout(P, tuple(on_payout), ready=True)
    assert plan_splits([payout], [*on_payout, elsewhere], {}, 3) == {}
    # With every entry of the window on a payout, the same deposit is decided (shown).
    assert plan_splits([payout], on_payout, {}, 3) == {P: Split.SHOWN}


def test_a_snapshot_holds_exactly_the_tree_of_its_funds() -> None:
    # mutant authz/totals.py:226 "key[0] for key in previous" -> "key[1]"
    cells = [BreakdownCell(F, 1, SignedCents(3_000), frozenset(G[:3]))]
    first = plan_snapshot(previous=None, cumulative=cells, window=cells, k=3)
    assert first is not None
    second = plan_snapshot(
        previous={key: cents is None for key, cents in first.items()},
        cumulative=cells,
        window=[BreakdownCell(F, 2, SignedCents(3_000), frozenset(G[1:]))],
        k=3,
    )
    assert second is not None
    assert {key[0] for key in second} == {None, F}
    assert len(second) == len(first) == 1 + 1 + 4 + 12
    assert second[ROOT] == 3_000
