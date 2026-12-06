# SPDX-License-Identifier: AGPL-3.0-or-later
"""P01's pure rules: addresses, names, labels, times, settings that must survive being
stored, the global switches failing closed, and when giving is off."""

from __future__ import annotations

import itertools
from datetime import UTC, datetime

import pytest
from hypothesis import given
from hypothesis import strategies as st

from giving.contracts.audit import canonical_json
from giving.contracts.authz import POLICY_FLOOR, Action, ChurchPolicy, Role
from giving.contracts.ledger import Cadence
from giving.contracts.reasons import SwitchReason
from giving.contracts.settings import ChurchProfile, Features, FeeRate, FeeRates, Limits
from giving.contracts.states import GlobalSwitch, TenantStatus
from giving.contracts.tenancy import Switches
from giving.core.errors import InvalidInput
from giving.core.money import BasisPoints, Cents
from giving.tenancy.rules import (
    CHURCH_STATUS_MOVES,
    BlockReason,
    block_reason,
    check_display_name,
    check_instant,
    check_label,
    check_slug,
    check_switch_reason,
    check_time_zone_here,
    checked_json,
    fee_rate_changes,
    known,
    policy_changes,
    switches_from_rows,
)
from tests.fixtures.factories import church_profile

# --- Addresses, names and labels -----------------------------------------------------------


@pytest.mark.parametrize("slug", ["a", "test-church-001", "0", "a" * 63, "a-b-c"])
def test_good_church_addresses(slug: str) -> None:
    assert check_slug(slug) == slug


@pytest.mark.parametrize(
    "slug",
    ["", "-a", "a-", "A", "a_b", "a b", "a" * 64, "test-church\n", "\ntest", "é", "a/b", "a.b"],
)
def test_bad_church_addresses_are_refused(slug: str) -> None:
    with pytest.raises(InvalidInput):
        check_slug(slug)


@pytest.mark.parametrize("name", ["Test Church 001", "T", "x" * 200, "Église de Test"])
def test_good_church_names(name: str) -> None:
    assert check_display_name(name) == name


@pytest.mark.parametrize(
    "name",
    ["", " Test Church", "Test Church ", "x" * 201, "Test\x00Church", "Test​Church",
     "Test\nChurch", "Test‮Church"],
)  # fmt: skip
def test_bad_church_names_are_refused(name: str) -> None:
    with pytest.raises(InvalidInput):
        check_display_name(name)


@pytest.mark.parametrize("label", ["operator", "ops.cli", "a", "scheduler-2", "a" * 64])
def test_good_labels(label: str) -> None:
    assert check_label(label) == label


@pytest.mark.parametrize(
    "label", ["", "Operator", "1ops", "Test Giver 001", "giver001@example.test", "ops\n", "a" * 65]
)
def test_labels_that_could_be_a_name_are_refused(label: str) -> None:
    with pytest.raises(InvalidInput):
        check_label(label)


def test_a_time_must_be_aware() -> None:
    aware = datetime(2026, 12, 1, tzinfo=UTC)
    assert check_instant(aware) is aware
    with pytest.raises(InvalidInput):
        check_instant(datetime(2026, 12, 1))  # noqa: DTZ001 - the naive time being refused


def test_a_time_zone_must_be_known_here() -> None:
    assert check_time_zone_here("America/Chicago") == "America/Chicago"
    with pytest.raises(InvalidInput):
        check_time_zone_here("Not/AZone")


# --- Settings survive being stored -----------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        ChurchProfile(),
        church_profile(1),
        ChurchPolicy(),
        ChurchPolicy(
            widen={Role.LEADER: frozenset({Action.VIEW_DEPOSITS})},
            narrow={Role.OFFICER: frozenset({Action.VIEW_AUDIT_LOG})},
            reviewer_enabled=True,
            small_group_threshold=5,
            signoffs_required=2,
        ),
        Features(),
        Features(recurring=False, cadences=frozenset(), bank=False, cover_fee=False),
        Features(cadences=frozenset({Cadence.MONTHLY})),
        FeeRates(),
        FeeRates(
            card=FeeRate(BasisPoints(220), Cents(30)), bank=FeeRate(BasisPoints(80), Cents(0))
        ),
        Limits(),
        Limits(Cents(1), Cents(1), Cents(1)),
    ],
)
def test_a_valid_setting_is_stored_as_its_own_json(
    value: ChurchProfile | ChurchPolicy | Features | FeeRates | Limits,
) -> None:
    assert checked_json(value) == value.to_json()


def test_a_policy_changed_in_place_to_widen_the_giver_is_refused() -> None:
    policy = ChurchPolicy()
    with pytest.raises(TypeError):  # the contract's tables are read-only (contract-gaps 56)
        policy.widen[Role.GIVER] = frozenset({Action.VIEW_TOTALS})  # type: ignore[index]
    object.__setattr__(policy, "widen", {Role.GIVER: frozenset({Action.VIEW_TOTALS})})
    with pytest.raises(InvalidInput, match="giver role"):
        checked_json(policy)


def test_a_policy_forced_below_the_small_group_floor_is_refused() -> None:
    policy = ChurchPolicy()
    object.__setattr__(policy, "small_group_threshold", 2)
    with pytest.raises(InvalidInput, match="small_group_threshold"):
        checked_json(policy)


def test_features_forced_to_offer_no_method_are_refused() -> None:
    features = Features()
    object.__setattr__(features, "card", False)
    object.__setattr__(features, "bank", False)
    with pytest.raises(InvalidInput, match="card and bank"):
        checked_json(features)


def test_limits_forced_out_of_order_are_refused() -> None:
    limits = Limits()
    object.__setattr__(limits, "min_gift_cents", Cents(2_000_000))
    with pytest.raises(InvalidInput, match="limits"):
        checked_json(limits)


def test_a_setting_that_reads_back_different_is_refused() -> None:
    profile = ChurchProfile(address_lines=["1 Test Street"])  # type: ignore[arg-type]
    with pytest.raises(InvalidInput, match="does not survive"):
        checked_json(profile)


def test_a_policy_forced_to_lock_officers_out_is_refused() -> None:
    """Decision 18 (review T4): the contract refuses it, and so does storing it."""
    for action in POLICY_FLOOR:
        with pytest.raises(InvalidInput, match="officers"):
            ChurchPolicy(narrow={Role.OFFICER: frozenset({action})})
        policy = ChurchPolicy()
        object.__setattr__(policy, "narrow", {Role.OFFICER: frozenset({action})})
        with pytest.raises(InvalidInput, match="officers"):
            checked_json(policy)


@pytest.mark.parametrize(
    "rate",
    [
        {"card": FeeRate(BasisPoints(501), Cents(30))},
        {"card": FeeRate(BasisPoints(290), Cents(101))},
        {"bank": FeeRate(BasisPoints(201), Cents(0))},
        {"bank": FeeRate(BasisPoints(80), Cents(0), Cents(1_001))},
    ],
)
def test_fee_rates_forced_above_the_limits_are_refused(rate: dict[str, FeeRate]) -> None:
    """Decision 10 (review T3)."""
    with pytest.raises(InvalidInput, match="refused"):
        FeeRates(**rate)
    rates = FeeRates()
    for name, value in rate.items():
        object.__setattr__(rates, name, value)
    with pytest.raises(InvalidInput, match="refused"):
        checked_json(rates)


def test_a_stored_policy_must_have_exactly_its_keys() -> None:
    """Strict since contract-gaps 56, in the contract itself; P01 reads only through it."""
    good = ChurchPolicy().to_json()
    with pytest.raises(InvalidInput, match="keys"):
        ChurchPolicy.from_json({**good, "small_group_floor": 1})


# --- What a settings change did, as codes (review T8) -------------------------------------


def test_a_policy_change_is_listed_action_by_action() -> None:
    before = ChurchPolicy(
        widen={Role.REVIEWER: frozenset({Action.VIEW_TOTALS})},
        narrow={Role.LEADER: frozenset({Action.VIEW_TOTALS, Action.VIEW_DEPOSITS})},
    )
    after = ChurchPolicy(
        widen={Role.LEADER: frozenset({Action.VIEW_DEPOSITS, Action.LOOK_UP_GIVER})},
        narrow={Role.LEADER: frozenset({Action.VIEW_DEPOSITS})},
        reviewer_enabled=True,
        small_group_threshold=5,
        signoffs_required=2,
    )
    assert policy_changes(before, after) == [
        "policy.widen.leader+look_up_giver",
        "policy.widen.leader+view_deposits",
        "policy.widen.reviewer-view_totals",
        "policy.narrow.leader-view_totals",
        "policy.reviewer_enabled:false>true",
        "policy.small_group_threshold:3>5",
        "policy.signoffs_required:1>2",
    ]
    assert policy_changes(after, after) == []
    assert policy_changes(ChurchPolicy(), ChurchPolicy()) == []


def test_a_fee_rate_change_is_listed_in_basis_points_and_cents() -> None:
    after = FeeRates(
        card=FeeRate(BasisPoints(220), Cents(30)),
        bank=FeeRate(BasisPoints(80), Cents(0), None),
    )
    assert fee_rate_changes(FeeRates(), after) == [
        "fee_rates.card.pct_bp:290>220",
        "fee_rates.bank.cap_cents:500>none",
    ]
    assert fee_rate_changes(after, FeeRates()) == [
        "fee_rates.card.pct_bp:220>290",
        "fee_rates.bank.cap_cents:none>500",
    ]
    assert fee_rate_changes(after, after) == []


def test_the_change_codes_are_audit_data() -> None:
    """Every code passes ``canonical_json`` (no spaces, no ``@``; decision D27)."""
    widest = ChurchPolicy(
        widen={role: frozenset(Action) - frozenset(POLICY_FLOOR) for role in Role
               if role is not Role.GIVER},
    )  # fmt: skip
    codes = policy_changes(ChurchPolicy(), widest)
    assert codes
    canonical_json({"changed": codes})


# --- Values from outside become members or InvalidInput (review T10) ------------------------


def test_an_unknown_value_is_invalid_input() -> None:
    assert known(TenantStatus, "active", "status") is TenantStatus.ACTIVE
    assert known(SwitchReason, SwitchReason.TEST, "reason") is SwitchReason.TEST
    with pytest.raises(InvalidInput, match="unknown status"):
        known(TenantStatus, "deleted", "status")


# --- Switches and the gate -------------------------------------------------------------------


def test_the_global_switches_fail_closed_when_a_row_is_missing() -> None:
    assert switches_from_rows([]) == Switches(
        all_giving_off=True, recurring_runs_off=True, outgoing_mail_off=True
    )
    mail_on = ("outgoing_mail", False)
    assert switches_from_rows([("all_giving", False), mail_on]) == Switches(False, True)
    assert switches_from_rows([("recurring_runs", False), mail_on]) == Switches(True, False)
    rows = [("all_giving", False), ("recurring_runs", False), ("something_else", True), mail_on]
    assert switches_from_rows(rows) == Switches(False, False)
    assert switches_from_rows(
        [("all_giving", True), ("recurring_runs", False), mail_on]
    ) == Switches(True, False)
    # Migration 0004's mail switch fails closed like the others.
    both_on = [("all_giving", False), ("recurring_runs", False)]
    assert switches_from_rows(both_on) == Switches(False, False, outgoing_mail_off=True)
    assert switches_from_rows([*both_on, ("outgoing_mail", True)]).is_off(
        GlobalSwitch.OUTGOING_MAIL
    )


def _expected(
    all_off: bool, runs_off: bool, status: TenantStatus, enabled: bool, paused: bool, rec: bool
) -> BlockReason | None:
    if all_off:
        return BlockReason.ALL_GIVING_OFF
    if status is not TenantStatus.ACTIVE:
        return BlockReason.CHURCH_NOT_ACTIVE
    if not enabled:
        return BlockReason.CHURCH_GIVING_OFF
    if rec and runs_off:
        return BlockReason.RECURRING_RUNS_OFF
    if rec and paused:
        return BlockReason.RECURRING_PAUSED
    return None


BOOLS = (False, True)


@pytest.mark.parametrize(
    ("all_off", "runs_off", "status", "enabled", "paused", "rec"),
    list(itertools.product(BOOLS, BOOLS, list(TenantStatus), BOOLS, BOOLS, BOOLS)),
)
def test_giving_goes_ahead_only_when_every_switch_allows_it(
    all_off: bool, runs_off: bool, status: TenantStatus, enabled: bool, paused: bool, rec: bool
) -> None:
    got = block_reason(
        Switches(all_off, runs_off),
        status,
        giving_enabled=enabled,
        recurring_paused=paused,
        recurring=rec,
    )
    assert got == _expected(all_off, runs_off, status, enabled, paused, rec)
    allowed = (
        not all_off
        and status is TenantStatus.ACTIVE
        and enabled
        and not (rec and (runs_off or paused))
    )
    assert (got is None) == allowed


def test_one_time_giving_ignores_the_recurring_switches() -> None:
    got = block_reason(
        Switches(False, True),
        TenantStatus.ACTIVE,
        giving_enabled=True,
        recurring_paused=True,
        recurring=False,
    )
    assert got is None


def test_resolved_is_never_a_reason_to_switch_off() -> None:
    with pytest.raises(InvalidInput):
        check_switch_reason(off=True, reason=SwitchReason.RESOLVED)
    assert check_switch_reason(off=False, reason=SwitchReason.RESOLVED) is SwitchReason.RESOLVED
    for reason in set(SwitchReason) - {SwitchReason.RESOLVED}:
        assert check_switch_reason(off=True, reason=reason) is reason


def test_a_church_moves_itself_only_between_pending_and_active() -> None:
    assert {
        (TenantStatus.PENDING, TenantStatus.ACTIVE),
        (TenantStatus.ACTIVE, TenantStatus.PENDING),
    } == CHURCH_STATUS_MOVES
    assert all(TenantStatus.SUSPENDED not in move for move in CHURCH_STATUS_MOVES)
    assert all(TenantStatus.CLOSED not in move for move in CHURCH_STATUS_MOVES)


# --- Over wide inputs ------------------------------------------------------------------------


@given(st.text(max_size=80))
def test_an_address_is_accepted_exactly_when_it_matches_the_whole_pattern(text: str) -> None:
    ok = (
        1 <= len(text) <= 63
        and all(ch in "abcdefghijklmnopqrstuvwxyz0123456789-" for ch in text)
        and not text.startswith("-")
        and not text.endswith("-")
    )
    if ok:
        assert check_slug(text) == text
    else:
        with pytest.raises(InvalidInput):
            check_slug(text)


@given(
    st.integers(min_value=-5, max_value=110_000_000),
    st.integers(min_value=-5, max_value=110_000_000),
    st.integers(min_value=-5, max_value=110_000_000),
)
def test_limits_are_stored_only_when_valid(low: int, high: int, ceiling: int) -> None:
    valid = 0 < low <= high <= 100_000_000 and 0 < ceiling <= 100_000_000
    try:
        limits = Limits(Cents(low), Cents(high), Cents(ceiling))
    except InvalidInput:
        assert not valid
        return
    assert valid
    assert checked_json(limits) == limits.to_json()


@given(st.integers(min_value=-10, max_value=200), st.integers(min_value=-2, max_value=10))
def test_no_policy_below_the_floor_is_ever_stored(threshold: int, signoffs: int) -> None:
    policy = ChurchPolicy()
    object.__setattr__(policy, "small_group_threshold", threshold)
    object.__setattr__(policy, "signoffs_required", signoffs)
    if 3 <= threshold <= 100 and 1 <= signoffs <= 5:
        assert checked_json(policy)["small_group_threshold"] == threshold
    else:
        with pytest.raises(InvalidInput):
            checked_json(policy)
