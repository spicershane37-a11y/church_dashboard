# SPDX-License-Identifier: AGPL-3.0-or-later
"""The resolver (decisions D19, D32; ENGINEERING-STANDARDS M5 and section 4 "every way
Stripe can fail": timeout, refusal, slow answer, answer after we gave up)."""

from __future__ import annotations

import dataclasses
from datetime import date, timedelta

import pytest

from giving.contracts.email import TemplateKind
from giving.contracts.ledger import idempotency_key_for
from giving.contracts.provider import (
    DEFAULT_REPLAY_WINDOW,
    NEEDS_PERSON_AFTER,
    LookupResult,
    PaymentStatus,
    ProviderError,
)
from giving.contracts.scheduler import ADVISORY_TRY_LOCK, LockName, lock_text
from giving.core.money import Cents
from giving.scheduler.charging import FIRST_UNKNOWN_CHECK, UNKNOWN_RECHECK
from tests.fixtures.factories import insert_attempt, insert_gift
from tests.integration.scheduler.harness import Step, World

D = date(2026, 12, 1)
AFTER_WINDOW = DEFAULT_REPLAY_WINDOW + timedelta(minutes=1)


def _attempt(world: World, sid: object) -> tuple[object, ...]:
    row: tuple[object, ...] = world.one(
        "select a.status, a.check_count, a.next_check_at, a.needs_person, a.attempt_no"
        " from gift_attempts a join gifts g on g.id = a.gift_id where g.schedule_id = %s"
        " order by a.attempt_no desc limit 1",
        sid,
    )
    return row


def _charge_calls(world: World) -> list[str]:
    return [c for c in world.provider.calls if c.startswith("charge_saved")]


def _unknown(world: World, step: Step, **kwargs: object) -> object:
    sid = world.schedule(start=D, **kwargs)  # type: ignore[arg-type]
    world.provider.queue(step)
    world.run()
    assert world.gifts(sid) == [(D, "unknown")]
    assert _attempt(world, sid)[0] == "unknown"
    return sid


@pytest.mark.parametrize("step", [Step.TIMEOUT_AFTER_CHARGE, Step.TIMEOUT_NO_CHARGE, Step.SLOW])
def test_an_unknown_charge_is_replayed_with_its_own_label_and_charges_once(
    world: World, step: Step
) -> None:
    sid = _unknown(world, step)
    started = world.clock.now()
    assert _attempt(world, sid)[2] == started + FIRST_UNKNOWN_CHECK
    assert world.resolve().replayed == 0  # not yet time to look
    world.clock.advance(FIRST_UNKNOWN_CHECK)
    report = world.resolve()
    assert (report.replayed, report.resolved) == (1, 1)
    assert world.gifts(sid) == [(D, "succeeded")]
    (gift,) = world.gift_ids(sid)
    key = idempotency_key_for(gift, 1)
    assert _charge_calls(world) == [f"charge_saved:{key}"] * 2
    assert len(world.provider.money_taken(gift)) == 1
    assert (
        world.one(
            "select reason_code from gift_events where gift_id = %s order by seq desc limit 1", gift
        )
        == "resolver_found_payment"
    )
    assert len(world.outbox.of(TemplateKind.GIFT_RECEIPT)) == 1


def test_a_replay_that_is_lost_again_is_checked_later(world: World) -> None:
    sid = _unknown(world, Step.TIMEOUT_NO_CHARGE)
    world.provider.queue(Step.TIMEOUT_NO_CHARGE)
    world.clock.advance(FIRST_UNKNOWN_CHECK)
    world.resolve()
    status, checks, next_check, _, _ = _attempt(world, sid)
    assert status == "unknown"
    assert next_check == world.clock.now() + UNKNOWN_RECHECK
    assert checks == 2
    world.clock.advance(UNKNOWN_RECHECK)
    world.resolve()
    assert world.gifts(sid) == [(D, "succeeded")]
    world.assert_never_charged_twice()


@pytest.mark.parametrize("how", ["cancelled", "switched_off", "paused"])
@pytest.mark.parametrize("happened", [True, False])
def test_a_gift_no_longer_wanted_is_never_replayed_only_looked_up_later(
    world: World, how: str, happened: bool
) -> None:
    sid = _unknown(world, Step.TIMEOUT_AFTER_CHARGE if happened else Step.TIMEOUT_NO_CHARGE)
    started = world.clock.now()
    with world.tx() as conn:
        if how == "cancelled":
            world.scheduler.cancel_schedule(conn, sid, at=world.clock.now())
        elif how == "paused":
            world.scheduler.pause_schedule(conn, sid, at=world.clock.now())
    if how == "switched_off":
        world.set_switch(recurring=True)
    world.clock.advance(FIRST_UNKNOWN_CHECK)
    assert world.resolve().waited == 1
    assert _charge_calls(world) == [
        "charge_saved:" + idempotency_key_for(world.gift_ids(sid)[0], 1)
    ]
    assert _attempt(world, sid)[2] == started + DEFAULT_REPLAY_WINDOW
    world.clock.set(started + AFTER_WINDOW)
    assert world.resolve().looked_up == 1
    if happened:
        assert world.gifts(sid) == [(D, "succeeded")]  # the money was taken: it is recorded
    else:
        assert world.gifts(sid) == [(D, "cancelled")]
        assert _attempt(world, sid)[0] == "not_sent"
    assert len(_charge_calls(world)) == 1


def test_not_found_after_the_window_means_never_sent_and_tomorrow_tries_anew(
    world: World,
) -> None:
    sid = _unknown(world, Step.TIMEOUT_NO_CHARGE)
    # The resolver could not get through during the whole window.
    world.provider.lookups.clear()
    started = world.clock.now()
    world.clock.set(started + AFTER_WINDOW)
    report = world.resolve()
    assert (report.looked_up, report.not_sent) == (1, 1)
    (gift,) = world.gift_ids(sid)
    assert world.gifts(sid) == [(D, "failed")]
    assert world.one("select next_attempt_on from gifts where id = %s", gift) == D + timedelta(
        days=2
    )
    world.go_to(D + timedelta(days=2))
    world.run()
    assert world.gifts(sid) == [(D, "succeeded")]
    assert _charge_calls(world) == [
        f"charge_saved:{idempotency_key_for(gift, 1)}",
        f"charge_saved:{idempotency_key_for(gift, 2)}",
    ]
    world.assert_never_charged_twice()


def test_a_payment_found_after_the_window_is_applied_not_charged_again(world: World) -> None:
    sid = _unknown(world, Step.SLOW)
    world.clock.set(world.clock.now() + AFTER_WINDOW + timedelta(days=1))
    world.resolve()
    assert world.gifts(sid) == [(D, "succeeded")]
    assert len(_charge_calls(world)) == 1


@pytest.mark.parametrize("answer", [LookupResult.CANNOT_TELL, ProviderError])
def test_when_it_cannot_tell_a_person_decides_after_three_days(
    world: World, answer: object
) -> None:
    sid = _unknown(world, Step.TIMEOUT_NO_CHARGE)
    started = world.clock.now()
    world.set_switch(recurring=True)  # so the resolver only ever looks up
    world.clock.set(started + AFTER_WINDOW)
    world.provider.lookups.append(answer)  # type: ignore[arg-type]
    world.resolve()
    assert _attempt(world, sid)[0] == "unknown"
    assert _attempt(world, sid)[3] is False
    world.clock.set(started + NEEDS_PERSON_AFTER)
    for _ in range(2):
        world.provider.lookups.append(LookupResult.CANNOT_TELL)
        assert world.resolve().needs_person == 1
        world.clock.advance(timedelta(days=1))
    assert _attempt(world, sid)[3] is True
    alerts = world.outbox.of(TemplateKind.OFFICER_ALERT)
    assert [a.params["alert"] for a in alerts] == ["unknown_needs_person"]
    assert world.gifts(sid) == [(D, "unknown")]
    assert len(_charge_calls(world)) == 1


def test_a_found_payment_that_does_not_match_is_never_applied(world: World) -> None:
    sid = _unknown(world, Step.TIMEOUT_AFTER_CHARGE)
    payment = world.provider.payments[0]
    wrong = dataclasses.replace(payment.request, amount_cents=Cents(1))
    world.provider.payments[0] = dataclasses.replace(payment, request=wrong)
    world.set_switch(recurring=True)
    world.clock.set(world.clock.now() + AFTER_WINDOW)
    assert world.resolve().needs_person == 1
    assert world.gifts(sid) == [(D, "unknown")]


@pytest.mark.parametrize(
    ("payment_status", "gift_status", "attempt_status"),
    [
        (PaymentStatus.PROCESSING, "processing", "processing"),
        (PaymentStatus.FAILED, "failed", "failed"),
        (PaymentStatus.REQUIRES_ACTION, "failed", "requires_action"),
        (PaymentStatus.CANCELED, "failed", "failed"),
    ],
)
def test_a_found_payment_moves_the_gift_to_what_the_processor_says(
    world: World, payment_status: PaymentStatus, gift_status: str, attempt_status: str
) -> None:
    sid = _unknown(world, Step.TIMEOUT_AFTER_CHARGE, kind="bank")
    world.provider.payments[0].status = payment_status
    world.set_switch(recurring=True)
    world.clock.set(world.clock.now() + AFTER_WINDOW)
    world.resolve()
    world.set_switch(recurring=False)
    assert world.gifts(sid) == [(D, gift_status)]
    assert _attempt(world, sid)[0] == attempt_status
    if gift_status == "failed":
        assert len(world.outbox.of(TemplateKind.GIFT_FAILED)) == 1


def test_an_attempt_settled_meanwhile_is_left_alone(world: World) -> None:
    sids = [_unknown(world, Step.TIMEOUT_AFTER_CHARGE) for _ in range(4)]
    world.clock.advance(FIRST_UNKNOWN_CHECK)

    def settle_elsewhere() -> None:  # a webhook got there first, every time
        with world.tx() as conn:
            conn.execute(
                "update gift_attempts set status = 'failed', failure_code = 'other',"
                " finished_at = %s, next_check_at = null where status = 'unknown'",
                (world.clock.now(),),
            )

    world.provider.before_call = settle_elsewhere
    report = world.resolve()
    assert report.resolved == 0
    assert all(world.gifts(s) == [(D, "unknown")] for s in sids)
    # Settled before the resolver even looked: nothing is planned.
    world.provider.before_call = None
    sid = _unknown(world, Step.TIMEOUT_AFTER_CHARGE)
    world.clock.advance(FIRST_UNKNOWN_CHECK)
    original = world.ledger.get_gift

    def get_and_settle(conn: object, gift_id: object) -> object:
        settle_elsewhere()
        return original(conn, gift_id)  # type: ignore[arg-type]

    world.ledger.get_gift = get_and_settle  # type: ignore[method-assign,assignment]
    report = world.resolve()
    world.ledger.get_gift = original  # type: ignore[method-assign]
    assert report.replayed == 0
    assert world.gifts(sid) == [(D, "unknown")]


@pytest.mark.parametrize("path", ["lost_again", "not_sent", "needs_person"])
def test_each_ending_checks_the_attempt_is_still_unknown(world: World, path: str) -> None:
    sid = _unknown(world, Step.TIMEOUT_NO_CHARGE)
    started = world.clock.now()
    if path == "lost_again":
        world.provider.queue(Step.TIMEOUT_NO_CHARGE)
        world.clock.advance(FIRST_UNKNOWN_CHECK)
    else:
        world.set_switch(recurring=True)
        world.clock.set(started + (AFTER_WINDOW if path == "not_sent" else NEEDS_PERSON_AFTER))
        if path == "needs_person":
            world.provider.lookups.append(LookupResult.CANNOT_TELL)

    def settle() -> None:
        with world.tx() as conn:
            conn.execute(
                "update gift_attempts set status = 'not_sent', finished_at = %s,"
                " next_check_at = null where status = 'unknown'",
                (world.clock.now(),),
            )

    world.provider.before_call = settle
    world.resolve()
    assert world.gifts(sid) == [(D, "unknown")]
    assert world.outbox.of(TemplateKind.OFFICER_ALERT) == []


def test_only_scheduled_saved_charges_are_the_resolvers(world: World) -> None:
    with world.tx() as conn:
        giver_id, _ = world.new_giver()
    with world.tx() as conn:
        one_time = insert_gift(conn, world.tenant_id, giver_id, world.fund_id, world.clock)
        saved = insert_attempt(conn, world.tenant_id, one_time, world.clock)
        other = insert_gift(conn, world.tenant_id, giver_id, world.fund_id, world.clock)
        checkout = insert_attempt(conn, world.tenant_id, other, world.clock, kind="checkout")
        conn.execute(
            "update gift_attempts set status = 'unknown', next_check_at = %s where id = any(%s)",
            (world.clock.now(), [saved, checkout]),
        )
    report = world.resolve()
    assert (report.replayed, report.looked_up, report.waited) == (0, 0, 0)
    assert world.provider.calls == []


def test_an_error_of_ours_is_counted_and_the_rest_go_on(world: World) -> None:
    sids = [_unknown(world, Step.TIMEOUT_AFTER_CHARGE) for _ in range(3)]
    world.clock.advance(FIRST_UNKNOWN_CHECK)
    world.ledger.fail_on["move_gift"] = 1
    report = world.resolve()
    assert (report.errors, report.resolved) == (1, 2)
    assert sorted(world.gifts(s)[0][1] for s in sids) == ["succeeded", "succeeded", "unknown"]
    world.clock.advance(UNKNOWN_RECHECK)
    world.resolve()
    assert all(world.gifts(s) == [(D, "succeeded")] for s in sids)
    world.assert_never_charged_twice()


def test_two_resolvers_never_work_on_one_church_at_once(world: World) -> None:
    _unknown(world, Step.TIMEOUT_AFTER_CHARGE)
    world.clock.advance(FIRST_UNKNOWN_CHECK)
    with world.pool.connection() as other:
        assert other.execute(
            ADVISORY_TRY_LOCK, (lock_text(LockName.RESOLVER, world.tenant_id),)
        ).fetchone() == (True,)
        assert world.resolve().busy is True
        other.execute("select pg_advisory_unlock_all()")
    assert world.resolve().resolved == 1


def test_a_gift_whose_schedule_changed_is_not_replayed(world: World) -> None:
    from giving.scheduler import ScheduleChange

    giver = world.new_giver()
    sid = world.schedule(start=D, giver=giver)
    world.provider.queue(Step.TIMEOUT_NO_CHARGE)
    world.run()
    auth = world.authorize(giver[0], giver[1], sid)
    with world.tx() as conn:
        world.scheduler.change_schedule(
            conn, sid, ScheduleChange(payment_method_id=giver[1], authorization_id=auth,
                                      amount_cents=Cents(9000)),
            at=world.clock.now(),
        )  # fmt: skip
    assert world.gifts(sid) == [(D, "unknown")]  # in flight: left to finish
    world.clock.advance(FIRST_UNKNOWN_CHECK)
    assert world.resolve().waited == 1
    assert len(_charge_calls(world)) == 1


def test_a_found_failure_that_blocks_a_method_already_blocked(world: World) -> None:
    from giving.contracts.provider import FailureCode

    giver = world.new_giver()
    sid = _unknown(world, Step.TIMEOUT_AFTER_CHARGE, giver=giver)
    with world.tx() as conn:
        conn.execute("update payment_methods set status = 'blocked' where id = %s", (giver[1],))
    payment = world.provider.payments[0]
    payment.status = PaymentStatus.FAILED
    payment.failure_code = FailureCode.PAYMENT_STOPPED
    world.clock.set(world.clock.now() + AFTER_WINDOW)
    world.resolve()
    assert world.gifts(sid) == [(D, "failed")]
    assert world.one("select status from schedules where id = %s", sid) == "blocked"
    assert world.one("select status from payment_methods where id = %s", giver[1]) == "blocked"
    assert len(world.outbox.of(TemplateKind.PAYMENT_METHOD_BLOCKED)) == 1
