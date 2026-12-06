# SPDX-License-Identifier: AGPL-3.0-or-later
"""R1 mutation review, what a scheduled card charge records (R1-mutation.md).

No test looked at the card's funding (credit or debit) on a gift the scheduler charged, so a
mutant that recorded it for bank debits instead of cards lived."""

from __future__ import annotations

from datetime import date

from tests.integration.scheduler.harness import World, world

D = date(2026, 12, 1)
__all__ = ["world"]  # the scheduler harness fixture


def test_a_scheduled_card_gift_records_its_funding(world: World) -> None:
    # mutant scheduler/charging.py:337 "method.kind is MethodKind.CARD" -> "is not"
    sid = world.schedule(start=D)
    world.run()
    assert world.gifts(sid) == [(D, "succeeded")]
    funding, kind = world.one(
        "select g.funding, g.method_kind from gifts g where g.schedule_id = %s", sid
    )
    assert kind == "card"
    assert funding is not None
