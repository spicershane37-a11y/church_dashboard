# SPDX-License-Identifier: AGPL-3.0-or-later
"""The snapshot plan on worked examples (decision 12, ADR 0035; PLAN 5.3: "A total is hidden
when fewer than three people gave to it in that period", PLAN 6.7: "and cannot be worked out
by subtracting one total from another"). The property test over generated worlds is in
``tests/property/authz/test_authz_totals_properties.py``."""

from __future__ import annotations

import uuid

from giving.authz.totals import ROOT, plan_snapshot
from giving.contracts.authz import BreakdownCell
from giving.core.ids import FundId, GiverId
from giving.core.money import SignedCents

G = [GiverId(uuid.UUID(int=n + 1)) for n in range(8)]
BUILDING = FundId(uuid.UUID(int=0x100))
MISSIONS = FundId(uuid.UUID(int=0x200))


def cell(fund: FundId, month: int, *givers: int, cents: int = 1_000) -> BreakdownCell:
    return BreakdownCell(
        fund_id=fund,
        month=month,
        net_cents=SignedCents(cents * len(givers)),
        giver_ids=frozenset(G[g] for g in givers),
    )


def month(fund: FundId, m: int) -> tuple[FundId, int, int]:
    return (fund, (m - 1) // 3 + 1, m)


def test_nothing_is_published_until_enough_people_have_given() -> None:
    few = [cell(BUILDING, 1, 0, 1)]
    assert plan_snapshot(previous=None, cumulative=few, window=few, k=3) is None
    enough = [cell(BUILDING, 1, 0, 1, 2)]
    plan = plan_snapshot(previous=None, cumulative=enough, window=enough, k=3)
    assert plan is not None
    assert plan[ROOT] == 3_000
    assert plan[month(BUILDING, 1)] == 3_000
    assert plan[month(BUILDING, 2)] == 0  # nobody: shown as nothing


def test_the_churchs_raised_threshold_is_the_one_used() -> None:
    """Review F15 (removal M12): a group of four is hidden when the church asks for five."""
    four = [cell(BUILDING, 1, 0, 1, 2, 3), cell(BUILDING, 2, 4, 5, 6, 7)]
    assert plan_snapshot(previous=None, cumulative=four, window=four, k=3) is not None
    plan = plan_snapshot(previous=None, cumulative=four, window=four, k=5)
    assert plan is not None
    assert plan[month(BUILDING, 1)] is None
    assert plan[month(BUILDING, 2)] is None
    assert plan[ROOT] == 8_000
    four_only = [cell(BUILDING, 1, 0, 1, 2, 3)]
    assert plan_snapshot(previous=None, cumulative=four_only, window=four_only, k=5) is None


def test_a_small_month_is_hidden_and_so_is_one_more_so_it_cannot_be_subtracted() -> None:
    cells = [cell(BUILDING, 1, 0, 1, 2), cell(BUILDING, 2, 3, 4, 5), cell(BUILDING, 3, 6)]
    plan = plan_snapshot(previous=None, cumulative=cells, window=cells, k=3)
    assert plan is not None
    assert plan[month(BUILDING, 3)] is None  # one giver
    # the quarter minus the two shown months would be March: one more month goes too
    assert [plan[month(BUILDING, m)] for m in (1, 2)].count(None) == 1
    assert plan[(BUILDING, 1, None)] == 7_000


def test_a_fund_from_one_giver_takes_another_fund_with_it() -> None:
    """Review F3's case: the year minus the shown fund would be the one giver's fund."""
    cells = [
        cell(BUILDING, 1, 0, 1, 2),
        cell(BUILDING, 2, 3, 4, 5),
        cell(MISSIONS, 1, 0),
    ]
    plan = plan_snapshot(previous=None, cumulative=cells, window=cells, k=3)
    assert plan is not None
    assert plan[(MISSIONS, None, None)] is None
    assert plan[(BUILDING, None, None)] is None
    assert plan[ROOT] == 7_000


def test_a_cell_changed_by_too_few_since_the_last_snapshot_is_hidden_for_good() -> None:
    first = [cell(BUILDING, 1, 0, 1, 2), cell(MISSIONS, 1, 3, 4, 5)]
    one = plan_snapshot(previous=None, cumulative=first, window=first, k=3)
    assert one is not None
    assert one[month(BUILDING, 1)] == 3_000
    previous = {key: value is None for key, value in one.items()}
    # Three new givers, but only one of them in the building fund's January.
    window = [cell(BUILDING, 1, 6), cell(MISSIONS, 2, 5, 7), cell(MISSIONS, 1, 7)]
    cumulative = [
        cell(BUILDING, 1, 0, 1, 2, 6),
        cell(MISSIONS, 1, 3, 4, 5, 7),
        cell(MISSIONS, 2, 5, 7),
    ]
    two = plan_snapshot(previous=previous, cumulative=cumulative, window=window, k=3)
    assert two is not None
    assert two[month(BUILDING, 1)] is None  # changed by one giver
    assert two[(BUILDING, None, None)] is None
    assert two[ROOT] is not None
    # Next time, even with many givers, it stays hidden for the rest of the year (rule 3).
    previous = {key: value is None for key, value in two.items()}
    busy = [cell(BUILDING, 1, 0, 1, 2), cell(MISSIONS, 1, 0, 1, 2)]
    three = plan_snapshot(previous=previous, cumulative=cumulative + busy, window=busy, k=3)
    assert three is not None
    assert three[month(BUILDING, 1)] is None


def test_a_new_fund_starts_shown_when_its_first_window_is_big_enough() -> None:
    first = [cell(BUILDING, 1, 0, 1, 2)]
    one = plan_snapshot(previous=None, cumulative=first, window=first, k=3)
    assert one is not None
    previous = {key: value is None for key, value in one.items()}
    window = [cell(MISSIONS, 2, 3, 4, 5)]
    two = plan_snapshot(previous=previous, cumulative=first + window, window=window, k=3)
    assert two is not None
    assert two[month(MISSIONS, 2)] == 3_000
    assert two[month(BUILDING, 1)] == 3_000  # unchanged: safe
    assert two[ROOT] == 6_000
