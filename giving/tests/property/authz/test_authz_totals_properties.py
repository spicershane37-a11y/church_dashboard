# SPDX-License-Identifier: AGPL-3.0-or-later
"""No combination of shown totals reveals a group smaller than the threshold (BUILD.md P10:
"a property test that no combination of totals queries reveals a group smaller than the
threshold").

The oracle is independent of ``authz.totals``: it knows the real givers behind every
smallest cell (a leaf of the tree) and treats each giver's money in each cell as its own
unknown. An attacker holding every shown figure can compute exactly the linear combinations
of them, the vector space V spanned by the shown figures over the cells. A combination
gives away a small group G (1 to threshold-1 givers) when some vector of V is not zero on a
cell with givers, and is zero outside the cells whose givers all belong to G: then it is a
sum of G's money only. The oracle checks every such G with exact rational arithmetic.

The trees are random: depth up to 3, up to 4 parts per figure, givers drawn from a small
pool so that groups overlap, counts exact or lowered (a lower bound is allowed), threshold
3 to 4. Several queries over one tree are covered at once: everything shown, whichever
screen shows it, is in V.
"""

from __future__ import annotations

import itertools
from fractions import Fraction

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from giving.authz import TotalsNode, protect_totals

POOL = 6  # givers 0..5


@st.composite
def shapes(draw: st.DrawFn, depth: int = 0) -> object:
    """A tree shape: a leaf is a frozenset of givers; an inner node a tuple of shapes."""
    if depth >= 3 or (draw(st.booleans()) and depth > 0):
        return draw(st.frozensets(st.integers(0, POOL - 1), max_size=4))
    return tuple(draw(st.lists(shapes(depth + 1), min_size=1, max_size=4)))


def givers_of(shape: object) -> frozenset[int]:
    if isinstance(shape, frozenset):
        return shape
    assert isinstance(shape, tuple)
    return frozenset().union(*(givers_of(s) for s in shape))


def build(
    shape: object, key: str, lower: st.DrawFn, leaves: dict[str, frozenset[int]]
) -> TotalsNode:
    """The tree for ``shape``; leaf amounts are 100 cents per giver plus the giver number
    (any amounts would do: the oracle ignores them)."""
    if isinstance(shape, frozenset):
        leaves[key] = shape
        cents = sum(100 + g for g in shape)
        return TotalsNode(key=key, amount_cents=cents, giver_count=len(shape))
    assert isinstance(shape, tuple)
    children = tuple(build(s, f"{key}.{i}", lower, leaves) for i, s in enumerate(shape))
    exact = len(givers_of(shape))
    floor = max(c.giver_count for c in children)
    count = exact if exact == 0 else lower(st.integers(max(1, floor), exact))
    return TotalsNode(
        key=key,
        amount_cents=sum(c.amount_cents for c in children),
        giver_count=count,
        children=children,
    )


def cells_under(node: TotalsNode) -> list[str]:
    if not node.children:
        return [node.key]
    return [k for c in node.children for k in cells_under(c)]


def null_space(rows: list[list[Fraction]], width: int) -> list[list[Fraction]]:
    """A basis of {y : y . row_j = 0 for each column j of ``rows``}: the y with y M = 0,
    where M has ``len(rows)`` rows; ``rows`` here are the columns we need zero."""
    # Solve A y = 0 with A = rows (each a constraint over the ``width`` unknowns).
    a = [r[:] for r in rows]
    pivots: list[int] = []
    r = 0
    for col in range(width):
        pivot = next((i for i in range(r, len(a)) if a[i][col] != 0), None)
        if pivot is None:
            continue
        a[r], a[pivot] = a[pivot], a[r]
        lead = a[r][col]
        a[r] = [x / lead for x in a[r]]
        for i in range(len(a)):
            if i != r and a[i][col] != 0:
                factor = a[i][col]
                a[i] = [x - factor * y for x, y in zip(a[i], a[r], strict=True)]
        pivots.append(col)
        r += 1
    free = [c for c in range(width) if c not in pivots]
    basis = []
    for f in free:
        y = [Fraction(0)] * width
        y[f] = Fraction(1)
        for i, p in enumerate(pivots):
            y[p] = -a[i][f]
        basis.append(y)
    return basis


def leaks(
    shown: list[TotalsNode], leaves: dict[str, frozenset[int]], threshold: int
) -> frozenset[int] | None:
    """A small group of givers whose money some combination of ``shown`` reveals, or None."""
    cells = sorted(leaves)
    m = [[Fraction(int(c in set(cells_under(n)))) for c in cells] for n in shown]
    for size in range(1, threshold):
        for group in itertools.combinations(range(POOL), size):
            inside = [j for j, c in enumerate(cells) if leaves[c] <= set(group)]
            outside = [j for j in range(len(cells)) if j not in inside]
            # y over the shown figures with (y M)_j = 0 for every cell outside the group.
            constraints = [[m[i][j] for i in range(len(shown))] for j in outside]
            for y in null_space(constraints, len(shown)):
                v = [sum(y[i] * m[i][j] for i in range(len(shown))) for j in range(len(cells))]
                if any(v[j] != 0 and leaves[cells[j]] for j in inside):
                    return frozenset(group)
    return None


@settings(max_examples=500, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(shape=shapes(), threshold=st.integers(3, 4), data=st.data())
def test_no_combination_of_shown_totals_reveals_a_small_group(
    shape: object, threshold: int, data: st.DataObject
) -> None:
    leaves: dict[str, frozenset[int]] = {}
    root = build(shape, "r", data.draw, leaves)
    result = protect_totals(root, threshold=threshold)
    shown = [n for n in root.walk() if n.key in result.shown]
    assert leaks(shown, leaves, threshold) is None
    # Everything shown has a big enough group of its own (the primary rule).
    assert all(n.giver_count >= threshold for n in shown)


def test_the_oracle_catches_subtraction() -> None:
    """The oracle itself is checked: showing a year and all but one of its months reveals
    the remaining month's single giver."""
    leaves: dict[str, frozenset[int]] = {}
    root = build((frozenset({0, 1, 2}), frozenset({3})), "r", lambda s: 4, leaves)
    shown = [root, root.children[0]]
    assert leaks(shown, leaves, 3) == frozenset({3})
    assert leaks([root], leaves, 3) is None
