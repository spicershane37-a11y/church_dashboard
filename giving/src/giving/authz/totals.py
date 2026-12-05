# SPDX-License-Identifier: AGPL-3.0-or-later
"""Small-group hiding that subtraction cannot undo (PLAN 5.3 and 6.7, BUILD.md P10).

A total from fewer than ``small_group_threshold`` givers (at least 3, decision D26) is
hidden. Hiding it is not enough on its own: if a fund's total for the year is shown and
eleven of its twelve months are shown, the twelfth month is the year minus the eleven.
This module decides, for a whole set of totals at once, which can be shown so that **no
sum, difference or other combination of the shown figures** gives the money of a group
smaller than the threshold.

**The shape it works on: one tree.** The figures form a tree (``TotalsNode``): each node's
money is exactly the sum of its children's (its children split it with no overlap), and
``giver_count`` is how many distinct givers are behind the node, exact or a lower bound
(never more than the truth), and 0 only when nobody is behind it at all. For example, the
church's year, split by fund, each fund split by month. A family of figures shaped like a
tree is called laminar; for such a family the combinations of shown figures are exactly the
combinations of their **regions**: a shown node minus its nearest shown descendants. The
regions do not overlap, so a combination gives away a small group only if some single region
does. The rule is therefore:

    every shown node's region has no givers, or at least ``threshold`` of them.

Counts give a safe lower bound on a region's givers: the node's count minus its nearest
shown descendants' counts, and the same for each hidden node inside the region, whichever
is largest (``region_lower_bound``). A node whose region is too small has its smallest
nearest shown descendant hidden as well (complementary hiding), and again until the region
is big enough. Hiding a node only ever makes one region larger and removes another, so
every other region stays as safe as it was, and the process ends: at worst a shown node has
no shown parts left, and then its region is the node itself, whose own group is big enough.

**Rules for callers (the integrator, I1):**

* Show a church's totals only from **one** protected tree per period family (this build:
  ``year -> fund -> month`` in the church's time zone; see ``docs/build-notes/authz-audit.md``).
  Any subset of one protected tree is safe; figures from two differently shaped trees over
  the same gifts are not, because together they are no longer a tree.
* A period whose figures can still change can be compared with itself later; that
  difference is not covered here (hand-back note, "what was not built").
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Final

from giving.contracts.authz import MIN_SMALL_GROUP_THRESHOLD
from giving.core.errors import InvalidInput

MAX_NODES: Final = 5000
"""A larger table is refused: it is never needed and would only cost time."""


class Hidden(StrEnum):
    """Why a figure is withheld."""

    SMALL_GROUP = "small_group"  # fewer givers than the threshold
    COMPLEMENTARY = "complementary"  # hidden so that a small group cannot be subtracted out


@dataclass(frozen=True, slots=True)
class TotalsNode:
    """One figure. ``key`` names it uniquely in the tree (for example ``fund:<id>:2026-03``);
    ``amount_cents`` may be negative (refunds after the gifts' period); ``giver_count`` is
    exact or a lower bound, and 0 only when no giver at all is behind the figure (then the
    figure is 0). A node with children is exactly their sum."""

    key: str
    amount_cents: int
    giver_count: int
    children: tuple[TotalsNode, ...] = ()

    def __post_init__(self) -> None:
        if not self.key:
            raise InvalidInput("a total needs a key")
        if isinstance(self.amount_cents, bool) or not isinstance(self.amount_cents, int):
            raise InvalidInput("a total is a whole number of cents")
        if isinstance(self.giver_count, bool) or not isinstance(self.giver_count, int):
            raise InvalidInput("a giver count is a whole number")
        if self.giver_count < 0:
            raise InvalidInput("a giver count cannot be negative")
        if self.giver_count == 0 and self.amount_cents != 0:
            raise InvalidInput("money with no giver behind it cannot be right")
        if self.children:
            if sum(c.amount_cents for c in self.children) != self.amount_cents:
                raise InvalidInput("a total must equal the sum of its parts")
            if max(c.giver_count for c in self.children) > self.giver_count:
                raise InvalidInput("a total cannot have fewer givers than one of its parts")

    def walk(self) -> Iterator[TotalsNode]:
        """This node and every node under it, parents first."""
        yield self
        for child in self.children:
            yield from child.walk()


@dataclass(frozen=True, slots=True)
class ProtectedTotals:
    """The answer: each key's amount if it may be shown, and why each hidden one is hidden."""

    shown: Mapping[str, int]
    hidden: Mapping[str, Hidden] = field(default_factory=dict)

    def amount(self, key: str) -> int | None:
        """The amount to show for ``key``, or ``None`` when it is withheld."""
        if key not in self.shown and key not in self.hidden:
            raise InvalidInput("no such total")
        return self.shown.get(key)


def _check_tree(root: TotalsNode) -> list[TotalsNode]:
    nodes = list(root.walk())
    if len(nodes) > MAX_NODES:
        raise InvalidInput("too many totals in one table")
    if len({n.key for n in nodes}) != len(nodes):
        raise InvalidInput("every total in a table needs its own key")
    return nodes


def _nearest_shown(node: TotalsNode, hidden: Mapping[str, Hidden]) -> Iterator[TotalsNode]:
    """The shown nodes under ``node`` with no shown node between them and ``node``."""
    for child in node.children:
        if child.key in hidden:
            yield from _nearest_shown(child, hidden)
        else:
            yield child


def _hidden_inside(node: TotalsNode, hidden: Mapping[str, Hidden]) -> Iterator[TotalsNode]:
    """The hidden nodes in ``node``'s region (under it, above its nearest shown nodes)."""
    for child in node.children:
        if child.key in hidden:
            yield child
            yield from _hidden_inside(child, hidden)


def region_lower_bound(node: TotalsNode, hidden: Mapping[str, Hidden]) -> int:
    """At least how many distinct givers are in ``node``'s region (module notes).

    A giver behind ``node`` who is behind none of its nearest shown parts gave to something
    in the region, so ``count(node) - sum(count(shown parts))`` is a lower bound. The same
    holds for each hidden part inside the region, measured against the shown parts under
    it. (The hidden part's own count alone is not a bound: its givers may all sit in shown
    parts below it.)"""

    def own_share(part: TotalsNode) -> int:
        return part.giver_count - sum(c.giver_count for c in _nearest_shown(part, hidden))

    bound = own_share(node)
    for part in _hidden_inside(node, hidden):
        bound = max(bound, own_share(part))
    return bound


def _region_is_safe(node: TotalsNode, hidden: Mapping[str, Hidden], threshold: int) -> bool:
    inside = list(_hidden_inside(node, hidden))
    if not inside:
        # Nothing hidden under a shown node: its region is empty (its shown parts cover it),
        # or it is a leaf, which is shown only with a big enough group of its own.
        return True
    if all(part.giver_count == 0 for part in inside):
        return True  # only parts nobody gave to: the region gives nothing away
    return region_lower_bound(node, hidden) >= threshold


def protect_totals(root: TotalsNode, *, threshold: int) -> ProtectedTotals:
    """Decide which figures of the tree under ``root`` may be shown (module docstring)."""
    if isinstance(threshold, bool) or threshold < MIN_SMALL_GROUP_THRESHOLD:
        raise InvalidInput("the small-group threshold is never below 3")
    nodes = _check_tree(root)
    hidden: dict[str, Hidden] = {
        n.key: Hidden.SMALL_GROUP for n in nodes if n.giver_count < threshold
    }
    changed = True
    while changed:
        changed = False
        for node in nodes:
            if node.key in hidden or _region_is_safe(node, hidden, threshold):
                continue
            parts = sorted(_nearest_shown(node, hidden), key=lambda n: (n.giver_count, n.key))
            hidden[parts[0].key] = Hidden.COMPLEMENTARY
            changed = True
    shown = {n.key: n.amount_cents for n in nodes if n.key not in hidden}
    return ProtectedTotals(shown=shown, hidden=hidden)
