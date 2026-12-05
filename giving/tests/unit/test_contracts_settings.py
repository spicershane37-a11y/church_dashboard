# SPDX-License-Identifier: AGPL-3.0-or-later
"""The typed church settings and the one rule for choosing a fee rate (decision D26)."""

from __future__ import annotations

import json

import pytest

from giving.contracts.ledger import Cadence
from giving.contracts.provider import Funding, MethodKind
from giving.contracts.settings import (
    STANDARD_BANK_RATE,
    STANDARD_CARD_RATE,
    ChurchProfile,
    Features,
    FeeRate,
    FeeRates,
    Limits,
    RateCheck,
    fee_cover_cents,
    fee_rate_for,
)
from giving.contracts.states import RateState
from giving.core.errors import InvalidInput
from giving.core.money import BasisPoints, Cents

NONPROFIT = FeeRate(BasisPoints(220), Cents(30))


@pytest.mark.parametrize("state", list(RateState))
@pytest.mark.parametrize("funding", [None, *Funding])
def test_the_nonprofit_card_rate_is_used_only_once_verified(
    state: RateState, funding: Funding | None
) -> None:
    entered = None if state in {RateState.NOT_APPLIED, RateState.APPLIED} else NONPROFIT
    check = RateCheck(state, entered)
    card = fee_rate_for(MethodKind.CARD, funding, FeeRates(), check)
    assert card == (NONPROFIT if state is RateState.VERIFIED else STANDARD_CARD_RATE)
    assert fee_rate_for(MethodKind.BANK, funding, FeeRates(), check) == STANDARD_BANK_RATE


def test_a_rate_check_carries_an_entered_rate_exactly_in_the_approved_states() -> None:
    with pytest.raises(InvalidInput):
        RateCheck(RateState.VERIFIED)
    with pytest.raises(InvalidInput):
        RateCheck(RateState.APPLIED, NONPROFIT)


def test_covering_the_fee_on_100_dollars_matches_plan_4_3() -> None:
    assert fee_cover_cents(Cents(10_000), STANDARD_BANK_RATE) == 81
    assert fee_cover_cents(Cents(10_000), STANDARD_CARD_RATE) == 330
    capped = fee_cover_cents(Cents(1_000_000), STANDARD_BANK_RATE)
    assert capped == 500


def test_every_settings_object_round_trips_through_plain_json() -> None:
    values = [
        FeeRates(card=NONPROFIT, bank=STANDARD_BANK_RATE),
        Features(bank=False, cadences=frozenset({Cadence.MONTHLY})),
        ChurchProfile(
            legal_name="Test Church 001 Inc.",
            address_lines=("1 Test Street", "Testville, TS 00000"),
            phone="+1 (555) 010-0001",
            contact_email="giving@example.test",
            tax_id="00-0000001",
            website="https://example.test",
            display_name="Test Church",
        ),
        Limits(Cents(100), Cents(200), Cents(300)),
    ]
    for value in values:
        data = json.loads(json.dumps(value.to_json()))
        assert data["version"] == 1
        assert type(value).from_json(data) == value
    assert Features().method_kinds() == (MethodKind.BANK, MethodKind.CARD)
    assert Features(bank=False).method_kinds() == (MethodKind.CARD,)


def test_a_profile_is_complete_only_with_what_a_receipt_needs() -> None:
    assert not ChurchProfile().is_complete()
    full = ChurchProfile(
        legal_name="Test Church 001",
        address_lines=("1 Test Street",),
        phone="555-0100",
        contact_email="office@example.test",
    )
    assert full.is_complete()


@pytest.mark.parametrize(
    "fields",
    [
        {"legal_name": " "},
        {"address_lines": ("a", "b", "c", "d", "e")},
        {"address_lines": ("",)},
        {"phone": "call me"},
        {"contact_email": "Test Giver 001"},
        {"tax_id": "123456789"},
        {"website": "http://example.test"},
        {"display_name": "  "},
        {"display_name": "x" * 201},
    ],
)
def test_bad_profiles_are_refused(fields: dict[str, object]) -> None:
    with pytest.raises(InvalidInput):
        ChurchProfile(**fields)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "fields",
    [
        {"min_gift_cents": 0},
        {"min_gift_cents": 600, "max_gift_cents": 500},
        {"max_gift_cents": 100_000_001},
        {"daily_run_ceiling_cents": 0},
        {"daily_run_ceiling_cents": 100_000_001},
        {"min_gift_cents": True},
    ],
)
def test_impossible_limits_are_refused(fields: dict[str, object]) -> None:
    with pytest.raises(InvalidInput):
        Limits(**fields)  # type: ignore[arg-type]


def test_limits_bound_the_gift_amount() -> None:
    limits = Limits()
    assert limits.allows(Cents(500))
    assert limits.allows(Cents(1_000_000))
    assert not limits.allows(Cents(499))
    assert not limits.allows(Cents(1_000_001))


@pytest.mark.parametrize(
    "fields",
    [{"card": False, "bank": False}, {"recurring": True, "cadences": frozenset()}],
)
def test_impossible_features_are_refused(fields: dict[str, object]) -> None:
    with pytest.raises(InvalidInput):
        Features(**fields)  # type: ignore[arg-type]


def test_features_without_recurring_need_no_cadence() -> None:
    assert Features(recurring=False, cadences=frozenset()).cadences == frozenset()


@pytest.mark.parametrize(
    ("cls", "data"),
    [
        (FeeRates, {}),
        (FeeRates, {"version": 2, "card": {}, "bank": {}}),
        (FeeRates, {**FeeRates().to_json(), "extra": 1}),
        (FeeRates, {**FeeRates().to_json(), "card": {"pct_bp": 290}}),
        (FeeRates, {**FeeRates().to_json(), "card": [1, 2, 3]}),
        (
            FeeRates,
            {**FeeRates().to_json(), "bank": {"pct_bp": 80, "fixed_cents": 0, "cap_cents": "5"}},
        ),
        (
            FeeRates,
            {**FeeRates().to_json(), "card": {"pct_bp": 1.5, "fixed_cents": 0, "cap_cents": None}},
        ),
        (
            FeeRates,
            {
                **FeeRates().to_json(),
                "card": {"pct_bp": 10_000, "fixed_cents": 0, "cap_cents": None},
            },
        ),
        (Features, {**Features().to_json(), "cadences": "monthly"}),
        (Features, {**Features().to_json(), "cadences": ["daily"]}),
        (Features, {**Features().to_json(), "card": "yes"}),
        (ChurchProfile, {**ChurchProfile().to_json(), "address_lines": "1 Test Street"}),
        (ChurchProfile, {**ChurchProfile().to_json(), "address_lines": [1]}),
        (ChurchProfile, {**ChurchProfile().to_json(), "phone": 5550100}),
        (ChurchProfile, {**ChurchProfile().to_json(), "pastor_name": "Test Giver 001"}),
        (Limits, {**Limits().to_json(), "min_gift_cents": "500"}),
    ],
)
def test_bad_settings_json_is_refused(cls: type, data: dict[str, object]) -> None:
    with pytest.raises(InvalidInput):
        cls.from_json(data)
