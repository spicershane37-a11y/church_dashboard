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


def _alerts(world: World, code: str) -> list[str]:
    return [
        str(q.params["subject_id"])
        for q in world.outbox.of(TemplateKind.OFFICER_ALERT)
        if q.params["alert"] == code
    ]


def _processing(world: World, *, cadence: Cadence = Cadence.MONTHLY) -> tuple[object, object]:
    """A bank schedule whose debit is on its way, and a second, unaffected one."""
    sid = world.schedule(start=D, kind="bank", cadence=cadence)
    other = world.schedule(start=D, kind="bank")
    world.provider.queue(Step.PROCESSING, Step.PROCESSING)
    world.run()
    return sid, other


def test_a_bank_debit_returned_for_insufficient_funds_is_retried(world: World) -> None:
    sid, other = _processing(world)
    (gift,) = world.gift_ids(sid)
    world.go_to(D + timedelta(days=4))
    _comes_back(world, gift, FailureCode.INSUFFICIENT_FUNDS)
    assert world.one("select next_attempt_on from gifts where id = %s", gift) == D + timedelta(
        days=7
    )
    assert len(world.outbox.of(TemplateKind.GIFT_FAILED)) == 1
    assert _alerts(world, "gift_failed_final") == []
    world.go_to(D + timedelta(days=7))
    world.run()
    assert world.gifts(sid) == [(D, "succeeded")]
    assert world.gifts(other) == [(D, "processing")]


def test_a_second_late_failure_counts_every_earlier_failure(world: World) -> None:
    """Contract-gaps 22: the count is the gift's failed and requires_action attempts (never
    its attempt number), so the bank's two retries are its two only."""
    sid, _ = _processing(world)
    (gift,) = world.gift_ids(sid)
    world.go_to(D + timedelta(days=1))
    _comes_back(world, gift, FailureCode.INSUFFICIENT_FUNDS)
    world.go_to(D + timedelta(days=4))
    world.provider.queue(Step.PROCESSING)
    world.run()
    world.go_to(D + timedelta(days=5))
    _comes_back(world, gift, FailureCode.INSUFFICIENT_FUNDS)
    # Second failure: five days later (bank days 3, 5), still inside the retry limit.
    assert world.one("select next_attempt_on from gifts where id = %s", gift) == D + timedelta(
        days=10
    )


def test_a_late_failure_never_sets_a_retry_past_its_limit(world: World) -> None:
    """Decision 4: a debit returned nine days after its due date would be retried on day
    twelve, past the ten-day limit: it is final instead, and the officers told."""
    sid, _ = _processing(world)
    (gift,) = world.gift_ids(sid)
    world.go_to(D + timedelta(days=9))
    _comes_back(world, gift, FailureCode.INSUFFICIENT_FUNDS)
    assert world.one("select next_attempt_on from gifts where id = %s", gift) is None
    assert _alerts(world, "gift_failed_final") == [str(gift)]
    assert len(world.outbox.of(TemplateKind.GIFT_FAILED)) == 1


def test_a_refusal_after_the_move_never_undoes_it_and_is_alerted(world: World) -> None:
    """Contract-gaps 22, R4: record_failure's own work is in a savepoint; when it is refused
    the caller's move stands, and the officers are told the gift will not be retried."""
    sid, _ = _processing(world)
    (gift,) = world.gift_ids(sid)
    world.go_to(D + timedelta(days=4))
    world.ledger.fail_on["set_next_attempt"] = 1
    _comes_back(world, gift, FailureCode.INSUFFICIENT_FUNDS)
    assert world.gifts(sid) == [(D, "failed")]
    assert world.one("select next_attempt_on from gifts where id = %s", gift) is None
    assert _alerts(world, "gift_failed_final") == [str(gift)]
    assert world.outbox.of(TemplateKind.GIFT_FAILED) == []  # rolled back with the savepoint


@pytest.mark.parametrize("code", [FailureCode.ACCOUNT_CLOSED, FailureCode.AUTHORIZATION_REVOKED])
def test_a_closed_or_revoked_bank_account_stops_the_schedule(
    world: World, code: FailureCode
) -> None:
    sid, other = _processing(world, cadence=Cadence.WEEKLY)
    (gift,) = world.gift_ids(sid)
    world.go_to(D + timedelta(days=4))
    _comes_back(world, gift, code)
    assert world.one("select status from schedules where id = %s", sid) == "blocked"
    assert world.one("select status from schedules where id = %s", other) == "active"
    assert len(world.outbox.of(TemplateKind.PAYMENT_METHOD_BLOCKED)) == 1
    assert _alerts(world, "gift_failed_final") == [str(gift)]
    assert (
        world.one("select revoked_reason_code from authorizations where schedule_id = %s", sid)
        == "payment_method_blocked"
    )
    world.go_to(D + timedelta(days=7))
    world.run()
    assert world.gifts(sid) == [(D, "failed")]


def test_a_method_the_giver_removed_stays_removed_but_its_schedules_stop(world: World) -> None:
    """Contract-gaps 22: a removed method is never moved back to blocked."""
    sid, _ = _processing(world)
    (gift,) = world.gift_ids(sid)
    (method,) = world.rows("select payment_method_id from schedules where id = %s", sid)[0]
    with world.tx() as conn:
        world.scheduler.pause_schedule(conn, sid, at=world.clock.now())
        conn.execute("update payment_methods set status = 'removed' where id = %s", (method,))
    _comes_back(world, gift, FailureCode.ACCOUNT_CLOSED)
    assert world.one("select status from payment_methods where id = %s", method) == "removed"
    assert world.one("select status from schedules where id = %s", sid) == "blocked"
    assert len(world.outbox.of(TemplateKind.PAYMENT_METHOD_BLOCKED)) == 1


def test_a_one_time_gifts_late_failure_is_told_and_never_retried(world: World) -> None:
    """Decision 7: record_failure is the one owner of late failures, a one-time gift's too:
    the giver is emailed and the officers told; there is no retry."""
    giver_id, _ = world.new_giver()
    with world.tx() as conn:
        gift = insert_gift(conn, world.tenant_id, giver_id, world.fund_id, world.clock)
        attempt = insert_attempt(conn, world.tenant_id, gift, world.clock)
        world.scheduler.record_failure(
            conn, gift, attempt, FailureCode.INSUFFICIENT_FUNDS, at=world.clock.now()
        )
    assert len(world.outbox.of(TemplateKind.GIFT_FAILED)) == 1
    assert _alerts(world, "gift_failed_final") == [str(gift)]
    assert world.one("select next_attempt_on from gifts where id = %s", gift) is None
