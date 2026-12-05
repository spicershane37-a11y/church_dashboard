# SPDX-License-Identifier: AGPL-3.0-or-later
"""The gift status machine as the ledger writes it out (``giving.ledger.machine``)."""

from __future__ import annotations

import itertools

import pytest

from giving.contracts.ledger import GIFT_FINAL, GIFT_TRANSITIONS, GiftStatus
from giving.contracts.reasons import GiftEventReason
from giving.core.errors import Conflict, InvalidInput
from giving.ledger.machine import (
    GIFT_MOVE_TABLE,
    GIFT_MOVES,
    REASON_SOURCES,
    REASON_TARGETS,
    check_gift_move,
    check_reason,
    check_reason_target,
)

ALL_PAIRS = list(itertools.product(GiftStatus, GiftStatus))


def test_the_table_lists_every_pair_exactly_once() -> None:
    listed = [(current, new) for current, new, _allowed, _why in GIFT_MOVE_TABLE]
    assert len(listed) == len(set(listed)) == len(GiftStatus) ** 2
    assert set(listed) == set(ALL_PAIRS)
    assert all(why for *_pair, why in GIFT_MOVE_TABLE)


def test_the_table_is_exactly_the_contract() -> None:
    allowed = {pair for pair, ok in GIFT_MOVES.items() if ok}
    assert allowed == GIFT_TRANSITIONS


@pytest.mark.parametrize(("current", "new"), ALL_PAIRS, ids=lambda s: s.value)
def test_every_move_is_allowed_or_refused_as_the_contract_says(
    current: GiftStatus, new: GiftStatus
) -> None:
    if (current, new) in GIFT_TRANSITIONS:
        check_gift_move(current, new)
    else:
        with pytest.raises(Conflict, match=f"from {current.value} to {new.value}"):
            check_gift_move(current, new)


def test_final_statuses_have_no_way_out_and_nothing_returns_to_created() -> None:
    for current, new in ALL_PAIRS:
        if current in GIFT_FINAL or new is GiftStatus.CREATED:
            assert not GIFT_MOVES[(current, new)]


def test_every_reason_is_in_the_reason_table() -> None:
    assert set(REASON_TARGETS) == set(GiftEventReason)
    assert set(REASON_SOURCES) <= set(GiftEventReason)


@pytest.mark.parametrize("new", list(GiftStatus), ids=lambda s: s.value)
def test_gift_created_never_explains_a_move(new: GiftStatus) -> None:
    with pytest.raises(InvalidInput):
        check_reason_target(GiftEventReason.GIFT_CREATED, new)


@pytest.mark.parametrize(
    ("reason", "new"),
    [
        (GiftEventReason.CHECKOUT_EXPIRED, GiftStatus.SUCCEEDED),
        (GiftEventReason.PAYMENT_FAILED, GiftStatus.SUCCEEDED),
        (GiftEventReason.PAYMENT_SUCCEEDED, GiftStatus.FAILED),
        (GiftEventReason.GIVER_CANCELLED, GiftStatus.FAILED),
        (GiftEventReason.OUTCOME_UNKNOWN, GiftStatus.PROCESSING),
        (GiftEventReason.RESOLVER_NOT_SENT, GiftStatus.SUCCEEDED),
        (GiftEventReason.PERSON_DECIDED, GiftStatus.PENDING),
    ],
)
def test_a_reason_does_not_explain_a_move_it_is_not_for(
    reason: GiftEventReason, new: GiftStatus
) -> None:
    with pytest.raises(InvalidInput):
        check_reason(reason, GiftStatus.UNKNOWN, new)


@pytest.mark.parametrize(
    "reason",
    [
        GiftEventReason.RESOLVER_FOUND_PAYMENT,
        GiftEventReason.RESOLVER_NOT_SENT,
        GiftEventReason.PERSON_DECIDED,
    ],
)
def test_the_resolver_and_a_person_settle_only_unknown_gifts(reason: GiftEventReason) -> None:
    check_reason(reason, GiftStatus.UNKNOWN, GiftStatus.FAILED)
    for current in GiftStatus:
        if current is not GiftStatus.UNKNOWN:
            with pytest.raises(InvalidInput):
                check_reason(reason, current, GiftStatus.FAILED)


def test_every_allowed_move_has_a_reason_that_explains_it() -> None:
    for current, new in GIFT_TRANSITIONS:
        explained = [
            r
            for r in GiftEventReason
            if new in REASON_TARGETS[r] and current in REASON_SOURCES.get(r, {current})
        ]
        assert explained, (current, new)
