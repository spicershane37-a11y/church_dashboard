# SPDX-License-Identifier: AGPL-3.0-or-later
"""CONFIRM: the scheduler's "any exception of one item" isolation (fix A item 8, R2 F5),
attacked where it could cost money: the error comes AFTER the processor took the money, while
the answer is being recorded. Held: the attempt stays open, the next run marks it unknown,
the resolver asks again with the same key, and the gift is charged once; the failures are
counted and the item is set aside with an alert, never hidden; a schedule behind it is
charged."""

from __future__ import annotations

import contextlib
from datetime import date, timedelta
from typing import Any

import pytest

from giving.scheduler import resolver, runner
from tests.integration.scheduler.harness import World, world

__all__ = ["world"]

pytestmark = pytest.mark.db

D = date(2026, 12, 1)


def test_an_error_after_the_charge_never_charges_twice_and_is_not_hidden(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    poisoned, healthy = world.schedule(start=D), world.schedule(start=D)
    failures = {"left": 12}
    real_runner, real_resolver = runner.record_answer, resolver.record_answer

    def poison(real: Any) -> Any:
        def record_answer(deps: Any, conn: Any, place: Any, gift: Any, *a: Any, **k: Any) -> Any:
            if gift.schedule_id == poisoned and failures["left"] > 0:
                failures["left"] -= 1
                raise ValueError("a bug while recording a payment already taken")
            return real(deps, conn, place, gift, *a, **k)

        return record_answer

    monkeypatch.setattr(runner, "record_answer", poison(real_runner))
    monkeypatch.setattr(resolver, "record_answer", poison(real_resolver))
    for _ in range(30):  # hourly runs and the resolver every ten minutes, for a day and more
        with contextlib.suppress(Exception):
            world.run(D)
        for _ in range(6):
            world.clock.advance(timedelta(minutes=10))
            with contextlib.suppress(Exception):
                world.resolve()
    world.assert_never_charged_twice()
    assert world.gifts(healthy) == [(D, "succeeded")]
    stuck = world.rows("select kind, tries, status from stuck_items order by kind")
    # Seen: the run's own item failing once, then the resolver's five tries, then set aside
    # (alerted) with the gift left "unknown" for a person: money taken once, nothing hidden.
    assert ("unknown_attempt", 5, "set_aside") in stuck, stuck
    assert world.gifts(poisoned) == [(D, "unknown")]
    ((gift_id,),) = world.rows("select id from gifts where schedule_id = %s", poisoned)
    assert len(world.provider.money_taken(gift_id)) == 1
