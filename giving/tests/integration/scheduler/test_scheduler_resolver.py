# SPDX-License-Identifier: AGPL-3.0-or-later
"""The resolver (decisions D19, D32 and DECISIONS-AFTER-REVIEW 2, 28; ENGINEERING-STANDARDS
M5 and section 4 "every way Stripe can fail": timeout, refusal, slow answer, answer after we
gave up, a clock that disagrees with ours). Several schedules in every pass."""

from __future__ import annotations

import dataclasses
from datetime import date, timedelta

import pytest

from giving.contracts.email import TemplateKind
from giving.contracts.ledger import idempotency_key_for
from giving.contracts.provider import (
    DEFAULT_REPLAY_WINDOW,
    LOOKUP_SLACK,
    NEEDS_PERSON_AFTER,
    LookupResult,
    PaymentLookup,
    PaymentStatus,
    ProviderError,
)
from giving.contracts.scheduler import ADVISORY_TRY_LOCK, LockName, lock_text
from giving.contracts.states import TenantStatus
from giving.contracts.stuck import SET_ASIDE_AFTER_TRIES
from giving.core.errors import NotFound
from giving.core.money import Cents
from giving.db.tx import service_tx
from giving.scheduler import Outcome
from giving.scheduler.charging import FIRST_UNKNOWN_CHECK, UNKNOWN_RECHECK
from giving.scheduler.resolver import ORPHAN_AFTER
from tests.fixtures.factories import insert_attempt, insert_gift
from tests.integration.scheduler.harness import SimulatedCrash, Step, World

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


def _alerts(world: World, code: str) -> list[str]:
    return [
        str(q.params["subject_id"])
        for q in world.outbox.of(TemplateKind.OFFICER_ALERT)
        if q.params["alert"] == code
    ]


def _unknown(world: World, step: Step, **kwargs: object) -> object:
    """A schedule whose charge's answer was lost, run beside a second schedule that is
    charged normally (several schedules in every loop, review L8)."""
    sid = world.schedule(start=D, **kwargs)  # type: ignore[arg-type]
    world.schedule(start=D)
    world.script(sid, step)
    world.run()
    assert world.gifts(sid) == [(D, "unknown")]
    assert _attempt(world, sid)[0] == "unknown"
    return sid


def _method_fails(world: World, monkeypatch: pytest.MonkeyPatch, sid: object) -> None:
    """Reading this schedule's payment method raises, as a broken row or a bug would."""
    method = world.one("select payment_method_id from schedules where id = %s", sid)
    original = world.givers.get_payment_method

    def failing(conn: object, method_id: object) -> object:
        if method_id == method:
            raise NotFound("no such payment method")
        return original(conn, method_id)  # type: ignore[arg-type]

    monkeypatch.setattr(world.givers, "get_payment_method", failing)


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
    assert [c for c in _charge_calls(world) if key in c] == [f"charge_saved:{key}"] * 2
    assert len(world.provider.money_taken(gift)) == 1
    assert world.last_reason(gift) == "resolver_found_payment"
    assert len(world.outbox.of(TemplateKind.GIFT_RECEIPT)) == 2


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
    (gift,) = world.gift_ids(sid)
    assert [c for c in _charge_calls(world) if str(gift) in c] == [
        "charge_saved:" + idempotency_key_for(gift, 1)
    ]
    assert _attempt(world, sid)[2] == started + DEFAULT_REPLAY_WINDOW
    world.clock.set(started + AFTER_WINDOW)
    assert world.resolve().looked_up == 1
    if happened:
        assert world.gifts(sid) == [(D, "succeeded")]  # the money was taken: it is recorded
    else:
        assert world.gifts(sid) == [(D, "failed")]  # never confirmed: never charged again
        assert _attempt(world, sid)[0] == "not_sent"
    assert len([c for c in _charge_calls(world) if str(gift) in c]) == 1


def test_not_found_after_the_window_is_never_confirmed_and_never_charged_again(
    world: World,
) -> None:
    """Decision 2 (R3): not found after the window is a missed gift, never "never sent,
    charge again". The giver and officers are told; the schedule carries on at its next
    date."""
    sid = _unknown(world, Step.TIMEOUT_NO_CHARGE)
    started = world.clock.now()
    world.clock.set(started + AFTER_WINDOW)
    report = world.resolve()
    assert (report.looked_up, report.never_confirmed) == (1, 1)
    (gift,) = world.gift_ids(sid)
    assert world.gifts(sid) == [(D, "failed")]
    assert world.last_reason(gift) == "outcome_never_confirmed"
    assert world.one("select next_attempt_on from gifts where id = %s", gift) is None
    assert [q.params for q in world.outbox.of(TemplateKind.GIFT_NOT_CONFIRMED)] == [
        {"gift_id": str(gift), "attempt_id": world.one(
            "select id::text from gift_attempts where gift_id = %s", gift)}
    ]  # fmt: skip
    assert _alerts(world, "outcome_never_confirmed") == [str(gift)]
    for day in (D + timedelta(days=2), D + timedelta(days=12)):
        world.go_to(day)
        world.run()
    assert world.gifts(sid) == [(D, "failed")]
    assert len([c for c in _charge_calls(world) if str(gift) in c]) == 1
    world.go_to(date(2027, 1, 1))
    world.run()
    assert world.gifts(sid) == [(D, "failed"), (date(2027, 1, 1), "succeeded")]
    world.assert_never_charged_twice()


@pytest.mark.parametrize(
    "skew",
    [timedelta(minutes=-2), timedelta(hours=-5), timedelta(hours=5), timedelta(hours=-47)],
    ids=["ours_2_min_fast", "ours_5_h_fast", "ours_5_h_slow", "ours_47_h_fast"],
)
def test_a_lookup_finds_the_payment_whatever_the_clock_skew(world: World, skew: timedelta) -> None:
    """Review B1: the processor filters on its own clock. With our clock hours apart from
    the processor's, the payment is still found (48 hours of slack) and recorded: never a
    second charge."""
    world.provider.processor_skew = skew
    sid = _unknown(world, Step.TIMEOUT_AFTER_CHARGE)
    started = world.clock.now()
    world.set_switch(recurring=True)  # no replay: only the lookup can find it
    world.clock.set(started + AFTER_WINDOW)
    world.resolve()
    world.set_switch(recurring=False)
    assert world.provider.lookups_asked == [started - LOOKUP_SLACK]
    assert world.gifts(sid) == [(D, "succeeded")]
    for day in (D + timedelta(days=1), D + timedelta(days=2)):
        world.go_to(day)
        world.run()
    (gift,) = world.gift_ids(sid)
    assert len(world.provider.money_taken(gift)) == 1
    world.assert_never_charged_twice()


def test_a_payment_found_after_the_window_is_applied_not_charged_again(world: World) -> None:
    sid = _unknown(world, Step.SLOW)
    world.clock.set(world.clock.now() + AFTER_WINDOW + timedelta(days=1))
    world.resolve()
    assert world.gifts(sid) == [(D, "succeeded")]
    assert len(_charge_calls(world)) == 2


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
    assert world.outbox.alerts() == ["unknown_needs_person"]
    assert world.gifts(sid) == [(D, "unknown")]
    assert len(_charge_calls(world)) == 2


@pytest.mark.parametrize("field", ["amount_cents", "reference", "attempt_reference"])
def test_a_found_payment_that_does_not_match_is_never_applied(world: World, field: str) -> None:
    """Review M4: a payment for another amount, another gift or another attempt is never
    applied; a person decides."""
    sid = _unknown(world, Step.TIMEOUT_AFTER_CHARGE)
    (gift,) = world.gift_ids(sid)
    (payment,) = [p for p in world.provider.payments if p.request.reference == str(gift)]
    wrong = {"amount_cents": 1, "reference": "another-gift",
             "attempt_reference": "another-attempt"}[field]  # fmt: skip

    def found(ref: str, **kwargs: object) -> PaymentLookup:
        # A search that answered with a payment (a processor's mistake, or ours).
        world.provider.calls.append(f"find_payment_for_attempt:{ref}")
        return PaymentLookup(
            LookupResult.FOUND, dataclasses.replace(payment.state(), **{field: wrong})
        )

    world.provider.find_payment_for_attempt = found  # type: ignore[method-assign,assignment]
    world.set_switch(recurring=True)
    world.clock.set(world.clock.now() + AFTER_WINDOW)
    assert world.resolve().needs_person == 1
    assert world.gifts(sid) == [(D, "unknown")]
    assert world.outbox.alerts() == ["unknown_needs_person"]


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
    (gift,) = world.gift_ids(sid)
    (payment,) = [p for p in world.provider.payments if p.request.reference == str(gift)]
    payment.status = payment_status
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


@pytest.mark.parametrize("path", ["lost_again", "never_confirmed", "needs_person"])
def test_each_ending_checks_the_attempt_is_still_unknown(world: World, path: str) -> None:
    sid = _unknown(world, Step.TIMEOUT_NO_CHARGE)
    started = world.clock.now()
    if path == "lost_again":
        world.provider.queue(Step.TIMEOUT_NO_CHARGE)
        world.clock.advance(FIRST_UNKNOWN_CHECK)
    else:
        world.set_switch(recurring=True)
        world.clock.set(
            started + (AFTER_WINDOW if path == "never_confirmed" else NEEDS_PERSON_AFTER)
        )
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
    report = world.resolve()
    assert world.gifts(sid) == [(D, "unknown")]
    assert (report.resolved, report.never_confirmed, report.needs_person) == (0, 0, 0)
    # The gift was left unknown with nothing open (settled behind the resolver's back):
    # only the officers' alert for that (review M2), nothing about the attempt itself.
    (gift,) = world.gift_ids(sid)
    assert report.stranded == 1
    assert _alerts(world, "unknown_needs_person") == [str(gift)]
    assert world.outbox.of(TemplateKind.GIFT_NOT_CONFIRMED) == []


def test_only_scheduled_saved_charges_are_the_resolvers(world: World) -> None:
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


def test_an_attempt_a_dead_run_left_started_is_found_by_the_resolver(world: World) -> None:
    """Review L2: a run that died after writing its attempt; the resolver (every ten
    minutes, every church) marks it unknown after an hour and replays it within the window,
    long before the next day's run would have seen it. A checkout's attempt is never
    touched."""
    sids = [world.schedule(start=D) for _ in range(2)]
    giver_id, _ = world.new_giver()
    with world.tx() as conn:
        page_gift = insert_gift(conn, world.tenant_id, giver_id, world.fund_id, world.clock)
        page = insert_attempt(conn, world.tenant_id, page_gift, world.clock, kind="checkout")
    world.provider.queue(Step.SUCCEED, Step.CRASH_BEFORE_SEND)
    with pytest.raises(SimulatedCrash):
        world.run()
    world.clock.advance(ORPHAN_AFTER - timedelta(minutes=1))
    assert world.resolve().orphans == 0  # a live run may still be answering
    world.clock.advance(timedelta(minutes=2))
    assert world.resolve().orphans == 1
    world.clock.advance(FIRST_UNKNOWN_CHECK)
    assert world.resolve().resolved == 1
    assert all(world.gifts(s) == [(D, "succeeded")] for s in sids)
    assert world.one("select status from gift_attempts where id = %s", page) == "started"
    world.assert_never_charged_twice()


def test_a_checkout_attempt_started_during_a_run_is_left_alone(world: World) -> None:
    """Review M4/M5: the run's orphan sweep is for saved charges only; a giver on a hosted
    page while the run goes is never turned unknown."""
    world.schedule(start=D)
    giver_id, _ = world.new_giver()
    with world.tx() as conn:
        page_gift = insert_gift(conn, world.tenant_id, giver_id, world.fund_id, world.clock)
        page = insert_attempt(conn, world.tenant_id, page_gift, world.clock, kind="checkout")
    world.clock.advance(timedelta(hours=2))
    world.run()
    world.resolve()
    assert world.one("select status from gift_attempts where id = %s", page) == "started"
    assert world.one("select status from gifts where id = %s", page_gift) == "created"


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


def test_an_attempt_that_keeps_failing_is_rescheduled_then_set_aside(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review L1, R2: an attempt whose handling raises is checked again later, not on every
    pass; after its tries it is set aside, alerted once, and skipped. The others in the pass
    are resolved."""
    sid = _unknown(world, Step.TIMEOUT_AFTER_CHARGE)
    healthy = _unknown(world, Step.TIMEOUT_AFTER_CHARGE)
    (gift,) = world.gift_ids(sid)
    attempt = world.one("select id from gift_attempts where gift_id = %s", gift)
    _method_fails(world, monkeypatch, sid)
    world.clock.advance(FIRST_UNKNOWN_CHECK)
    report = world.resolve()
    assert (report.errors, report.resolved) == (1, 1)
    assert world.gifts(healthy) == [(D, "succeeded")]
    assert _attempt(world, sid)[2] == world.clock.now() + UNKNOWN_RECHECK
    assert world.resolve().errors == 0  # not again until its time
    for _ in range(SET_ASIDE_AFTER_TRIES - 1):
        world.clock.advance(UNKNOWN_RECHECK)
        assert world.resolve().errors == 1
    assert _alerts(world, "item_set_aside") == [str(attempt)]
    world.clock.advance(UNKNOWN_RECHECK)
    assert world.resolve().errors == 0  # set aside: skipped
    assert world.gifts(sid) == [(D, "unknown")]


def test_an_old_attempt_that_errors_still_goes_to_a_person(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review L1: "alert after NEEDS_PERSON_AFTER on age alone"."""
    sid = _unknown(world, Step.TIMEOUT_AFTER_CHARGE)
    started = world.clock.now()
    _method_fails(world, monkeypatch, sid)
    world.clock.set(started + NEEDS_PERSON_AFTER)
    assert world.resolve().errors == 1
    assert _attempt(world, sid)[3] is True
    (attempt,) = world.rows("select id from gift_attempts where status = 'unknown'")[0]
    assert _alerts(world, "unknown_needs_person") == [str(attempt)]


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


def test_a_suspended_church_is_resolved_but_never_replayed(world: World) -> None:
    """Decision 28: the resolver visits suspended churches; it never charges for one (no
    replay), but records what the processor already took once the window has passed."""
    sid = _unknown(world, Step.TIMEOUT_AFTER_CHARGE)
    started = world.clock.now()
    with service_tx(world.pool) as conn:
        world.tenancy.set_status(conn, world.tenant_id, TenantStatus.SUSPENDED, at=started)
    world.clock.advance(FIRST_UNKNOWN_CHECK)
    assert world.resolve().waited == 1
    world.clock.set(started + AFTER_WINDOW)
    assert world.resolve().resolved == 1
    assert world.gifts(sid) == [(D, "succeeded")]
    assert len(_charge_calls(world)) == 2  # the two first charges, no replay
    world.go_to(D + timedelta(days=1))
    assert world.run().outcome is Outcome.STOPPED_SWITCH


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
    (gift,) = world.gift_ids(sid)
    (payment,) = [p for p in world.provider.payments if p.request.reference == str(gift)]
    payment.status = PaymentStatus.FAILED
    payment.failure_code = FailureCode.PAYMENT_STOPPED
    world.clock.set(world.clock.now() + AFTER_WINDOW)
    world.resolve()
    assert world.gifts(sid) == [(D, "failed")]
    assert world.one("select status from schedules where id = %s", sid) == "blocked"
    assert world.one("select status from payment_methods where id = %s", giver[1]) == "blocked"
    assert len(world.outbox.of(TemplateKind.PAYMENT_METHOD_BLOCKED)) == 1
    assert _alerts(world, "gift_failed_final") == [str(gift)]


def test_a_replay_whose_payment_is_not_the_one_asked_for_goes_to_a_person(world: World) -> None:
    """Decision 6: a replayed success is read back like a first answer, and never applied
    if the payment is not exactly ours."""
    sid = _unknown(world, Step.TIMEOUT_AFTER_CHARGE)
    world.provider.fetches.append(lambda s: dataclasses.replace(s, amount_cents=Cents(1)))
    world.clock.advance(FIRST_UNKNOWN_CHECK)
    report = world.resolve()
    assert (report.replayed, report.needs_person, report.resolved) == (1, 1, 0)
    assert world.gifts(sid) == [(D, "unknown")]
    assert _attempt(world, sid)[3] is True


def test_an_attempt_that_errors_but_was_settled_meanwhile_is_not_touched(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    sid = _unknown(world, Step.TIMEOUT_AFTER_CHARGE)

    def settle_then_fail(conn: object, gift_id: object) -> object:
        with world.tx() as other:  # a webhook settles it, then this read breaks
            other.execute(
                "update gift_attempts set status = 'failed', failure_code = 'other',"
                " finished_at = %s, next_check_at = null where status = 'unknown'",
                (world.clock.now(),),
            )
        raise NotFound("no such gift")

    monkeypatch.setattr(world.ledger, "get_gift", settle_then_fail)
    world.clock.advance(FIRST_UNKNOWN_CHECK)
    assert world.resolve().errors == 1
    assert _attempt(world, sid)[:2] == ("failed", 1)  # no check counted on a settled attempt
