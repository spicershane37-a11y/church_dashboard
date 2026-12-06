# SPDX-License-Identifier: AGPL-3.0-or-later
"""R1 mutation review, webhooks (docs/build-notes/hardening/R1-mutation.md).

A reversal learned from an event (a refund that failed, a dispute won, a return) is dated
by the event, when it happened at the processor, not by when we happened to read it. No test
delivered such an event late, so a mutant dating every reversal by our clock lived."""

from __future__ import annotations

from datetime import timedelta

import pytest

from giving.contracts.provider import RefundStatus
from tests.integration.webhooks.conftest import World, world
from tests.integration.webhooks.fakes import ref
from tests.integration.webhooks.test_webhooks_corrections import _refund, _succeeded

pytestmark = pytest.mark.db
__all__ = ["world"]  # the webhooks fixture


def test_a_failed_refund_read_late_is_reversed_as_of_the_event(world: World) -> None:
    # mutant webhooks/apply.py:861 "ctx.event is None" -> "is not None"
    _gift, payment_ref = _succeeded(world)
    refund_ref = ref("re")
    first = _refund(world, payment_ref, RefundStatus.SUCCEEDED, refund_ref=refund_ref)
    assert world.receive(world.processor.emit("charge.refunded", first)).outcome == "applied"
    world.clock.advance(timedelta(hours=1))
    happened = world.clock.now()
    failed = _refund(world, payment_ref, RefundStatus.FAILED, refund_ref=refund_ref)
    delivery = world.processor.emit("charge.refund.updated", failed)
    world.clock.advance(timedelta(minutes=2))  # delivered (and read) two minutes later
    assert world.receive(delivery).outcome == "applied"
    row = world.one(
        "select occurred_at, recorded_at from adjustments where kind = 'refund_reversal'"
        " and processor_ref = %s",
        refund_ref,
    )
    assert tuple(row) == (happened, world.clock.now())
