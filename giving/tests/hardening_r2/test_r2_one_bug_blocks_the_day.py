# SPDX-License-Identifier: AGPL-3.0-or-later
"""R2 finding F5 (DECISIONS-AFTER-REVIEW R2), fixed by hardening fix A item 8. Was
``defect_one_bug_blocks_the_day.py``. R2's finding:

R2: "One stuck item never blocks the ones behind it. Every sweep ... isolates each item's
failure, records it, alerts under R1, and continues. An item that stays stuck is set aside
after a bounded number of tries." The scheduler's ``_Run._item`` isolates only
``GivingError`` and ``DatabaseError``; any other exception from one schedule (a bug, a
``ValueError`` from bad data, a ``KeyError``) ends the church's whole run. If it is
persistent, every later run that day (and the next days) stops at the same schedule, so every
schedule after it is never charged and, beyond ``MAX_DAYS_LATE``, skipped; the bad item is
never counted in ``stuck_items`` nor set aside. (``test_an_unexpected_error_marks_the_run_
failed_and_is_raised`` documents the behaviour for a transient error only.)

Now any exception from one schedule is recorded for it, the others go on, and it is set
aside after its tries.
"""

from __future__ import annotations

import contextlib
from datetime import date, timedelta
from typing import Any

import pytest

from giving.scheduler import runner
from tests.integration.scheduler.harness import World, world

__all__ = ["world"]

pytestmark = pytest.mark.db

D = date(2026, 12, 1)


def test_one_schedule_with_a_persistent_bug_does_not_block_the_others(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    sids = [world.schedule(start=D) for _ in range(3)]
    bad: list[object] = []
    real = runner.check_wanted

    def check_wanted(deps: Any, conn: Any, schedule: Any, gift: Any) -> Any:
        if not bad:
            bad.append(schedule.id)
        if schedule.id == bad[0]:
            raise ValueError("a bug in one schedule's data")
        return real(deps, conn, schedule, gift)

    monkeypatch.setattr(runner, "check_wanted", check_wanted)
    for hour in range(4):
        world.clock.advance(timedelta(hours=hour and 1))
        with contextlib.suppress(ValueError):
            world.run()
    others = [s for s in sids if s != bad[0]]
    assert [world.gifts(s) for s in others] == [[(D, "succeeded")]] * 2, (
        "a persistent error in one schedule stopped every schedule behind it"
    )
