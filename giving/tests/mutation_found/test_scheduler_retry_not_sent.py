# SPDX-License-Identifier: AGPL-3.0-or-later
"""R1 mutation review, a retry the processor never received (R1-mutation.md).

``test_a_retry_whose_request_is_refused_is_tried_the_next_day`` follows this path but never
looks at the officers' ``gift_failed_final`` alert, so a mutant that alerted a final failure
for every retry that was not sent (and none for the one past its limit) lived."""

from __future__ import annotations

from datetime import date, timedelta

from giving.contracts.email import TemplateKind
from giving.contracts.provider import FailureCode
from tests.integration.scheduler.harness import Scripted, Step, World, world

D = date(2026, 12, 1)
__all__ = ["world"]  # the scheduler harness fixture


def _alerts(world: World, code: str) -> list[str]:
    return [
        str(q.params["subject_id"])
        for q in world.outbox.of(TemplateKind.OFFICER_ALERT)
        if q.params["alert"] == code
    ]


def test_a_retry_not_sent_is_tried_again_and_is_not_a_final_failure(world: World) -> None:
    # mutant scheduler/runner.py:612 "if on is None" negated
    sid = world.schedule(start=D)
    world.provider.queue(Scripted(Step.DECLINE, FailureCode.TRY_AGAIN_LATER), Step.UNAVAILABLE)
    world.run()
    (gift,) = world.gift_ids(sid)
    world.go_to(D + timedelta(days=1))
    world.run()
    assert world.one("select next_attempt_on from gifts where id = %s", gift) == D + timedelta(
        days=2
    )
    assert _alerts(world, "gift_failed_final") == []
