# SPDX-License-Identifier: AGPL-3.0-or-later
"""No sum or difference of everything an officer sees isolates a small group through the
deposits screen, nor through the totals and the bank amounts together (decisions 12 and 13;
follow-ups note items 1 and 2; fix-round-2 note C1).

**The world.** A few givers give to a few funds in one or two months. Each gift is recorded
before one of several runs of the daily jobs; some are refunded later. The processor pays the
gifts and refunds out in payouts, which arrive (paid) after some run; some are never paid
out, and a payout holding a second payment for a gift (no gift's money) never has books that
agree. Each run, the totals job publishes a snapshot if the rule allows and then decides the
deposits now ready (``authz.deposits.plan_splits``), exactly as ``ops.jobs`` does. The
totals publisher is modelled as built (``authz.totals``, fix-round-2 C1): **a snapshot's
window is the payouts arrived, agreed and not yet counted**, published when the cadence
allows (``World.every``: per deposit, or at most once every so many runs, standing for
monthly) and the window holds ``k`` givers (``plan_snapshot``), else rolled into the next.

**What an officer sees** (every figure, from every run): every shown cell of every
published snapshot; every deposit's bank amount (shown always, and on the bank statement);
and for each deposit whose split was decided shown, its figures as ``split_view`` makes them:
each fund row, "other funds", and the corrections apart (fees and what the books cannot
explain are no giver's money here: the fee is the published formula of the gross, so it is
taken as known, which only helps the viewer).

**The oracle, written independently of ``authz.deposits``.** It reads only the *shape* of
what is shown (which funds a row names, whether corrections are apart) and builds, by its
own reading, which entries each figure covers; then it checks each figure's amount is that
sum. Every gift and every refund is its own unknown. Two ways of knowing are checked:

* *known structure*: the viewer knows which fund each gift went to (and who gave it);
  a combination isolates a group when it involves only that group's entries;
* *fund-blind*: the viewer does not know the funds; each entry is one unknown per fund
  (zero but in its own), so a combination that isolates "giver A's money in fund X" is
  caught even when A's whole amount is known from a bank amount (the lone-gift fund
  inference of the join note).

A group of fewer than ``k`` givers is *isolated beyond* a set of figures B when the span of
everything shown holds more vectors carried only by the group's unknowns than the span of B
does (exact integer rank; a group of ``k-1`` stands for its subsets). The properties:

1. for every world: nothing is isolated beyond **the published totals and the bank amounts
   together** (the deposits screen adds nothing), in both models;
2. for **every** world: nothing is isolated that **the totals alone or the bank amounts
   alone** do not isolate, fund-blind. Fix-round-2 C1 made each deposit lie in one window;
   fix-round-3 item 3 counts each deposit's money in **the month the deposit is dated**
   (``World.month_of``), so no deposit is split across two months' cells either, and the
   deposit across a month end (``MONTHS``) isolates nothing now. Left, with known structure
   only: a fund's total less the bank amount of a deposit the viewer knows holds only that
   fund (``KNOWN``). The totals' own guarantee is the totals oracle's; a bank amount's is
   inherent.

What it does not prove, and what remains inferable, is in the fix-round-2 note.
"""

from __future__ import annotations

import itertools
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from fractions import Fraction
from math import gcd

import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from giving.authz.deposits import Entry, Payout, Split, plan_splits, split_view
from giving.authz.people import person_tokens, token_of
from giving.authz.totals import plan_snapshot
from giving.contracts.authz import BreakdownCell, DepositView
from giving.contracts.provider import PayoutLineCategory
from giving.contracts.reconcile import DepositLine
from giving.core.ids import FundId, GiverId, PayoutId, PayoutLineId
from giving.core.money import SignedCents

EXAMPLES = 1500
YEAR = 2026
GIVERS = [GiverId(uuid.UUID(int=0x200 + n)) for n in range(12)]
FUNDS = [FundId(uuid.UUID(int=0x100 + n)) for n in range(3)]
PAYOUTS = [PayoutId(uuid.UUID(int=0x300 + n)) for n in range(6)]


@dataclass(frozen=True)
class Gift:
    """One gift or refund: who, which fund, which month, recorded before which run, its
    amount (a refund is negative), and the payout it went out in (``None``: not yet). A
    ``duplicate`` is one giver's money on a payout that the ledger holds as no gift: a charge
    line with no fund (what the books cannot explain)."""

    giver: int
    fund: int
    month: int
    run: int
    cents: int
    payout: int | None
    refund: bool = False
    duplicate: bool = False  # a second payment for a gift (two tabs): no gift's, in no total


@dataclass(frozen=True)
class World:
    gifts: tuple[Gift, ...]
    arrivals: tuple[int, ...]  # payout p arrives (paid) after run arrivals[p]
    runs: int
    k: int = 3
    funds: int = 3
    every: int = 1  # the totals cadence: a snapshot at most once every so many runs
    cards: tuple[int, ...] = ()
    """R3 F5: the card each giver (an address) pays with; ``()``: each its own. Addresses
    sharing a card are one person: the oracle counts people, and the planners see each giver
    as their person's token (``authz.people``) exactly as the jobs do."""

    def person_of(self, giver: int) -> int:
        """The real person behind address ``giver``: the owner of the card it pays with."""
        return self.cards[giver] if self.cards else giver

    def token(self, giver: int) -> GiverId:
        """What the planners see for ``giver`` (``authz.people.person_tokens`` over every
        gift's giver and card, as ``church_tokens`` reads them from the books)."""
        paid = [(GIVERS[g.giver], bytes([self.person_of(g.giver)])) for g in self.gifts]
        return token_of(person_tokens(paid, ()), GIVERS[giver])

    def month_of(self, payout: int) -> int:
        """The month payout ``payout`` is dated (arrives): the latest month of the money it
        holds (a deposit comes after its gifts). Totals count all of a deposit's money in
        this month (fix-round-3 item 3)."""
        return max((g.month for g in self.gifts if g.payout == payout), default=1)


@dataclass
class Seen:
    """Everything shown, each figure as (entries, funds, amount): the sum over ``entries``
    of their money in ``funds`` (``None``: every fund). With known structure an entry's money
    is all in its own fund; fund-blind, it is one unknown per fund."""

    totals: list[tuple[frozenset[int], frozenset[int] | None, int]] = field(default_factory=list)
    banks: list[tuple[frozenset[int], int]] = field(default_factory=list)
    rows: list[tuple[frozenset[int], frozenset[int] | None, int]] = field(default_factory=list)
    decided: dict[int, Split] = field(default_factory=dict)
    cells: dict[int, tuple[int, int] | None] = field(default_factory=dict)  # entry: (seq, month)


# --- Running the jobs over the world --------------------------------------------------------


def breakdown(world: World, gifts: Iterable[Gift]) -> list[BreakdownCell]:
    """The ledger's paid breakdown: each paid entry in its deposit's month."""
    cells: dict[tuple[int, int], tuple[int, set[GiverId]]] = {}
    for g in gifts:
        month = world.month_of(present(g.payout))
        net, who = cells.get((g.fund, month), (0, set()))
        cells[(g.fund, month)] = (net + g.cents, who | {world.token(g.giver)})
    return [
        BreakdownCell(FUNDS[f], m, SignedCents(net), frozenset(who))
        for (f, m), (net, who) in sorted(cells.items())
    ]


def present(payout: int | None) -> int:
    assert payout is not None  # only paid entries are in a total
    return payout


def months_of(quarter: int | None, month: int | None) -> frozenset[int]:
    if month is not None:
        return frozenset({month})
    if quarter is not None:
        return frozenset(range(quarter * 3 - 2, quarter * 3 + 1))
    return frozenset(range(1, 13))


def lines_of(world: World, payout: int) -> list[DepositLine]:
    return [
        DepositLine(
            line_id=PayoutLineId(uuid.UUID(int=0x1000 + i)),
            category=PayoutLineCategory.REFUND if g.refund else PayoutLineCategory.CHARGE,
            gross_cents=SignedCents(g.cents),
            fee_cents=SignedCents(0),
            net_cents=SignedCents(g.cents),
            fund_id=None if g.duplicate else FUNDS[g.fund],
            giver_id=GIVERS[g.giver],
            acknowledged=False,
        )
        for i, g in enumerate(world.gifts)
        if g.payout == payout
    ]


Planner = Callable[
    [Sequence[Payout], Sequence[Entry], Mapping[PayoutId, Split], int], dict[PayoutId, Split]
]


def matched(world: World, p: int) -> bool:
    """Whether payout ``p``'s books agree: every line on it one of the ledger's entries (a
    second payment for a gift is no entry, so its payout is ``mismatch``)."""
    return not any(g.duplicate and g.payout == p for g in world.gifts)


def run_jobs(world: World, planner: Planner = plan_splits) -> Seen:
    """The totals job and the deposit decisions, run after run, as ``ops.jobs`` runs them.

    The totals publisher as built (fix-round-2 C1, ``authz.totals``): a snapshot's window is
    the deposits arrived (paid), whose books agree, and not counted before; it is published
    when the cadence allows (``world.every``: at most once every so many runs; 1 is per
    deposit, more stands for monthly) and the window holds ``k`` givers, else the deposits
    roll into the next window. Each entry's cell is the snapshot that counted its deposit."""
    seen = Seen()
    previous: dict[tuple[FundId | None, int | None, int | None], bool] | None = None
    seq, last = 0, None
    window_of: dict[int, int] = {}  # entry index: snapshot seq that counted its payout
    counted: dict[int, int] = {}  # payout: snapshot seq that counted it
    for run in range(world.runs):
        recorded = [(i, g) for i, g in enumerate(world.gifts) if g.run <= run and not g.duplicate]
        candidates = {
            p
            for p, arrival in enumerate(world.arrivals)
            if arrival <= run and p not in counted and matched(world, p)
        }
        due = last is None or run - last >= world.every
        if due and candidates:
            window = [g for _, g in recorded if g.payout in candidates]
            paid = [g for _, g in recorded if g.payout in candidates or g.payout in counted]
            planned = plan_snapshot(
                previous=previous,
                cumulative=breakdown(world, paid),
                window=breakdown(world, window),
                k=world.k,
            )
            if planned is not None:
                seq, last = seq + 1, run
                for p in candidates:
                    counted[p] = seq
                for i, g in recorded:
                    if g.payout in candidates:
                        window_of[i] = seq
                for (fund, quarter, month), cents in planned.items():
                    if cents is not None:
                        covered = frozenset(
                            i
                            for i, g in recorded
                            if g.payout in counted
                            and world.month_of(present(g.payout)) in months_of(quarter, month)
                        )
                        funds = None if fund is None else frozenset({FUNDS.index(fund)})
                        seen.totals.append((covered, funds, cents))
                previous = {key: cents is None for key, cents in planned.items()}
        entries = [
            Entry(
                key=str(i),
                giver=world.token(g.giver),
                fund=FUNDS[g.fund],
                cell=None
                if i not in window_of
                else (YEAR, window_of[i], world.month_of(present(g.payout))),
                correction=g.refund,
            )
            for i, g in recorded
        ]
        by_key = {e.key: e for e in entries}
        payouts = [
            Payout(
                PAYOUTS[p],
                tuple(by_key[str(i)] for i, g in recorded if g.payout == p),
                # P08's lines: a payout holding money the ledger has as no gift is not ready.
                ready=matched(world, p),
            )
            for p, arrival in enumerate(world.arrivals)
            if arrival <= run
        ]
        decided = {PAYOUTS[p]: s for p, s in seen.decided.items()}
        for payout_id, split in planner(payouts, entries, decided, world.k).items():
            seen.decided[PAYOUTS.index(payout_id)] = split
    seen.cells = {
        i: None if i not in window_of else (window_of[i], world.month_of(present(g.payout)))
        for i, g in enumerate(world.gifts)
    }
    for p, _ in enumerate(world.arrivals):
        members = frozenset(i for i, g in enumerate(world.gifts) if g.payout == p)
        amount = sum(world.gifts[i].cents for i in members)
        seen.banks.append((members, amount))
        split = seen.decided.get(p, Split.HIDDEN)
        if split is not Split.HIDDEN:
            view = split_view(str(PAYOUTS[p]), date(YEAR, 1, 1), amount, lines_of(world, p),
                              split, k=world.k)  # fmt: skip
            seen.rows += figures_of(world, p, view)
    return seen


def figures_of(
    world: World, p: int, view: DepositView
) -> list[tuple[frozenset[int], frozenset[int] | None, int]]:
    """The oracle's own reading of a shown deposit: which entries and funds each figure
    covers, from the view's shape only; each amount is checked against that sum."""
    members = [i for i, g in enumerate(world.gifts) if g.payout == p]
    apart = view.corrections_cents is not None
    in_rows = [
        i for i in members if not (apart and world.gifts[i].refund) and not world.gifts[i].duplicate
    ]
    alone = {FUNDS.index(r.fund_id) for r in view.funds if r.fund_id is not None}
    figures: list[tuple[frozenset[int], frozenset[int] | None, int]] = []
    for row in view.funds:
        funds = (
            frozenset({FUNDS.index(row.fund_id)})
            if row.fund_id is not None
            else frozenset(range(world.funds)) - alone
        )
        covered = [i for i in in_rows if world.gifts[i].fund in funds]
        assert row.gross_cents == sum(world.gifts[i].cents for i in covered)
        figures.append((frozenset(in_rows), funds, row.gross_cents))
    # A fund with no row says the deposit holds nothing of it: a figure too (zero).
    others = frozenset(range(world.funds)) - alone
    named = others if any(row.fund_id is None for row in view.funds) else frozenset()
    for fund in sorted(others - named):
        assert not any(world.gifts[i].fund == fund for i in in_rows)
        figures.append((frozenset(in_rows), frozenset({fund}), 0))
    if apart:
        refunds = frozenset(i for i in members if world.gifts[i].refund)
        assert view.corrections_cents == sum(world.gifts[i].cents for i in refunds)
        figures.append((refunds, None, view.corrections_cents or 0))
    unexplained = frozenset(i for i in members if world.gifts[i].duplicate)
    assert view.unexplained_cents == sum(world.gifts[i].cents for i in unexplained)
    figures.append((unexplained, None, view.unexplained_cents or 0))
    return figures


# --- The oracle -----------------------------------------------------------------------------


def rank(rows: Sequence[Sequence[int]]) -> int:
    """Exact rank of an integer matrix (fraction-free elimination)."""
    matrix = [list(r) for r in rows if any(r)]
    rank_, col = 0, 0
    width = len(matrix[0]) if matrix else 0
    while rank_ < len(matrix) and col < width:
        pivot = next((r for r in range(rank_, len(matrix)) if matrix[r][col]), None)
        if pivot is None:
            col += 1
            continue
        matrix[rank_], matrix[pivot] = matrix[pivot], matrix[rank_]
        top = matrix[rank_]
        for r in range(rank_ + 1, len(matrix)):
            if matrix[r][col]:
                factor, lead = matrix[r][col], top[col]
                matrix[r] = [lead * x - factor * y for x, y in zip(matrix[r], top, strict=True)]
        rank_ += 1
        col += 1
    return rank_


def _isolated(matrix: list[list[int]], keep: list[int]) -> int:
    """How many independent vectors of ``matrix``'s span are carried by the dropped
    columns only: rank minus the rank without them."""
    return rank(matrix) - rank([[row[c] for c in keep] for row in matrix])


@dataclass(frozen=True)
class Model:
    """Columns of one way of knowing: ``(entry, fund)``; known structure has one per entry
    (its own fund), fund-blind one per entry and fund."""

    columns: tuple[tuple[int, int], ...]

    def vector(
        self, covered: frozenset[int], funds: frozenset[int] | None, world: World
    ) -> list[int]:
        return [1 if i in covered and (funds is None or f in funds) else 0 for i, f in self.columns]


def known(world: World) -> Model:
    return Model(tuple((i, g.fund) for i, g in enumerate(world.gifts)))


def blind(world: World) -> Model:
    return Model(tuple((i, f) for i in range(len(world.gifts)) for f in range(world.funds)))


def leak(
    world: World,
    model: Model,
    shown: Sequence[tuple[frozenset[int], frozenset[int] | None, int]],
    allowed: Sequence[tuple[frozenset[int], frozenset[int] | None, int]],
) -> frozenset[int] | None:
    """A group of fewer than ``k`` givers isolated by ``shown`` beyond ``allowed``, or None."""
    full = [model.vector(c, f, world) for c, f, _ in [*allowed, *shown]]
    base = [model.vector(c, f, world) for c, f, _ in allowed]
    givers = sorted({world.person_of(g.giver) for g in world.gifts})  # people (R3 F5)
    for group in itertools.combinations(givers, min(world.k - 1, len(givers))):
        keep = [
            n
            for n, (i, _) in enumerate(model.columns)
            if world.person_of(world.gifts[i].giver) not in group
        ]
        if _isolated(full, keep) > _isolated(base, keep):
            return frozenset(group)
    return None


def carried_only_by(matrix: list[list[int]], inside: list[int]) -> list[list[Fraction]]:
    """A basis of the vectors of ``matrix``'s span that are zero outside the columns
    ``inside``, restricted to those columns: the combinations ``c`` with ``c`` times the
    other columns zero (a null space, exact rational arithmetic), times ``inside``."""
    outside = [n for n in range(len(matrix[0]) if matrix else 0) if n not in inside]
    # Null space of the transpose of the outside columns: c with sum_r c_r * M[r][o] = 0.
    rows = [[Fraction(matrix[r][o]) for r in range(len(matrix))] for o in outside]
    pivots: list[int] = []
    reduced: list[list[Fraction]] = []
    for row in rows:
        for pivot, ref in zip(pivots, reduced, strict=True):
            if row[pivot]:
                row = [x - row[pivot] * y for x, y in zip(row, ref, strict=True)]
        lead = next((i for i, x in enumerate(row) if x), None)
        if lead is None:
            continue
        row = [x / row[lead] for x in row]
        for n, ref in enumerate(reduced):
            if ref[lead]:
                reduced[n] = [x - ref[lead] * y for x, y in zip(ref, row, strict=True)]
        pivots.append(lead)
        reduced.append(row)
    free = [r for r in range(len(matrix)) if r not in pivots]
    basis = []
    for f in free:
        c = [Fraction(0)] * len(matrix)
        c[f] = Fraction(1)
        for pivot, ref in zip(pivots, reduced, strict=True):
            c[pivot] = -ref[f]
        basis.append([sum(c[r] * matrix[r][i] for r in range(len(matrix))) for i in inside])
    return basis


def frank(rows: Sequence[Sequence[Fraction]]) -> int:
    """Exact rank of a rational matrix."""
    return rank([[int(x * d) for x in r] for r in rows for d in [_denominator(r)]])


def _denominator(row: Sequence[Fraction]) -> int:
    d = 1
    for x in row:
        d = d * x.denominator // gcd(d, x.denominator)
    return d


def combined_leak(
    world: World,
    model: Model,
    totals: Sequence[tuple[frozenset[int], frozenset[int] | None, int]],
    banks: Sequence[tuple[frozenset[int], frozenset[int] | None, int]],
    rows: Sequence[tuple[frozenset[int], frozenset[int] | None, int]],
) -> frozenset[int] | None:
    """A group of fewer than ``k`` givers isolated by everything shown together beyond what
    the totals alone and the bank amounts alone isolate, or None."""
    full = [model.vector(c, f, world) for c, f, _ in [*totals, *banks, *rows]]
    alone_t = [model.vector(c, f, world) for c, f, _ in totals]
    alone_b = [model.vector(c, f, world) for c, f, _ in banks]
    givers = sorted({world.person_of(g.giver) for g in world.gifts})  # people (R3 F5)
    for group in itertools.combinations(givers, min(world.k - 1, len(givers))):
        inside = [
            n
            for n, (i, _) in enumerate(model.columns)
            if world.person_of(world.gifts[i].giver) in group
        ]
        keep = [n for n in range(len(model.columns)) if n not in inside]
        either = [*carried_only_by(alone_t, inside), *carried_only_by(alone_b, inside)]
        if _isolated(full, keep) > frank(either):
            return frozenset(group)
    return None


def banks_of(seen: Seen) -> list[tuple[frozenset[int], frozenset[int] | None, int]]:
    return [(members, None, amount) for members, amount in seen.banks]


def checks(world: World, planner: Planner = plan_splits) -> list[str]:
    """Every property the world breaks (empty: none)."""
    seen = run_jobs(world, planner)
    problems: list[str] = []
    for name, model in (("known", known(world)), ("blind", blind(world))):
        found = leak(world, model, seen.rows, [*seen.totals, *banks_of(seen)])
        if found is not None:
            problems.append(f"{name}: deposits isolate {sorted(found)} beyond totals and banks")
    found = combined_leak(world, blind(world), seen.totals, banks_of(seen), seen.rows)
    if found is not None:
        problems.append(f"aligned: {sorted(found)} isolated beyond totals or banks alone")
    return problems


def one_month_each(world: World) -> bool:
    """Whether every payout holds money of one month only (by the gifts' own dates)."""
    return all(
        len({g.month for g in world.gifts if g.payout == p}) <= 1
        for p, _ in enumerate(world.arrivals)
    )


def windows_are_whole_deposits(world: World, seen: Seen) -> bool:
    """Every payout's entries lie in one published window, or in none (not yet counted)."""
    for p, _ in enumerate(world.arrivals):
        windows = {
            None if seen.cells[i] is None else seen.cells[i][0]  # type: ignore[index]
            for i, g in enumerate(world.gifts)
            if g.payout == p and not g.duplicate
        }
        if len(windows) > 1:
            return False
    return True


# --- Worlds ---------------------------------------------------------------------------------


def G(  # noqa: N802 - a short name for the worked examples
    giver: int,
    fund: int = 0,
    payout: int | None = 0,
    *,
    run: int = 0,
    month: int = 1,
    cents: int = 1_000,
    refund: bool = False,
) -> Gift:
    return Gift(giver, fund, month, run, -abs(cents) if refund else cents, payout, refund)


# The join note's case (section 7 item 1): a deposit from one giver, total only, and the
# others shown by fund; the month's fund total minus their rows names the lone gift's fund.
LONE = World(
    (G(0, 0, 1), G(1, 0), G(2, 0), G(3, 0), G(4, 1), G(5, 1), G(6, 1)),
    arrivals=(0, 0), runs=1, funds=2,
)  # fmt: skip
# Item 2: a deposit from enough givers whose corrections are one giver's refund.
REFUND = World(
    (G(0), G(1), G(2), G(0, refund=True, cents=400, payout=1, run=1),
     G(3, payout=1, run=1), G(4, payout=1, run=1), G(5, payout=1, run=1)),
    arrivals=(0, 1), runs=2, funds=1,
)  # fmt: skip
# Paid out across two runs: under the follow-ups' totals (windows by recorded time) the
# deposit straddled two windows and its part in the second was one gift; now its gifts wait
# and are counted together in the window that counts the deposit (fix-round-2 C1).
STRADDLE = World(
    (G(0), G(1), G(2), G(3, run=1), G(4, payout=1, run=1), G(5, payout=1, run=1)),
    arrivals=(1, 1), runs=2, funds=1,
)  # fmt: skip
# Rule 3: the hidden deposits of a cell come from three givers, but only one of them is in
# fund 1, and its deposit holds money of fund 0 too.
PER_FUND = World(
    (G(0, 0, 1), G(0, 1, 1), G(1, 0, 2), G(2, 0, 3),
     G(3, 0), G(4, 0), G(5, 0), G(3, 1), G(4, 1), G(5, 1), G(6, 1)),
    arrivals=(0, 0, 0, 0), runs=1, funds=2,
)  # fmt: skip


# The end-to-end tester's case, exact: givers 1-3 on day 1 and 5-7 on day 3 each in a
# deposit shown by fund, giver 4 alone on day 2 total only, then one snapshot; fund 0's total
# less the two rows was giver 4's gift (and so its fund: the church has two funds).
TESTER = World(
    (G(0), G(1), G(2), G(3, payout=1), G(4, payout=2), G(5, payout=2), G(6, payout=2),
     G(7, fund=1, payout=3), G(8, fund=1, payout=3), G(9, fund=1, payout=3)),
    arrivals=(0, 0, 0, 0), runs=1, funds=2,
)  # fmt: skip
# Fix-round-2 C1: one gift never paid out, three paid. Under windows by recorded time the
# year's total less the bank amount was that gift; now it is in no total.
UNPAID = World((G(0), G(1), G(2), G(3, payout=None)), arrivals=(0,), runs=1, funds=1)
# Fix-round-2 C1: a deposit from two givers alone rolls into the next window.
ROLLED = World(
    (G(0), G(1), G(2, payout=1, run=1), G(3, payout=1, run=1)),
    arrivals=(0, 1), runs=2, funds=1,
)  # fmt: skip
# Closed by fix-round-3 item 3 (was what remained after fix round 2): one window, two
# deposits each holding money of both months. With the gifts' own months, month 1's total
# less the first deposit's bank amount was giver 3's month-1 gift less giver 2's month-2
# gift: two givers. Now each deposit's money is in its own month: nothing isolated.
MONTHS = World(
    (G(0), G(1), G(2, month=2), G(3, payout=1), G(4, payout=1, month=2),
     G(5, payout=1, month=2)),
    arrivals=(0, 0), runs=1, funds=1,
)  # fmt: skip
# What remains, known structure (fix-round-2 note): a one-gift deposit the viewer knows
# went to fund 0; fund 0's total (three givers) less that bank amount is the other two.
KNOWN = World(
    (G(5), G(0, 0, 1), G(4, 0, 1), G(1, 1, 1), G(2, 1, 1), G(3, 1, 1)),
    arrivals=(0, 0), runs=1, funds=2,
)  # fmt: skip
# Paid twice in two tabs: the second payment is no gift's, and the deposit's "not yet
# explained" figure would be exactly that one giver's amount.
DUPLICATE = World(
    (G(0), G(1), G(2), Gift(0, 0, 1, 0, 1_000, 0, duplicate=True)),
    arrivals=(0,), runs=1, funds=1,
)  # fmt: skip

# Found by the soak: one window, two months; the deposit of month 1 is from three givers,
# the other (month 2: one giver, and a second payment) never ready. The year's fund 1 total
# less the shown deposit's empty fund 1 row is the lone month-2 gift's fund-1 part. Hence
# rules 2 and 3 also take each whole window.
WINDOW = World(
    (G(2, payout=1), G(1, payout=1), G(0, payout=1), G(0, month=2),
     Gift(0, 0, 2, 0, 1_000, 0, duplicate=True)),
    arrivals=(0, 0), runs=1, funds=2,
)  # fmt: skip
# Found by the soak: one deposit shown as a single "other funds" row (its fund 1 part from
# two givers), the other deposit's fund 1 row shown: fund 1's total less that row is the
# first deposit's fund 1 part. Hence rule 1 checks each fund on its own.
MERGED = World(
    tuple(
        Gift(g, f, 1, 0, -300 if r else 1_000, p, r)
        for g, f, p, r in [(0, 1, 0, False), (0, 1, 1, True), (2, 0, 0, False),
                           (2, 0, 1, True), (1, 1, 0, False), (1, 1, 1, True),
                           (0, 0, 0, False), (0, 0, 1, True), (2, 1, 1, False),
                           (1, 0, 0, False), (1, 0, 1, True)]
    ),
    arrivals=(0, 0), runs=1, funds=2,
)  # fmt: skip


@st.composite
def worlds(draw: st.DrawFn) -> World:
    """Up to 7 givers, 3 funds, 3 runs, 3 payouts; gifts and refunds paid out in payouts that
    may straddle runs; now and then one never paid out. Drawn so that many deposits are big
    enough to be shown (the rule's interesting side)."""
    givers = draw(st.sampled_from([1, 2, 3, 4, 5, 6, 7, 5, 6, 7]))
    funds = draw(st.sampled_from([1, 1, 2, 2, 3]))
    runs = draw(st.integers(1, 3))
    months = draw(st.sampled_from([(1,), (1,), (1, 2)]))
    arrivals = tuple(sorted(draw(st.lists(st.integers(0, runs - 1), min_size=1, max_size=3))))
    gifts: list[Gift] = []
    for run in range(runs):
        for _ in range(draw(st.integers(1, 7))):
            payouts = [p for p, a in enumerate(arrivals) if a >= run]
            options = [*payouts] * 6 + [None] if payouts else [None]
            gift = Gift(
                giver=draw(st.integers(0, givers - 1)),
                fund=draw(st.integers(0, funds - 1)),
                month=draw(st.sampled_from(months)),
                run=run,
                cents=draw(st.sampled_from([1_000, 2_500, 700])),
                payout=draw(st.sampled_from(options)),
            )
            gifts.append(gift)
            if gift.payout is not None and draw(st.integers(0, 7)) == 0:
                gifts.append(replace(gift, duplicate=True))  # paid twice, in two tabs
            if draw(st.integers(0, 3)) == 0:
                later = draw(st.integers(run, runs - 1))
                payouts = [p for p, a in enumerate(arrivals) if a >= later]
                gifts.append(
                    replace(
                        gift,
                        run=later,
                        cents=-300,
                        refund=True,
                        payout=draw(st.sampled_from([*payouts, *payouts, None]))
                        if payouts
                        else None,
                    )
                )
    k = draw(st.sampled_from([3, 3, 3, 4]))
    every = draw(st.sampled_from([1, 1, 2]))
    return World(tuple(gifts), arrivals, runs, k, funds, every)


@st.composite
def busy_worlds(draw: st.DrawFn) -> World:
    """Busier: 5 to 8 givers, one or two funds, every gift paid out, refunds often recorded
    in the same window as gifts; most deposits are big enough to be shown."""
    givers = draw(st.integers(5, 8))
    funds = draw(st.integers(1, 2))
    runs = draw(st.integers(1, 3))
    arrivals = tuple(sorted(draw(st.lists(st.integers(0, runs - 1), min_size=1, max_size=3))))
    gifts: list[Gift] = []
    for run in range(runs):
        payouts = [p for p, a in enumerate(arrivals) if a >= run]
        if not payouts:
            continue
        for _ in range(draw(st.integers(3, 8))):
            gift = Gift(
                giver=draw(st.integers(0, givers - 1)),
                fund=draw(st.integers(0, funds - 1)),
                month=1,
                run=run,
                cents=1_000,
                payout=draw(st.sampled_from(payouts)),
            )
            gifts.append(gift)
            if draw(st.integers(0, 2)) == 0:
                gifts.append(
                    replace(gift, cents=-300, refund=True, payout=draw(st.sampled_from(payouts)))
                )
    return World(tuple(gifts), arrivals, runs, 3, funds, draw(st.sampled_from([1, 2])))


# R3 F5, the reviewer's case: one person gives under three invented addresses with one card
# (addresses 0, 1, 2; card 0), and one real giver (address 3) gives in the same deposit and
# month. Counting addresses, the deposit and the totals came from four "givers" and were
# shown; the person subtracts their own three gifts and has the real giver's.
SOCKS = World(
    (G(0, 0, 0), G(1, 0, 0), G(2, 0, 0), G(3, 0, 0, cents=7_777)),
    arrivals=(0,), runs=1, funds=1, cards=(0, 0, 0, 3),
)  # fmt: skip
# The same with two real givers besides the three addresses: two people, still too few.
SOCKS_TWO = World(
    (G(0, 0, 0), G(1, 0, 0), G(2, 0, 0), G(3, 0, 0), G(4, 0, 0, cents=2_500)),
    arrivals=(0,), runs=1, funds=1, cards=(0, 0, 0, 3, 4),
)  # fmt: skip


@st.composite
def card_worlds(draw: st.DrawFn) -> World:
    """Any world of the two families above with cards drawn for its addresses, so that
    several addresses are often one person (R3 F5): one person under up to three addresses
    with one card, and people with addresses of their own."""
    world = draw(st.one_of(worlds(), busy_worlds()))
    addresses = max((g.giver for g in world.gifts), default=0) + 1
    people = draw(st.integers(1, addresses))
    cards = tuple(draw(st.integers(0, people - 1)) for _ in range(addresses))
    return replace(world, cards=cards)


@settings(
    max_examples=EXAMPLES,
    derandomize=True,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
)
@given(st.one_of(worlds(), busy_worlds(), card_worlds()))
@example(SOCKS)
@example(SOCKS_TWO)
@example(LONE)
@example(REFUND)
@example(STRADDLE)
@example(PER_FUND)
@example(MERGED)
@example(WINDOW)
@example(TESTER)
@example(DUPLICATE)
@example(UNPAID)
@example(ROLLED)
@example(MONTHS)
@example(KNOWN)
def test_nothing_an_officer_sees_isolates_a_small_group_through_the_deposits(
    world: World,
) -> None:
    assert checks(world) == []


def small_worlds(givers: int) -> Iterable[World]:
    """Every world of this family for ``givers`` givers: one gift each, in one or two funds,
    split between up to three payouts in every way, with and without one refund of the first
    giver's gift (paid out in the first or the third payout); then the same over two runs,
    the last giver's gift recorded in the second (so payouts straddle the runs)."""
    for funds in itertools.product(range(2), repeat=givers):
        if funds[0] != 0:
            continue  # fund names are interchangeable
        for payouts in itertools.product(range(3), repeat=givers):
            if givers > 3 and payouts != tuple(sorted(payouts)):
                continue  # keep the larger worlds few
            for runs in (1, 2):
                gifts = [
                    G(g, funds[g], payouts[g], run=1 if runs == 2 and g == givers - 1 else 0)
                    for g in range(givers)
                ]
                for refund_in in (None, 0, 2):
                    extra = (
                        []
                        if refund_in is None
                        else [G(0, funds[0], refund_in, run=runs - 1, cents=300, refund=True)]
                    )
                    yield World(
                        tuple(gifts + extra),
                        arrivals=(runs - 1,) * 3,
                        runs=runs,
                        funds=max(funds) + 1,
                    )


@pytest.mark.parametrize("givers", [1, 2, 3, 4, 5])
def test_every_small_world_of_the_family_is_safe(givers: int) -> None:
    """1, 2, 3, 4 and 5 givers: k-2 to k+2 for the default threshold of 3."""
    problems = {}
    for world in small_worlds(givers):
        found = checks(world)
        if found:
            problems[repr(world)] = found
    assert problems == {}


# --- The oracle is right --------------------------------------------------------------------


def show_everything_big(
    payouts: Sequence[Payout],
    entries: Sequence[Entry],
    decided: Mapping[PayoutId, Split],
    k: int,
) -> dict[PayoutId, Split]:
    """The join's design: every deposit from ``k`` givers or more shown by fund, its
    corrections apart; the rest total only."""
    del entries
    return {
        p.payout_id: Split.SHOWN_CORRECTIONS_APART
        if len({e.giver for e in p.entries if not e.correction}) >= k
        else Split.HIDDEN
        for p in payouts
        if p.payout_id not in decided
    }


def test_the_oracle_catches_the_join_designs_leaks() -> None:
    """The lone gift's fund (fund-blind), the lone refund and the per-fund remainder (known
    structure) are each caught under the join's design, and none under ours."""
    assert any(p.startswith("blind") for p in checks(LONE, show_everything_big))
    assert any(p.startswith("known") for p in checks(REFUND, show_everything_big))
    assert any(p.startswith("known") for p in checks(PER_FUND, show_everything_big))
    for world in (LONE, REFUND, STRADDLE, PER_FUND, MERGED):
        assert checks(world) == []


def test_what_our_rule_shows_in_the_worked_examples() -> None:
    """Not everything is hidden: the rule shows what is safe to show."""
    assert run_jobs(LONE).decided == {0: Split.HIDDEN, 1: Split.HIDDEN}
    assert run_jobs(REFUND).decided == {0: Split.SHOWN, 1: Split.SHOWN}  # refund folded in
    alone = World((G(0), G(1), G(2)), arrivals=(0,), runs=1, funds=1)
    assert run_jobs(alone).decided == {0: Split.SHOWN}
    apart = World(
        (G(0), G(1), G(2), G(0, refund=True), G(1, refund=True), G(2, refund=True)),
        arrivals=(0,), runs=1, funds=1,
    )  # fmt: skip
    assert run_jobs(apart).decided == {0: Split.SHOWN_CORRECTIONS_APART}
    assert run_jobs(PER_FUND).decided[0] is Split.HIDDEN


def test_the_rank_test_agrees_with_enumerating_every_sum_and_difference() -> None:
    """On the worked examples under the join's design, brute force over every sum and
    difference (coefficients -1, 0, 1) of the distinct figure vectors finds one carried only
    by fewer than ``k`` givers' unknowns that the totals and banks alone do not give: the rank
    test's leak is a real sum or difference."""
    for world in (LONE, REFUND, PER_FUND):
        seen = run_jobs(world, show_everything_big)
        model = blind(world) if world is LONE else known(world)
        base = [*seen.totals, *banks_of(seen)]
        assert leak(world, model, seen.rows, base) is not None
        vectors = sorted({tuple(model.vector(c, f, world)) for c, f, _ in [*base, *seen.rows]})
        known_ = [model.vector(c, f, world) for c, f, _ in base]
        assert len(vectors) <= 12
        found = set()
        for coefficients in itertools.product((-1, 0, 1), repeat=len(vectors)):
            total = [
                sum(c * v[n] for c, v in zip(coefficients, vectors, strict=True))
                for n in range(len(model.columns))
            ]
            who = {world.gifts[model.columns[n][0]].giver for n, x in enumerate(total) if x}
            if who and len(who) < world.k and rank([*known_, total]) > rank(known_):
                found.add(frozenset(who))  # not already given by the totals and banks
        assert found


def test_the_end_to_end_testers_fund_inference_is_closed() -> None:
    """Exact under the join's design (fund-blind: giver 4's money in fund 0), closed under
    ours: another deposit is hidden with the day-2 one, so each fund's total less the shown
    rows is two deposits' money together (inequalities aside: follow-ups note)."""
    assert any(p.startswith("blind") for p in checks(TESTER, show_everything_big))
    assert checks(TESTER) == []
    decided = run_jobs(TESTER).decided
    assert decided[1] is Split.HIDDEN  # giver 4 alone
    # The last of the big deposits is hidden with it (smallest first, then by id): the
    # hidden group is four givers in two funds.
    assert (decided[0], decided[2], decided[3]) == (Split.SHOWN, Split.SHOWN, Split.HIDDEN)


def test_money_no_gift_explains_keeps_a_deposit_total_only() -> None:
    """The end-to-end tester's second leak: a second payment for one gift. Under the join's
    design the deposit was shown and its "not yet explained" figure was that one payment
    (it alone isolates the giver); under ours the deposit is never ready, so total only."""
    seen = run_jobs(DUPLICATE, show_everything_big)
    unexplained = [f for f in seen.rows if f[0] == frozenset({3})]
    assert unexplained == [(frozenset({3}), None, 1_000)]
    found = leak(DUPLICATE, known(DUPLICATE), unexplained, [])
    assert found is not None
    assert 0 in found  # the giver who paid twice (with any other: groups of k-1)
    assert run_jobs(DUPLICATE).decided == {}
    assert checks(DUPLICATE) == []


# --- Totals aligned with deposits (fix-round-2 C1) -------------------------------------------


@settings(max_examples=300, derandomize=True, deadline=None,
          suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large])  # fmt: skip
@given(st.one_of(worlds(), busy_worlds()))
def test_every_deposit_lies_in_one_window_and_nothing_unpaid_is_in_a_total(world: World) -> None:
    seen = run_jobs(world)
    assert windows_are_whole_deposits(world, seen)
    counted = {i for covered, _, _ in seen.totals for i in covered}
    assert all(world.gifts[i].payout is not None for i in counted)
    assert not any(world.gifts[i].duplicate for i in counted)
    for p, _ in enumerate(world.arrivals):  # a deposit with money no gift explains: none
        if not matched(world, p):
            assert not any(world.gifts[i].payout == p for i in counted)


def test_unpaid_money_and_small_deposits_wait() -> None:
    """The money never paid out is in no total (the old leak: the year less the bank amount
    was that gift, shown here by hand with the old figure); a deposit from two givers waits
    and is counted with the next."""
    seen = run_jobs(UNPAID)
    assert all(3 not in covered for covered, _, _ in seen.totals)
    assert checks(UNPAID) == []
    old_year = [(frozenset({0, 1, 2, 3}), None, 4_000)]  # what windows by time counted
    found = combined_leak(UNPAID, known(UNPAID), old_year, banks_of(seen), [])
    assert found is not None
    assert 3 in found  # with any other: groups of k-1
    rolled = run_jobs(ROLLED)
    assert rolled.cells == {0: (1, 1), 1: (1, 1), 2: (1, 1), 3: (1, 1)}  # one window, run 1
    assert checks(ROLLED) == []


def test_a_deposit_across_a_month_end_isolates_nothing_now() -> None:
    """Fix-round-3 item 3: what fix round 2 left (``MONTHS``): a deposit holding money of
    two months. Counted in its own month, it isolates nothing with the totals, in either
    model; the old reading (each gift in its own month) is shown by hand still to isolate
    the two givers, so the oracle bites on the old design."""
    assert not one_month_each(MONTHS)
    assert checks(MONTHS) == []  # property 2 now holds for it too
    seen = run_jobs(MONTHS)
    assert seen.totals  # published
    for model in (known(MONTHS), blind(MONTHS)):
        assert combined_leak(MONTHS, model, seen.totals, banks_of(seen), seen.rows) is None
    # The old reading: month 1 = gifts 0, 1, 3 (by the gifts' own months), month 2 = 2, 4, 5.
    by_gift_month = [
        (frozenset({0, 1, 3}), frozenset({0}), 3_000),
        (frozenset({2, 4, 5}), frozenset({0}), 3_000),
    ]
    found = combined_leak(MONTHS, known(MONTHS), by_gift_month, banks_of(seen), [])
    assert found == {2, 3}


def test_what_remains_a_second_payment_once_its_deposit_agrees() -> None:
    """Accepted by the lead (fix-round-3 item 4) and stated in the notes: a deposit holding
    a second payment is counted in no total while its books disagree. Once the steward
    explains the payment (the steward alone, with a reason, logged; officers and the
    bookkeeper see only that something is to be explained) and the books agree, its gifts
    are counted, and the bank amount less them is the second payment (in real money less
    the fee, which the model takes as known)."""
    seen = run_jobs(DUPLICATE)
    assert seen.totals == []  # never counted while the books disagree
    agreed = [(frozenset({0, 1, 2}), None, 3_000)]  # the window once counted
    found = combined_leak(DUPLICATE, known(DUPLICATE), agreed, banks_of(seen), [])
    assert found is not None
    assert 0 in found  # the giver who paid twice (with any other: groups of k-1)


def test_what_remains_a_one_gift_deposit_of_a_known_fund() -> None:
    """Also stated in the note: a viewer who knows a one-gift deposit went to fund 0 takes
    its bank amount (on the bank statement anyway) from fund 0's total: the rest of that
    fund's givers. Fund-blind it gives nothing (property 2)."""
    assert checks(KNOWN) == []
    seen = run_jobs(KNOWN)
    found = combined_leak(KNOWN, known(KNOWN), seen.totals, banks_of(seen), seen.rows)
    assert found == {0, 4}
    assert combined_leak(KNOWN, blind(KNOWN), seen.totals, banks_of(seen), seen.rows) is None


def test_sock_givers_count_as_one_person() -> None:
    """R3 F5: counted by address (each address its own card, the old count), the reviewer's
    case published a snapshot and showed the deposit by fund, both "from four givers"; counted
    by people (three addresses, one card), neither is shown. (The bank amount is shown
    either way: it is on the bank statement.)"""
    as_addresses = run_jobs(replace(SOCKS, cards=()))
    assert as_addresses.decided == {0: Split.SHOWN}
    assert as_addresses.totals
    as_people = run_jobs(SOCKS)
    assert as_people.decided == {}  # never ready: its window was never published
    assert as_people.totals == []
    assert checks(SOCKS) == checks(SOCKS_TWO) == []
