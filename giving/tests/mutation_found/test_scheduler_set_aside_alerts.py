# SPDX-License-Identifier: AGPL-3.0-or-later
"""R1 mutation review, set-aside alerts (docs/build-notes/hardening/R1-mutation.md).

The earlier tests checked only that the officers end up with one ``item_set_aside`` alert.
The outbox keys an alert by its subject and day, so an alert sent on the *first* failure
(before anything is set aside) and never on the set-aside itself looked the same. These check
that no alert goes out before the item is actually set aside."""

from __future__ import annotations

from datetime import date

import pytest

from giving.contracts.email import TemplateKind
from giving.contracts.stuck import SET_ASIDE_AFTER_TRIES
from giving.core.errors import Conflict
from giving.scheduler import Outcome
from giving.scheduler.charging import FIRST_UNKNOWN_CHECK, UNKNOWN_RECHECK
from tests.integration.scheduler.harness import Step, World, world
from tests.integration.scheduler.test_scheduler_resolver import _method_fails, _unknown

D = date(2026, 12, 1)
__all__ = ["world"]  # the scheduler harness fixture


def _alerts(world: World, code: str) -> list[str]:
    return [
        str(q.params["subject_id"])
        for q in world.outbox.of(TemplateKind.OFFICER_ALERT)
        if q.params["alert"] == code
    ]


def test_a_failing_schedule_is_alerted_only_when_it_is_set_aside(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    # mutant scheduler/runner.py:319 "if state.newly_set_aside" negated
    bad = world.schedule(start=D)
    original = world.ledger.real.create_gift

    def refuse_bad(conn: object, gift: object, *, at: object) -> object:
        if gift.schedule_id == bad:  # type: ignore[attr-defined]
            raise Conflict("refused")
        return original(conn, gift, at=at)  # type: ignore[arg-type]

    monkeypatch.setattr(world.ledger.real, "create_gift", refuse_bad)
    for hour in range(SET_ASIDE_AFTER_TRIES):
        world.go_to(D, 9 + hour)
        assert world.run().outcome is Outcome.FAILED
        expected = [str(bad)] if hour == SET_ASIDE_AFTER_TRIES - 1 else []
        assert _alerts(world, "item_set_aside") == expected, hour


def test_a_failing_attempt_is_alerted_only_when_it_is_set_aside(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    # mutant scheduler/resolver.py:232 "if state.newly_set_aside" negated
    sid = _unknown(world, Step.TIMEOUT_AFTER_CHARGE)
    (gift,) = world.gift_ids(sid)  # type: ignore[arg-type]
    attempt = world.one("select id from gift_attempts where gift_id = %s", gift)
    _method_fails(world, monkeypatch, sid)
    world.clock.advance(FIRST_UNKNOWN_CHECK)
    assert world.resolve().errors == 1
    assert _alerts(world, "item_set_aside") == []
    for _ in range(SET_ASIDE_AFTER_TRIES - 1):
        world.clock.advance(UNKNOWN_RECHECK)
        assert world.resolve().errors == 1
    assert _alerts(world, "item_set_aside") == [str(attempt)]
