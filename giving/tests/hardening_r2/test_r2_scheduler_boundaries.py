# SPDX-License-Identifier: AGPL-3.0-or-later
"""Hardening review R2: decision 3's lateness boundary, which no test proved by removal (R7).

"A missed due gift may be charged at most 3 days late, measured from the real date ...
Missed beyond that: skipped." Exactly 3 days late is charged; 4 days late is not. Passes on
the real scheduler; fails when ``runner.py`` allows ``MAX_DAYS_LATE + 1`` (mutation D3-late in
docs/build-notes/hardening/R2-security-list.md).
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from giving.contracts.scheduler import MAX_DAYS_LATE
from tests.integration.scheduler.harness import World, world

__all__ = ["world"]

pytestmark = pytest.mark.db

D = date(2026, 12, 1)


def test_a_gift_exactly_three_days_late_is_charged_and_four_days_late_is_skipped(
    world: World,
) -> None:
    assert MAX_DAYS_LATE == 3
    four_late = world.schedule(start=D)
    three_late = world.schedule(start=D + timedelta(days=1))
    world.go_to(D + timedelta(days=4))
    world.run()
    assert world.gifts(three_late) == [(D + timedelta(days=1), "succeeded")]
    assert world.gifts(four_late) == []
