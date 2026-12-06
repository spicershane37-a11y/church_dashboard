# SPDX-License-Identifier: AGPL-3.0-or-later
"""R1 mutation review, the scheduler's schedule rules (docs/build-notes/hardening/R1-mutation.md).

The earlier tests tried a covered fee above the gift only without a rate (so another rule
refused it first), never a covered fee equal to the gift, never a church whose smallest gift
is one cent, and never the real last start day (today + 366 days)."""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest

from giving.contracts.ledger import Cadence
from giving.contracts.provider import MethodKind
from giving.contracts.scheduler import NewSchedule
from giving.contracts.settings import STANDARD_CARD_RATE, Limits
from giving.core.errors import InvalidInput
from giving.core.money import Cents
from tests.integration.scheduler.harness import World, world

D = date(2026, 12, 1)
__all__ = ["world"]  # the scheduler harness fixture


def _new(world: World, **overrides: object) -> NewSchedule:
    giver_id, _ = world.new_giver()
    values: dict[str, object] = {
        "giver_id": giver_id,
        "fund_id": world.fund_id,
        "amount_cents": Cents(2500),
        "cadence": Cadence.MONTHLY,
        "start_date": D,
        "anchor_day_1": 1,
    }
    values.update(overrides)
    return NewSchedule(**values)  # type: ignore[arg-type]


def _create(world: World, new: NewSchedule) -> object:
    with world.tx() as conn:
        return world.scheduler.create_pending_schedule(conn, new, at=world.clock.now())


def test_a_covered_fee_above_the_gift_is_refused_even_with_a_rate_and_method(
    world: World,
) -> None:
    # mutants scheduler/schedules.py:55 "or -> and" and :56 "delete raise": the only rule
    # that refuses this one is the first line of _check_money.
    new = _new(
        world,
        fee_cover_cents=Cents(2600),
        fee_rate=STANDARD_CARD_RATE,
        method_kind=MethodKind.CARD,
    )
    with pytest.raises(InvalidInput, match="covered fee at most the gift"):
        _create(world, new)


def test_a_covered_fee_equal_to_the_gift_is_allowed(world: World) -> None:
    # mutant scheduler/schedules.py:55 "fee_cover <= amount" -> "fee_cover < amount"
    new = _new(
        world,
        fee_cover_cents=Cents(2500),
        fee_rate=STANDARD_CARD_RATE,
        method_kind=MethodKind.CARD,
    )
    assert _create(world, new) is not None


def test_a_one_cent_schedule_is_allowed_when_the_church_allows_one_cent(world: World) -> None:
    # mutant scheduler/schedules.py:55 "amount <= 0" -> "amount <= 1"
    limits = Limits(min_gift_cents=Cents(1))
    world.set_church(limits=json.dumps(limits.to_json()))
    assert _create(world, _new(world, amount_cents=Cents(1))) is not None


def test_a_schedule_may_start_on_the_last_day_allowed(world: World) -> None:
    # mutant scheduler/schedules.py:84 "start_date <= today + MAX_START_AHEAD" -> "<"
    last = D + timedelta(days=366)
    assert last == date(2027, 12, 2)
    assert _create(world, _new(world, start_date=last, anchor_day_1=2)) is not None
    with pytest.raises(InvalidInput):
        _create(world, _new(world, start_date=last + timedelta(days=1), anchor_day_1=3))
