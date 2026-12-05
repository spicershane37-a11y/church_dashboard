# SPDX-License-Identifier: AGPL-3.0-or-later
"""The contract additions made after the Phase 1 reviews (fix-foundations.md): each rule
has a test that fails without it."""

from __future__ import annotations

import dataclasses
import uuid

import pytest

from giving.contracts.authz import (
    POLICY_FLOOR,
    Action,
    ChurchPolicy,
    Decision,
    DenyReason,
    Effect,
    Field,
    Period,
    Principal,
    PrincipalKind,
    Resource,
    ResourceKind,
    Role,
    TotalsCell,
    mint_decision,
    require_decision_for,
)
from giving.contracts.email import TemplateKind, dedupe_key_for
from giving.contracts.ratelimit import address_key
from giving.contracts.scheduler import LockName, lock_text_for_ref
from giving.contracts.settings import (
    MAX_BANK_CAP_CENTS,
    MAX_BANK_PCT_BP,
    MAX_CARD_FIXED_CENTS,
    MAX_CARD_PCT_BP,
    FeeRate,
    FeeRates,
)
from giving.core.errors import InvalidInput, PermissionDenied
from giving.core.ids import GiverId, TenantId, UserId
from giving.core.money import BasisPoints, Cents, SignedCents

CHURCH = TenantId(uuid.UUID("00000000-0000-4000-8000-000000000001"))
OTHER_CHURCH = TenantId(uuid.UUID("00000000-0000-4000-8000-000000000002"))
GIVER = GiverId(uuid.UUID("00000000-0000-4000-8000-0000000000a1"))
OTHER_GIVER = GiverId(uuid.UUID("00000000-0000-4000-8000-0000000000a2"))
STEWARD = Principal(
    kind=PrincipalKind.USER,
    tenant_id=CHURCH,
    user_id=UserId(uuid.UUID("00000000-0000-4000-8000-0000000000b1")),
    roles=frozenset({Role.STEWARD}),
)
RECORD = Resource(ResourceKind.GIVER_RECORD, CHURCH, owner_giver_id=GIVER, ref=str(GIVER))


def minted(**change: object) -> Decision:
    fields: dict[str, object] = {"redact": frozenset(), "must_audit": True}
    fields.update(change)
    return mint_decision(STEWARD, Action.LOOK_UP_GIVER, RECORD, **fields)  # type: ignore[arg-type]


# --- Decision 14: a decision is bound, and only authz makes an allowing one ----------------


def test_only_a_minted_decision_allows() -> None:
    with pytest.raises(InvalidInput, match="only by authz"):
        Decision(
            Effect.ALLOW, tenant_id=CHURCH, actor_id=STEWARD.actor_id,
            action=Action.LOOK_UP_GIVER, resource=RECORD,
        )  # fmt: skip
    with pytest.raises(InvalidInput, match="names its church"):
        Decision(Effect.ALLOW)
    assert minted().allowed
    assert Decision(Effect.DENY, deny_reason=DenyReason.NOT_PERMITTED).proof is None


def test_a_decision_cannot_be_pointed_at_another_resource() -> None:
    other = Resource(ResourceKind.GIVER_RECORD, CHURCH, owner_giver_id=OTHER_GIVER)
    with pytest.raises(InvalidInput, match="only by authz"):
        dataclasses.replace(minted(), resource=other)
    with pytest.raises(InvalidInput, match="only by authz"):
        dataclasses.replace(minted(), must_audit=False)
    assert dataclasses.replace(minted(), redact=frozenset()).allowed  # nothing changed
    elsewhere = Resource(ResourceKind.GIVER_RECORD, OTHER_CHURCH, owner_giver_id=GIVER)
    with pytest.raises(InvalidInput, match="own church"):
        dataclasses.replace(minted(), resource=elsewhere)
    with pytest.raises(InvalidInput, match="principal in a church"):
        mint_decision(
            Principal(kind=PrincipalKind.ANONYMOUS, tenant_id=None),
            Action.LOOK_UP_GIVER, RECORD, redact=frozenset(), must_audit=False,
        )  # fmt: skip


def test_require_decision_for_checks_every_part_of_the_binding() -> None:
    good = minted()
    check = {
        "tenant_id": CHURCH,
        "actions": frozenset({Action.LOOK_UP_GIVER}),
        "kind": ResourceKind.GIVER_RECORD,
        "owner_giver_id": GIVER,
        "ref": str(GIVER),
        "unredacted": frozenset({Field.GIVER_NAME}),
    }
    require_decision_for(good, **check)  # type: ignore[arg-type]
    wrong: list[tuple[Decision, dict[str, object]]] = [
        (Decision(Effect.DENY, deny_reason=DenyReason.NOT_PERMITTED), {}),
        (good, {"tenant_id": OTHER_CHURCH}),
        (good, {"actions": frozenset({Action.SEND_MESSAGE})}),
        (good, {"kind": ResourceKind.GIFT}),
        (good, {"owner_giver_id": OTHER_GIVER}),
        (good, {"ref": str(OTHER_GIVER)}),
        (minted(redact=frozenset({Field.GIVER_NAME})), {}),
    ]
    for decision, change in wrong:
        with pytest.raises(PermissionDenied):
            require_decision_for(decision, **{**check, **change})  # type: ignore[arg-type]


# --- Decision 18: the officers' floor; contract-gaps 56 ------------------------------------


@pytest.mark.parametrize("action", sorted(POLICY_FLOOR))
def test_no_policy_takes_the_floor_from_officers(action: Action) -> None:
    with pytest.raises(InvalidInput, match="cannot take"):
        ChurchPolicy(narrow={Role.OFFICER: frozenset({action})})
    ChurchPolicy(narrow={Role.LEADER: frozenset({Action.VIEW_TOTALS})})  # others may narrow


# --- Decision 12: the standard breakdown's shapes ------------------------------------------


def test_periods_are_years_quarters_and_months_only() -> None:
    Period(2026)
    Period(2026, quarter=4)
    Period(2026, quarter=4, month=12)
    for bad in ({"year": 1999}, {"year": 2026, "quarter": 5}, {"year": 2026, "month": 12},
                {"year": 2026, "quarter": 1, "month": 4}, {"year": 2026, "quarter": 4,
                                                           "month": 13}):  # fmt: skip
        with pytest.raises(InvalidInput):
            Period(**bad)  # type: ignore[arg-type]


def test_a_hidden_cell_has_no_figure() -> None:
    TotalsCell(None, Period(2026), SignedCents(100), hidden=False)
    TotalsCell(None, Period(2026), None, hidden=True)
    for net, hidden in ((None, False), (SignedCents(1), True)):
        with pytest.raises(InvalidInput):
            TotalsCell(None, Period(2026), net, hidden=hidden)


# --- Decision 10: fee-rate limits -----------------------------------------------------------


def test_fee_rates_above_the_limits_are_refused() -> None:
    at_limit = FeeRates(
        card=FeeRate(BasisPoints(MAX_CARD_PCT_BP), Cents(MAX_CARD_FIXED_CENTS)),
        bank=FeeRate(BasisPoints(MAX_BANK_PCT_BP), Cents(0), Cents(MAX_BANK_CAP_CENTS)),
    )
    assert FeeRates.from_json(at_limit.to_json()) == at_limit
    for card, bank in (
        (FeeRate(BasisPoints(MAX_CARD_PCT_BP + 1), Cents(0)), at_limit.bank),
        (FeeRate(BasisPoints(0), Cents(MAX_CARD_FIXED_CENTS + 1)), at_limit.bank),
        (at_limit.card, FeeRate(BasisPoints(MAX_BANK_PCT_BP + 1), Cents(0))),
        (at_limit.card, FeeRate(BasisPoints(0), Cents(0), Cents(MAX_BANK_CAP_CENTS + 1))),
    ):
        with pytest.raises(InvalidInput, match="refused"):
            FeeRates(card=card, bank=bank)


# --- Locks, rate limits, the outbox key ------------------------------------------------------


def test_a_lock_on_one_thing_names_the_church_and_the_thing() -> None:
    assert lock_text_for_ref(LockName.CHECKOUT, CHURCH, "cs_FAKE1") == (
        f"giving.checkout:{CHURCH}:cs_FAKE1"
    )
    for bad in ("", "a b"):
        with pytest.raises(InvalidInput):
            lock_text_for_ref(LockName.CHECKOUT, CHURCH, bad)
    with pytest.raises(InvalidInput):
        lock_text_for_ref(LockName.PAYOUTS, CHURCH, "x")


def test_an_address_is_limited_by_its_ipv6_network() -> None:
    assert address_key("2001:db8::1") == address_key("2001:db8::ffff") == "2001:db8::/64"
    assert address_key("2001:db8:0:1::1") != address_key("2001:db8::1")
    assert address_key("192.0.2.7") == "192.0.2.7"
    with pytest.raises(InvalidInput):
        address_key("not-an-address")


def test_one_gift_spelled_two_ways_makes_one_outbox_key() -> None:
    """Review notify N8: the key is built from the id's one spelling."""
    gift = uuid.uuid4()
    lower = dedupe_key_for(TemplateKind.GIFT_RECEIPT, {"gift_id": str(gift)})
    upper = dedupe_key_for(TemplateKind.GIFT_RECEIPT, {"gift_id": str(gift).upper()})
    assert lower == upper == f"gift_receipt:{gift}"
    code = dedupe_key_for(TemplateKind.AUDIT_DIGEST, {"week": "2026-W49"})
    assert code == "audit_digest:2026-W49"


@pytest.mark.parametrize(
    "change",
    [
        {"version": 2},
        {"widen": []},
        {"narrow": {"officer": ["no_such_action"]}},
        {"widen": {"no_such_role": []}},
        {"narrow": {"leader": 5}},
        {"reviewer_enabled": "yes"},
        {"small_group_threshold": "3"},
        {"signoffs_required": True},
    ],
)
def test_a_stored_policy_with_any_bad_value_is_refused(change: dict[str, object]) -> None:
    """Contract-gaps 56: with every key present, each value is still checked."""
    with pytest.raises(InvalidInput):
        ChurchPolicy.from_json({**ChurchPolicy().to_json(), **change})
