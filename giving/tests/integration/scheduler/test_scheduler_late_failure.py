# SPDX-License-Identifier: AGPL-3.0-or-later
"""A bank debit that comes back days after the run (learned by P07's webhooks) gets the
same retry and block rules as a failure the run saw itself (PLAN 4.2 "Bank: only for 'not
enough money', at most twice"; PLAN 6.4 "a blocked bank account stops the schedule and
emails the giver")."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from giving.contracts.email import TemplateKind
from giving.contracts.ledger import AttemptOutcome, AttemptStatus, Cadence, GiftStatus
from giving.contracts.provider import FailureCode
from giving.contracts.reasons import GiftEventReason
from tests.fixtures.factories import insert_attempt, insert_gift
from tests.integration.scheduler.harness import ZONE, Step, World

D = date(2026, 12, 1)


def _comes_back(world: World, gift_id: object, code: FailureCode) -> None:
    """What P07 does when the processor says the debit failed, then the call it makes."""
    at = world.clock.now()
    with world.tx() as conn:
        (attempt_id,) = conn.execute(
            "select id from gift_attempts where gift_id = %s and status = 'processing'",
            (gift_id,),
        ).fetchone()
        world.ledger.finish_attempt(
            conn, attempt_id, AttemptOutcome(AttemptStatus.FAILED, failure_code=code), at=at
        )
        world.ledger.move_gift(
            conn, gift_id, GiftStatus.FAILED, reason=GiftEventReason.PAYMENT_FAILED, at=at,
            zone=ZONE, attempt_id=attempt_id,
        )  # fmt: skip
        world.scheduler.record_failure(conn, gift_id, attempt_id, code, at=at)


def test_a_bank_debit_returned_for_insufficient_funds_is_retried(world: World) -> None:
    sid = world.schedule(start=D, kind="bank")
    world.provider.queue(Step.PROCESSING)
    world.run()
    (gift,) = world.gift_ids(sid)
    world.go_to(D + timedelta(days=4))
    _comes_back(world, gift, FailureCode.INSUFFICIENT_FUNDS)
    assert world.one("select next_attempt_on from gifts where id = %s", gift) == D + timedelta(
        days=7
    )
    assert len(world.outbox.of(TemplateKind.GIFT_FAILED)) == 1
    world.go_to(D + timedelta(days=7))
    world.run()
    assert world.gifts(sid) == [(D, "succeeded")]


@pytest.mark.parametrize("code", [FailureCode.ACCOUNT_CLOSED, FailureCode.AUTHORIZATION_REVOKED])
def test_a_closed_or_revoked_bank_account_stops_the_schedule(
    world: World, code: FailureCode
) -> None:
    sid = world.schedule(start=D, kind="bank", cadence=Cadence.WEEKLY)
    world.provider.queue(Step.PROCESSING)
    world.run()
    (gift,) = world.gift_ids(sid)
    world.go_to(D + timedelta(days=4))
    _comes_back(world, gift, code)
    assert world.one("select status from schedules where id = %s", sid) == "blocked"
    assert len(world.outbox.of(TemplateKind.PAYMENT_METHOD_BLOCKED)) == 1
    world.go_to(D + timedelta(days=7))
    world.run()
    assert world.gifts(sid) == [(D, "failed")]


def test_a_gift_that_is_no_schedules_is_left_to_its_owner(world: World) -> None:
    giver_id, _ = world.new_giver()
    with world.tx() as conn:
        gift = insert_gift(conn, world.tenant_id, giver_id, world.fund_id, world.clock)
        attempt = insert_attempt(conn, world.tenant_id, gift, world.clock)
        world.scheduler.record_failure(
            conn, gift, attempt, FailureCode.INSUFFICIENT_FUNDS, at=world.clock.now()
        )
    assert world.outbox.sent == []
    assert world.one("select next_attempt_on from gifts where id = %s", gift) is None
