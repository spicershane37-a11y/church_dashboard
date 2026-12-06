# SPDX-License-Identifier: AGPL-3.0-or-later
"""A second officer for widening who sees names (review F11), and a deposit's fund rows with
small funds merged (decision 13, review F2)."""

from __future__ import annotations

import uuid

import pytest

from giving.authz import SENSITIVE_ACTIONS, check_policy_change
from giving.authz.deposits import deposit_givers, fund_rows
from giving.contracts.authz import (
    Action,
    ChurchPolicy,
    DepositFundRow,
    Principal,
    PrincipalKind,
    Role,
    TotalsCadence,
)
from giving.contracts.provider import PayoutLineCategory
from giving.contracts.reconcile import DepositLine
from giving.core.errors import PermissionDenied
from giving.core.ids import FundId, GiverId, PayoutLineId, TenantId, UserId
from giving.core.money import SignedCents

CHURCH = TenantId(uuid.UUID(int=1))
OTHER_CHURCH = TenantId(uuid.UUID(int=2))


def officer(
    n: int, *, tenant: TenantId = CHURCH, stepped_up: bool = True, role: Role = Role.OFFICER
) -> Principal:
    return Principal(
        kind=PrincipalKind.USER,
        tenant_id=tenant,
        user_id=UserId(uuid.UUID(int=0x10 + n)),
        roles=frozenset({role}),
        stepped_up=stepped_up,
    )


# --- check_policy_change ------------------------------------------------------------------


FIVE = 5


@pytest.mark.parametrize(
    "new",
    [
        ChurchPolicy(
            widen={Role.LEADER: frozenset({Action.LOOK_UP_GIVER})}, small_group_threshold=FIVE
        ),
        ChurchPolicy(
            widen={Role.BOOKKEEPER: frozenset({Action.MANAGE_USERS})}, small_group_threshold=FIVE
        ),
        ChurchPolicy(
            widen={Role.STEWARD: frozenset({Action.EXPORT_CHURCH_DATA})},
            small_group_threshold=FIVE,
        ),
        # the reviewer's audit export shows giver ids
        ChurchPolicy(reviewer_enabled=True, small_group_threshold=FIVE),
        ChurchPolicy(small_group_threshold=3),
        # fix-round-2 C1: snapshots after each deposit instead of once a month
        ChurchPolicy(small_group_threshold=FIVE, totals_cadence=TotalsCadence.PER_DEPOSIT),
    ],
    ids=[
        "leader-look-up",
        "bookkeeper-roles",
        "steward-export",
        "reviewer-on",
        "threshold-down",
        "cadence-quickened",
    ],
)
def test_one_officer_alone_cannot_widen_who_sees_names_or_grants_roles(new: ChurchPolicy) -> None:
    old = ChurchPolicy(small_group_threshold=FIVE)
    with pytest.raises(PermissionDenied):
        check_policy_change(old, new, by=officer(1))
    for not_a_second in (
        None,
        officer(1),  # the same person
        officer(2, stepped_up=False),
        officer(2, tenant=OTHER_CHURCH),
        officer(2, role=Role.LEADER),
        Principal(kind=PrincipalKind.OPERATOR, tenant_id=CHURCH, label="ops"),
    ):
        with pytest.raises(PermissionDenied):
            check_policy_change(old, new, by=officer(1), second=not_a_second)
    change = check_policy_change(old, new, by=officer(1), second=officer(2))
    assert change.changed
    assert change.needs_second_officer


def test_a_change_that_widens_nothing_sensitive_needs_one_officer_and_is_reported() -> None:
    old = ChurchPolicy()
    new = ChurchPolicy(
        widen={Role.LEADER: frozenset({Action.VIEW_DEPOSITS})},
        narrow={Role.OFFICER: frozenset({Action.MANAGE_FUNDS})},
        small_group_threshold=4,
    )
    change = check_policy_change(old, new, by=officer(1))
    assert change.changed
    assert change.widened == frozenset()
    assert not change.threshold_lowered
    assert not check_policy_change(old, old, by=officer(1)).changed


def test_publishing_totals_less_often_needs_one_officer() -> None:
    often = ChurchPolicy(totals_cadence=TotalsCadence.PER_DEPOSIT)
    change = check_policy_change(often, ChurchPolicy(), by=officer(1))
    assert change.changed
    assert not change.cadence_quickened
    assert not change.needs_second_officer
    assert check_policy_change(
        ChurchPolicy(), often, by=officer(1), second=officer(2)
    ).cadence_quickened


def test_widening_a_role_that_already_holds_the_action_is_not_a_widening() -> None:
    old = ChurchPolicy(widen={Role.LEADER: frozenset({Action.LOOK_UP_GIVER})})
    new = ChurchPolicy(widen={Role.LEADER: frozenset({Action.LOOK_UP_GIVER, Action.VIEW_DEPOSITS})})
    assert check_policy_change(old, new, by=officer(1)).widened == frozenset()
    # A disabled reviewer holds nothing; turning it on widens it.
    on = check_policy_change(
        ChurchPolicy(), ChurchPolicy(reviewer_enabled=True), by=officer(1), second=officer(2)
    )
    assert on.widened == {(Role.REVIEWER, Action.EXPORT_AUDIT_LOG)}
    assert {Action.LOOK_UP_GIVER, Action.MANAGE_USERS} <= SENSITIVE_ACTIONS


# --- fund_rows ----------------------------------------------------------------------------

FUNDS = [FundId(uuid.UUID(int=0x100 + n)) for n in range(4)]
GIVERS = [GiverId(uuid.UUID(int=0x200 + n)) for n in range(10)]


def charge(fund: int, giver: int | None, cents: int = 1_000) -> DepositLine:
    return DepositLine(
        line_id=PayoutLineId(uuid.uuid4()),
        category=PayoutLineCategory.CHARGE,
        gross_cents=SignedCents(cents),
        fee_cents=SignedCents(30),
        net_cents=SignedCents(cents - 30),
        fund_id=FUNDS[fund],
        giver_id=None if giver is None else GIVERS[giver],
        acknowledged=False,
    )


def test_funds_from_enough_givers_are_shown_and_small_ones_merged() -> None:
    lines = [charge(0, g) for g in (0, 1, 2)] + [charge(1, g) for g in (3, 4, 5)]
    lines += [charge(2, 6), charge(3, 7), charge(3, 8)]
    assert fund_rows(lines, 3) == (
        DepositFundRow(FUNDS[0], SignedCents(3_000)),
        DepositFundRow(FUNDS[1], SignedCents(3_000)),
        DepositFundRow(None, SignedCents(3_000)),
    )


def test_a_small_other_row_takes_the_smallest_fund_with_it() -> None:
    lines = [charge(0, g) for g in (0, 1, 2, 3)] + [charge(1, g, 2_000) for g in (4, 5, 6)]
    lines += [charge(2, 7)]
    rows = fund_rows(lines, 3)
    # "other" from one giver would show that giver's gift; the smaller fund joins it.
    assert rows == (
        DepositFundRow(FUNDS[0], SignedCents(4_000)),
        DepositFundRow(None, SignedCents(7_000)),
    )
    # The church's own threshold: with 5, nothing is big enough; everything is "other".
    assert fund_rows(lines, 5) == (DepositFundRow(None, SignedCents(11_000)),)


def test_lines_with_no_giver_count_as_one_giver_between_them() -> None:
    lines = [charge(0, None), charge(0, None), charge(0, 1)]
    assert fund_rows(lines, 3) == (DepositFundRow(None, SignedCents(3_000)),)
    assert fund_rows([], 3) == ()


def test_a_deposits_givers_are_counted_once_each_and_unknown_ones_as_one() -> None:
    other = DepositLine(
        line_id=PayoutLineId(uuid.uuid4()), category=PayoutLineCategory.REFUND,
        gross_cents=SignedCents(-500), fee_cents=SignedCents(0), net_cents=SignedCents(-500),
        fund_id=None, giver_id=GIVERS[9], acknowledged=False,
    )  # fmt: skip
    assert deposit_givers([]) == 0
    assert deposit_givers([charge(0, 1), charge(1, 1), charge(2, 1)]) == 1
    assert deposit_givers([charge(0, None), charge(1, None), charge(0, 2)]) == 2
    assert deposit_givers([charge(0, 1), charge(0, 2), other]) == 2  # a refund is no giver


# --- plan_splits: what stays hidden in a whole window (rules 2 and 3) ----------------------


def test_a_deposit_is_hidden_when_the_rest_of_its_window_is_a_small_group() -> None:
    """The totals' quarter and year figures add a window's months: a deposit of month 1
    from three givers, shown, would leave the window's other entry (one giver, month 2, in a
    deposit not ready) as the year less the shown rows. Its own cell is fine; the whole
    window is not (follow-ups rule 2, over windows)."""
    from giving.authz.deposits import Entry, Payout, Split, plan_splits
    from giving.core.ids import PayoutId

    def entry(key: str, giver: int, month: int) -> Entry:
        return Entry(key, GIVERS[giver], FUNDS[0], (2026, 1, month), correction=False)

    first = [entry("a", 0, 1), entry("b", 1, 1), entry("c", 2, 1)]
    lone = entry("d", 3, 2)
    ready = Payout(PayoutId(uuid.UUID(int=1)), tuple(first), ready=True)
    waiting = Payout(PayoutId(uuid.UUID(int=2)), (lone,), ready=False)
    assert plan_splits([ready, waiting], [*first, lone], {}, 3) == {ready.payout_id: Split.HIDDEN}
    # With the lone entry in its own window, the same deposit is shown.
    apart = Entry("d", GIVERS[3], FUNDS[0], (2026, 2, 2), correction=False)
    alone = Payout(waiting.payout_id, (apart,), ready=False)
    assert plan_splits([ready, alone], [*first, apart], {}, 3) == {ready.payout_id: Split.SHOWN}
