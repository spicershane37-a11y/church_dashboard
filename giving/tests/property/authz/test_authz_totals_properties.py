# SPDX-License-Identifier: AGPL-3.0-or-later
"""No sum or difference of shown totals, across snapshots, isolates a small group
(decision 12, ADR 0035; review authz F1, F3; BUILD.md P10: "a property test that no
combination of totals queries reveals a group smaller than the threshold").

**The world.** A few givers give to a few funds in a few months; each gift or correction is
recorded at one of several times, between which the publisher runs
(``authz.totals.plan_snapshot``, exactly what ``Totals.publish_snapshot`` stores). Every
cell of every published snapshot that is not hidden is a figure a non-steward can see.

**The oracle, written independently of ``authz.totals``.** Each giver's money in one
fund-month recorded in one publishing window is its own unknown (an *atom*). A shown figure
is the sum of the atoms it covers: the atoms of its fund (or every fund), of the months its
period covers, recorded up to its snapshot. The viewer can form any combination of the shown
figures (every sum and difference, and any multiple). A combination *isolates a group G* when
it involves at least one atom and only atoms of givers in G. The oracle looks for that, for
every group of fewer than ``k`` givers at once, exactly: the shown figures' span contains a
non-zero vector carried only by G's atoms precisely when removing G's atom columns lowers
the rank of the figure matrix (exact rational arithmetic). A group of ``k-1`` givers stands
for all its subsets. ``test_the_oracle_agrees_with_enumerating_every_sum_and_difference``
checks this rank test against brute-force enumeration of every sum and difference of the
figures, and ``test_the_oracle_catches_*`` show it finds the leaks the review demonstrated.

The property runs derandomized with a fixed, large number of examples (review: the old test
passed only by luck of the seed), and the review's falsifying case is an explicit example.
"""

from __future__ import annotations

import itertools
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction

from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from giving.authz.people import STAFF, person_tokens, token_of
from giving.authz.totals import plan_snapshot
from giving.contracts.authz import BreakdownCell
from giving.core.ids import FundId, GiverId
from giving.core.money import SignedCents

EXAMPLES = 2500
GIVERS = [GiverId(uuid.UUID(int=n + 1)) for n in range(6)]
FUNDS = [FundId(uuid.UUID(int=0x100 + n)) for n in range(3)]


@dataclass(frozen=True)
class Entry:
    """One gift or correction: who, which fund, which month, recorded before which run of the
    publisher (0-based), and its net cents (never 0: a recorded entry moves money)."""

    giver: int
    fund: int
    month: int
    run: int
    cents: int


@dataclass(frozen=True)
class Shown:
    """One figure a viewer sees: its snapshot (by run), fund (``None``: all) and months."""

    run: int
    fund: int | None
    months: frozenset[int]
    cents: int


def breakdown(entries: Iterable[Entry]) -> list[BreakdownCell]:
    """``LedgerApi.breakdown`` over ``entries``: net and exact giver set per fund-month."""
    cells: dict[tuple[int, int], tuple[int, set[GiverId]]] = {}
    for e in entries:
        net, who = cells.get((e.fund, e.month), (0, set()))
        cells[(e.fund, e.month)] = (net + e.cents, who | {GIVERS[e.giver]})
    return [
        BreakdownCell(
            fund_id=FUNDS[f], month=m, net_cents=SignedCents(net), giver_ids=frozenset(who)
        )
        for (f, m), (net, who) in sorted(cells.items())
    ]


def months_of(quarter: int | None, month: int | None) -> frozenset[int]:
    if month is not None:
        return frozenset({month})
    if quarter is not None:
        return frozenset(range(quarter * 3 - 2, quarter * 3 + 1))
    return frozenset(range(1, 13))


def publish_all(entries: Sequence[Entry], runs: int, k: int) -> list[Shown]:
    """Run the publisher ``runs`` times as the daily job would; every shown figure."""
    shown: list[Shown] = []
    previous: dict[tuple[FundId | None, int | None, int | None], bool] | None = None
    since = -1  # the run of the last published snapshot
    for run in range(runs):
        window = [e for e in entries if since < e.run <= run]
        cumulative = [e for e in entries if e.run <= run]
        planned = plan_snapshot(
            previous=previous, cumulative=breakdown(cumulative), window=breakdown(window), k=k
        )
        if planned is None:
            continue
        for (fund, quarter, month), cents in planned.items():
            if cents is not None:
                index = None if fund is None else FUNDS.index(fund)
                shown.append(Shown(run, index, months_of(quarter, month), cents))
        previous = {key: cents is None for key, cents in planned.items()}
        since = run
    return shown


# --- The oracle ---------------------------------------------------------------------------


def atoms_of(entries: Sequence[Entry]) -> list[tuple[int, int, int, int]]:
    """(giver, fund, month, run) for every entry: each its own unknown."""
    return sorted({(e.giver, e.fund, e.month, e.run) for e in entries})


def vector(fig: Shown, atoms: Sequence[tuple[int, int, int, int]]) -> list[int]:
    return [
        1 if (fig.fund is None or fig.fund == f) and m in fig.months and run <= fig.run else 0
        for (_, f, m, run) in atoms
    ]


def rank(rows: Iterable[Sequence[int]]) -> int:
    """Exact rank over the rationals (incremental Gaussian elimination)."""
    basis: list[tuple[int, list[Fraction]]] = []  # (pivot column, row with 1 at the pivot)
    for raw in rows:
        row = [Fraction(x) for x in raw]
        for pivot, b in basis:
            if row[pivot]:
                factor = row[pivot]
                row = [x - factor * y for x, y in zip(row, b, strict=True)]
        lead = next((i for i, x in enumerate(row) if x), None)
        if lead is not None:
            basis.append((lead, [x / row[lead] for x in row]))
    return len(basis)


def isolated_group(
    entries: Sequence[Entry], shown: Sequence[Shown], k: int
) -> frozenset[int] | None:
    """A group of fewer than ``k`` givers some combination of ``shown`` isolates, or None."""
    atoms = atoms_of(entries)
    matrix = [vector(fig, atoms) for fig in shown]
    full = rank(matrix)
    givers = sorted({a[0] for a in atoms})
    size = min(k - 1, len(givers))
    for group in itertools.combinations(givers, size):
        keep = [i for i, a in enumerate(atoms) if a[0] not in group]
        if rank([[row[i] for i in keep] for row in matrix]) < full:
            return frozenset(group)
    return None


def enumerate_isolated(
    entries: Sequence[Entry], shown: Sequence[Shown], k: int
) -> frozenset[int] | None:
    """Brute force: every sum and difference (coefficients -1, 0, 1) of the distinct shown
    figure vectors; the first that involves some atom and only atoms of fewer than ``k``
    givers."""
    atoms = atoms_of(entries)
    distinct = sorted({tuple(vector(fig, atoms)) for fig in shown})
    for coefficients in itertools.product((-1, 0, 1), repeat=len(distinct)):
        total = [
            sum(c * v[i] for c, v in zip(coefficients, distinct, strict=True))
            for i in range(len(atoms))
        ]
        who = frozenset(atoms[i][0] for i, x in enumerate(total) if x)
        if who and len(who) < k:
            return who
    return None


# --- Worlds -------------------------------------------------------------------------------


@st.composite
def worlds(draw: st.DrawFn, max_per_run: int = 8) -> tuple[list[Entry], int, int]:
    """Up to 6 givers, 3 funds, 4 publisher runs; few months, so that cells often hold
    enough givers to be shown and windows often hold enough to be published."""
    givers = draw(st.sampled_from([1, 2, 3, 4, 5, 6, 6, 5, 4]))
    funds = draw(st.integers(1, len(FUNDS)))
    runs = draw(st.sampled_from([1, 2, 3, 4, 4, 3]))
    months = draw(st.sampled_from([(1,), (1,), (1, 2), (1, 2, 3), (1, 4), (2, 3, 12)]))
    entries: list[Entry] = []
    for run in range(runs):
        entries += draw(
            st.lists(
                st.builds(
                    Entry,
                    giver=st.integers(0, givers - 1),
                    fund=st.integers(0, funds - 1),
                    month=st.sampled_from(months),
                    run=st.just(run),
                    cents=st.sampled_from([500, 1_000, 2_500, -300]),
                ),
                min_size=min(2, max_per_run),
                max_size=max_per_run,
            )
        )
    k = draw(st.sampled_from([3, 3, 3, 4]))
    return entries, runs, k


def E(giver: int, fund: int, month: int, run: int = 0, cents: int = 1_000) -> Entry:  # noqa: N802
    return Entry(giver, fund, month, run, cents)


# The review's falsifying case (F3): one fund with two months of three givers each, a second
# fund given to by one of them only. With lower-bound counts the year and the first fund were
# shown and the second fund came out by subtraction.
REVIEW_F3 = (
    [E(0, 0, 1), E(1, 0, 1), E(2, 0, 1), E(3, 0, 2), E(4, 0, 2), E(5, 0, 2), E(0, 1, 1)],
    1,
    3,
)
# Review F1, E2/E3: the same period read twice (month to date), one giver apart.
REVIEW_F1_TWICE = ([E(0, 0, 1), E(1, 0, 1), E(2, 0, 1), E(3, 0, 1, run=1)], 2, 3)
# Review F1, E4: the fund's figure and one month of it, from two different reads.
REVIEW_F1_SHAPES = (
    [E(0, 0, 1), E(1, 0, 1), E(2, 0, 1), E(3, 0, 2), E(0, 1, 2), E(1, 1, 2), E(2, 1, 2)],
    2,
    3,
)


@settings(
    max_examples=EXAMPLES,
    derandomize=True,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
)
@given(worlds())
@example(REVIEW_F3)
@example(REVIEW_F1_TWICE)
@example(REVIEW_F1_SHAPES)
def test_no_combination_of_published_totals_isolates_a_small_group(
    world: tuple[list[Entry], int, int],
) -> None:
    entries, runs, k = world
    shown = publish_all(entries, runs, k)
    assert isolated_group(entries, shown, k) is None


@settings(max_examples=EXAMPLES // 5, derandomize=True, deadline=None)
@given(worlds(max_per_run=3))
def test_every_shown_figure_is_the_true_sum_of_what_it_covers(
    world: tuple[list[Entry], int, int],
) -> None:
    """Hiding never falsifies a figure: each shown cell is exactly its gifts' net."""
    entries, runs, k = world
    for fig in publish_all(entries, runs, k):
        expected = sum(
            e.cents
            for e in entries
            if e.run <= fig.run
            and (fig.fund is None or e.fund == fig.fund)
            and e.month in fig.months
        )
        assert fig.cents == expected


# --- The oracle is right ------------------------------------------------------------------


def naive_publish(entries: Sequence[Entry], runs: int, k: int) -> list[Shown]:
    """Phase 1's design: every read shows the live figures with only cells from fewer than
    ``k`` givers hidden (no complementary hiding, no snapshots)."""
    shown: list[Shown] = []
    for run in range(runs):
        live = [e for e in entries if e.run <= run]
        for fund in [None, *range(len(FUNDS))]:
            for quarter, month in (
                [(None, None)]
                + [(q, None) for q in range(1, 5)]
                + [((m - 1) // 3 + 1, m) for m in range(1, 13)]
            ):
                months = months_of(quarter, month)
                inside = [e for e in live if (fund is None or e.fund == fund) and e.month in months]
                if len({e.giver for e in inside}) >= k:
                    shown.append(Shown(run, fund, months, sum(e.cents for e in inside)))
    return shown


def test_the_oracle_catches_the_review_examples_under_the_old_design() -> None:
    for entries, runs, k in (REVIEW_F3, REVIEW_F1_TWICE, REVIEW_F1_SHAPES):
        assert isolated_group(entries, naive_publish(entries, runs, k), k) is not None


def test_the_oracle_catches_a_single_small_figure() -> None:
    entries = [E(0, 0, 1), E(1, 0, 1)]
    assert isolated_group(entries, [Shown(0, 0, frozenset({1}), 2_000)], 3) == {0, 1}
    assert isolated_group(entries, [], 3) is None


@settings(max_examples=300, derandomize=True, deadline=None)
@given(worlds(max_per_run=2))
def test_the_oracle_agrees_with_enumerating_every_sum_and_difference(
    world: tuple[list[Entry], int, int],
) -> None:
    """On worlds small enough to enumerate, against the leaky Phase 1 design (so that both
    leaks and safe cases occur): whenever brute force finds a sum or difference that isolates
    a small group, the rank oracle finds one too (it also sees combinations with larger
    coefficients, so it may find more, never fewer)."""
    entries, runs, k = world
    shown = naive_publish(entries, runs, k)
    atoms = atoms_of(entries)
    if len({tuple(vector(f, atoms)) for f in shown}) > 9:
        return  # 3**9 combinations is enough for one example
    if enumerate_isolated(entries, shown, k) is not None:
        assert isolated_group(entries, shown, k) is not None


# --- People, not addresses (R3 F5) ----------------------------------------------------------
#
# A person may give under several addresses with one card, and the church's own officer,
# steward or bookkeeper may give too. The publisher sees each address as its person's token
# (``authz.people.person_tokens``: addresses joined by a shared card; the church's own as
# ``STAFF``, counted as nobody), exactly as ``Totals.publish_snapshot`` reads them from the
# books. The oracle knows the truth: each card is one person, and an attacker from the church
# knows their own giving, so their atoms are known (dropped from the unknowns). The property:
# no combination isolates fewer than ``k`` of the other people.


def tokens_of(
    entries: Sequence[Entry], cards: Sequence[int], staff: frozenset[int]
) -> dict[GiverId, GiverId]:
    """What the books give ``church_tokens``: each address and its card, and the addresses
    that are a church user's own (each staff person's first address)."""
    paid = [(GIVERS[e.giver], bytes([cards[e.giver]])) for e in entries]
    own = [GIVERS[a] for a in range(len(cards)) if cards[a] in staff and cards.index(cards[a]) == a]
    return person_tokens(paid, own)


def people_breakdown(
    entries: Iterable[Entry], tokens: Mapping[GiverId, GiverId]
) -> list[BreakdownCell]:
    return [
        BreakdownCell(
            cell.fund_id,
            cell.month,
            cell.net_cents,
            frozenset(token_of(tokens, g) for g in cell.giver_ids),
        )
        for cell in breakdown(entries)
    ]


def publish_people(
    entries: Sequence[Entry], runs: int, k: int, tokens: Mapping[GiverId, GiverId]
) -> list[Shown]:
    """``publish_all`` with the publisher shown people (tokens), as built."""
    shown: list[Shown] = []
    previous: dict[tuple[FundId | None, int | None, int | None], bool] | None = None
    since = -1
    for run in range(runs):
        window = [e for e in entries if since < e.run <= run]
        cumulative = [e for e in entries if e.run <= run]
        planned = plan_snapshot(
            previous=previous,
            cumulative=people_breakdown(cumulative, tokens),
            window=people_breakdown(window, tokens),
            k=k,
        )
        if planned is None:
            continue
        for (fund, quarter, month), cents in planned.items():
            if cents is not None:
                index = None if fund is None else FUNDS.index(fund)
                shown.append(Shown(run, index, months_of(quarter, month), cents))
        previous = {key: cents is None for key, cents in planned.items()}
        since = run
    return shown


def isolated_people(
    entries: Sequence[Entry],
    shown: Sequence[Shown],
    k: int,
    cards: Sequence[int],
    staff: frozenset[int],
) -> frozenset[int] | None:
    """The oracle by person: a group of fewer than ``k`` people (not the church's own) that
    some combination of ``shown`` isolates, once the church's own giving is known."""
    as_people = [Entry(cards[e.giver], e.fund, e.month, e.run, e.cents) for e in entries]
    atoms = [a for a in atoms_of(as_people) if a[0] not in staff]  # staff atoms are known
    matrix = [vector(fig, atoms) for fig in shown]
    full = rank(matrix)
    people = sorted({a[0] for a in atoms})
    for group in itertools.combinations(people, min(k - 1, len(people))):
        keep = [i for i, a in enumerate(atoms) if a[0] not in group]
        if rank([[row[i] for i in keep] for row in matrix]) < full:
            return frozenset(group)
    return None


@st.composite
def people_worlds(
    draw: st.DrawFn,
) -> tuple[list[Entry], int, int, tuple[int, ...], frozenset[int]]:
    """A world as above, each of its 6 addresses paying with one of a few cards (so one
    person often gives under two or three addresses), and now and then one person who is the
    church's own (giving under their own address and perhaps invented ones, with their card)."""
    entries, runs, k = draw(worlds())
    people = draw(st.integers(1, len(GIVERS)))
    cards = tuple(draw(st.integers(0, people - 1)) for _ in GIVERS)
    # The church's own person is known to the program only by a gift under their own
    # address (address 0 here) with their card; one who never gives under it is the residual
    # below (test_the_residual_...), not a case the rule can meet.
    own_gift = any(e.giver == 0 for e in entries)
    staff = draw(st.sampled_from([frozenset(), frozenset(), frozenset({cards[0]})]))
    return entries, runs, k, cards, staff if own_gift else frozenset()


# R3 F5, the reviewer's case: an officer gives three small gifts under three invented
# addresses with their own card (addresses 0, 1, 2) and one real giver (address 3) gives in
# the same fund and month. Counted by address the cell came from four givers.
SOCKS = ([E(0, 0, 1, cents=500), E(1, 0, 1, cents=500), E(2, 0, 1, cents=500), E(3, 0, 1)],
         1, 3, (0, 0, 0, 3, 4, 5), frozenset())  # fmt: skip
# The same officer also gives under their own address, which is a church user's.
SOCKS_STAFF = ([*SOCKS[0], E(0, 0, 1, cents=900), E(4, 0, 1), E(5, 0, 1)], 1, 3,
               (0, 0, 0, 3, 4, 5), frozenset({0}))  # fmt: skip


@settings(
    max_examples=EXAMPLES,
    derandomize=True,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
)
@given(people_worlds())
@example(SOCKS)
@example(SOCKS_STAFF)
def test_no_combination_isolates_a_small_group_of_people(
    world: tuple[list[Entry], int, int, tuple[int, ...], frozenset[int]],
) -> None:
    entries, runs, k, cards, staff = world
    shown = publish_people(entries, runs, k, tokens_of(entries, cards, staff))
    assert isolated_people(entries, shown, k, cards, staff) is None


def test_counting_addresses_lets_the_sock_givers_through() -> None:
    """The oracle bites: counted by address (the old count) the reviewer's case shows the
    cell, and the officer's subtraction isolates the real giver; counted by people, it is
    hidden. With the officer's own address a church user's, their giving is not counted
    either: three others and the officer are shown only as three people."""
    entries, runs, k, cards, staff = SOCKS
    by_address = publish_all(entries, runs, k)
    assert by_address  # four "givers"
    assert isolated_people(entries, by_address, k, cards, frozenset({0})) == {3}
    assert publish_people(entries, runs, k, tokens_of(entries, cards, staff)) == []
    entries, runs, k, cards, staff = SOCKS_STAFF
    shown = publish_people(entries, runs, k, tokens_of(entries, cards, staff))
    assert isolated_people(entries, shown, k, cards, staff) is None
    assert tokens_of(entries, cards, staff)[GIVERS[1]] == STAFF  # joined by the card


def test_the_residual_an_officer_who_never_gives_under_their_own_address() -> None:
    """``threat-model.md`` T23, stated plainly: an officer who gives only under invented
    addresses (with their own card) is counted as one person, because nothing links that card
    to the officer. With two real givers in the cell, the three "people" reach k = 3 and the
    officer, knowing their own gift, has the other two's sum. Counting the card once (not
    three times, as before) is what the program can do; this test records what it cannot."""
    entries = [E(1, 0, 1, cents=500), E(4, 0, 1), E(5, 0, 1, cents=2_500)]
    cards, staff = (0, 0, 0, 0, 1, 2), frozenset({0})  # address 0 (theirs) never gave
    shown = publish_people(entries, 1, 3, tokens_of(entries, cards, staff))
    assert isolated_people(entries, shown, 3, cards, staff) == {1, 2}
