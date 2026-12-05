# SPDX-License-Identifier: AGPL-3.0-or-later
"""Small-group hiding on worked examples (PLAN 5.3: "A total is hidden when fewer than three
people gave to it in that period"; PLAN 6.7: "and cannot be worked out by subtracting one
total from another"). The property test over all trees is in
``tests/property/authz/test_authz_totals_properties.py``."""

from __future__ import annotations

import pytest

from giving.authz import Hidden, TotalsNode, protect_totals
from giving.authz.totals import MAX_NODES, region_lower_bound
from giving.core.errors import InvalidInput


def leaf(key: str, cents: int, givers: int) -> TotalsNode:
    return TotalsNode(key=key, amount_cents=cents, giver_count=givers)


def node(key: str, givers: int, *children: TotalsNode) -> TotalsNode:
    return TotalsNode(
        key=key,
        amount_cents=sum(c.amount_cents for c in children),
        giver_count=givers,
        children=children,
    )


def test_a_small_month_is_hidden_and_so_is_one_more_so_it_cannot_be_subtracted() -> None:
    year = node(
        "general",
        12,
        leaf("jan", 50_000, 9),
        leaf("feb", 40_000, 8),
        leaf("mar", 900_000, 1),  # one giver: hidden
        leaf("apr", 45_000, 5),
    )
    result = protect_totals(year, threshold=3)
    assert result.hidden["mar"] is Hidden.SMALL_GROUP
    # The year minus the three other months would be March, so the smallest of them goes too.
    assert result.hidden["apr"] is Hidden.COMPLEMENTARY
    assert result.amount("general") == 1_035_000
    assert result.amount("mar") is None
    assert result.amount("apr") is None
    assert result.amount("jan") == 50_000


def test_two_small_months_together_are_still_a_small_group() -> None:
    """Hiding two months of one giver each is not enough: the year minus the rest gives
    their sum, which is still two people's money."""
    year = node(
        "fund",
        12,
        leaf("jan", 100, 1),
        leaf("feb", 200, 1),
        leaf("mar", 300, 10),
    )
    result = protect_totals(year, threshold=3)
    assert set(result.hidden) == {"jan", "feb", "mar"}
    assert result.hidden["mar"] is Hidden.COMPLEMENTARY
    assert result.amount("fund") == 600


def test_parts_nobody_gave_to_do_not_force_anything_else_hidden() -> None:
    year = node("fund", 7, leaf("jan", 0, 0), leaf("feb", 500, 4), leaf("mar", 700, 3))
    result = protect_totals(year, threshold=3)
    assert result.hidden == {"jan": Hidden.SMALL_GROUP}
    assert result.shown == {"fund": 1200, "feb": 500, "mar": 700}


def test_a_whole_table_of_small_groups_shows_only_what_is_big_enough() -> None:
    church = node(
        "church",
        6,
        node("missions", 2, leaf("m-jan", 10, 1), leaf("m-feb", 20, 2)),
        node("general", 5, leaf("g-jan", 30, 3), leaf("g-feb", 40, 4)),
    )
    result = protect_totals(church, threshold=3)
    assert result.hidden["missions"] is Hidden.SMALL_GROUP
    # church minus general would be missions, so general goes; then church minus both of
    # general's months would be missions again, so one month goes too. What is left shown
    # cannot be combined into anything smaller than three givers.
    assert result.hidden["general"] is Hidden.COMPLEMENTARY
    assert result.hidden["g-jan"] is Hidden.COMPLEMENTARY
    assert result.shown == {"church": 100, "g-feb": 40}


def test_hiding_a_part_that_has_shown_parts_below_it_is_not_enough_on_its_own() -> None:
    """The steward-of-the-algorithm case: hiding ``b`` alone would leave ``root - a - b1 -
    b2`` equal to ``a``'s small group, because ``b``'s givers all sit in its shown parts."""
    root = node(
        "root",
        10,
        leaf("a", 5, 1),
        node("b", 9, leaf("b1", 10, 5), leaf("b2", 20, 4)),
    )
    result = protect_totals(root, threshold=3)
    assert result.hidden["a"] is Hidden.SMALL_GROUP
    assert result.hidden["b"] is Hidden.COMPLEMENTARY
    assert result.hidden["b2"] is Hidden.COMPLEMENTARY  # the smaller of b's parts
    assert result.shown == {"root": 35, "b1": 10}


def test_the_region_bound_never_counts_givers_who_sit_in_shown_parts() -> None:
    b = node("b", 9, leaf("b1", 10, 5), leaf("b2", 20, 4))
    root = node("root", 10, leaf("a", 5, 1), b)
    hidden = {"a": Hidden.SMALL_GROUP, "b": Hidden.COMPLEMENTARY}
    assert region_lower_bound(root, hidden) == 1  # 10 - 5 - 4, and b's own share is 0


def test_the_threshold_is_never_below_three() -> None:
    with pytest.raises(InvalidInput):
        protect_totals(leaf("x", 1, 1), threshold=2)
    with pytest.raises(InvalidInput):
        protect_totals(leaf("x", 1, 1), threshold=True)
    result = protect_totals(leaf("x", 1, 4), threshold=5)
    assert result.hidden == {"x": Hidden.SMALL_GROUP}


@pytest.mark.parametrize(
    "build",
    [
        lambda: TotalsNode(key="", amount_cents=0, giver_count=0),
        lambda: TotalsNode(key="x", amount_cents=1.5, giver_count=3),  # type: ignore[arg-type]
        lambda: TotalsNode(key="x", amount_cents=True, giver_count=3),
        lambda: TotalsNode(key="x", amount_cents=1, giver_count=2.0),  # type: ignore[arg-type]
        lambda: TotalsNode(key="x", amount_cents=1, giver_count=False),
        lambda: TotalsNode(key="x", amount_cents=0, giver_count=-1),
        lambda: TotalsNode(key="x", amount_cents=5, giver_count=0),
        lambda: TotalsNode(key="x", amount_cents=3, giver_count=3, children=(leaf("a", 1, 3),)),
        lambda: TotalsNode(key="x", amount_cents=1, giver_count=2, children=(leaf("a", 1, 3),)),
    ],
    ids=[
        "no-key",
        "float-cents",
        "bool-cents",
        "float-count",
        "bool-count",
        "negative-count",
        "money-without-givers",
        "parts-do-not-add-up",
        "fewer-givers-than-a-part",
    ],
)
def test_a_table_that_cannot_be_right_is_refused(build: object) -> None:
    with pytest.raises(InvalidInput):
        build()  # type: ignore[operator]


def test_keys_are_unique_and_tables_are_bounded() -> None:
    with pytest.raises(InvalidInput, match="own key"):
        protect_totals(node("x", 6, leaf("a", 1, 3), leaf("a", 1, 3)), threshold=3)
    wide = node("root", 3, *(leaf(f"l{i}", 0, 0) for i in range(MAX_NODES)), leaf("z", 1, 3))
    with pytest.raises(InvalidInput, match="too many"):
        protect_totals(wide, threshold=3)


def test_asking_for_a_key_that_is_not_in_the_table_is_an_error() -> None:
    result = protect_totals(leaf("x", 1, 4), threshold=3)
    with pytest.raises(InvalidInput):
        result.amount("y")
