# SPDX-License-Identifier: AGPL-3.0-or-later
"""Declines, retries, blocked methods, an unreachable processor and the M9 re-check at
charge time (PLAN 4.2 "Retries"; ENGINEERING-STANDARDS M9)."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from giving.contracts.email import TemplateKind
from giving.contracts.ledger import Cadence
from giving.contracts.provider import FailureCode
from giving.core.ids import ProviderAccountId
from giving.scheduler import Outcome
from tests.integration.scheduler.harness import Scripted, Step, World, make_world

D = date(2026, 12, 1)
F = FailureCode


def _decline(code: FailureCode) -> Scripted:
    return Scripted(Step.DECLINE, code)


def _attempts(world: World, gift_id: object) -> list[tuple[int, str, str | None]]:
    return [
        (r[0], r[1], r[2])
        for r in world.rows(
            "select attempt_no, status, failure_code from gift_attempts where gift_id = %s"
            " order by attempt_no",
            gift_id,
        )
    ]


def _alerts(world: World, code: str) -> list[str]:
    return [
        str(q.params["subject_id"])
        for q in world.outbox.of(TemplateKind.OFFICER_ALERT)
        if q.params["alert"] == code
    ]


def _next_attempt(world: World, gift_id: object) -> date | None:
    value: date | None = world.one("select next_attempt_on from gifts where id = %s", gift_id)
    return value


def test_a_card_soft_decline_is_tried_on_days_1_3_and_5_then_no_more(world: World) -> None:
    sid = world.schedule(start=D)
    world.provider.queue(*[_decline(F.INSUFFICIENT_FUNDS)] * 4)
    world.run()
    (gift,) = world.gift_ids(sid)
    expected_days = [D + timedelta(days=1), D + timedelta(days=4), D + timedelta(days=9)]
    for n, day in enumerate(expected_days, start=1):
        assert _next_attempt(world, gift) == day
        world.go_to(day - timedelta(days=1))
        world.run()  # not yet
        assert len(_attempts(world, gift)) == n
        world.go_to(day)
        world.run()
        assert len(_attempts(world, gift)) == n + 1
    assert _next_attempt(world, gift) is None
    assert world.gifts(sid) == [(D, "failed")]
    assert [a[1] for a in _attempts(world, gift)] == ["failed"] * 4
    # An email after every failure, each about its own attempt; the officers are told once
    # the gift will not be tried again (R1).
    assert len(world.outbox.of(TemplateKind.GIFT_FAILED)) == 4
    assert _alerts(world, "gift_failed_final") == [str(gift)]
    world.go_to(D + timedelta(days=20))
    world.run()
    assert len(_attempts(world, gift)) == 4


def test_a_bank_debit_is_retried_only_for_insufficient_funds_at_most_twice(world: World) -> None:
    poor = world.schedule(start=D, kind="bank")
    other = world.schedule(start=D, kind="bank")
    # The run's order is by id; script by asking which gift a charge is for.
    gifts: dict[str, Scripted] = {}
    for sid, scripted in ((poor, _decline(F.INSUFFICIENT_FUNDS)), (other, _decline(F.OTHER))):
        gifts[str(sid)] = scripted
    world.provider.queue(_decline(F.INSUFFICIENT_FUNDS), _decline(F.INSUFFICIENT_FUNDS))
    world.run()
    failed = [world.gift_ids(s)[0] for s in (poor, other)]
    assert all(_next_attempt(world, g) == D + timedelta(days=3) for g in failed)
    world.go_to(D + timedelta(days=3))
    world.provider.queue(_decline(F.INSUFFICIENT_FUNDS), Step.PROCESSING)
    world.run()
    statuses = sorted(world.gifts(s)[0][1] for s in (poor, other))
    assert statuses == ["failed", "processing"]
    (still,) = [g for g in failed if world.one("select status from gifts where id = %s", g) ==
                "failed"]  # fmt: skip
    assert _next_attempt(world, still) == D + timedelta(days=8)
    world.go_to(D + timedelta(days=8))
    world.provider.queue(_decline(F.INSUFFICIENT_FUNDS))
    world.run()
    assert len(_attempts(world, still)) == 3
    assert _next_attempt(world, still) is None


@pytest.mark.parametrize(
    ("kind", "code"),
    [("bank", F.GENERIC_DECLINE), ("card", F.INCORRECT_DETAILS), ("card", F.OTHER)],
)
def test_a_failure_that_allows_no_retry_ends_the_gift(
    world: World, kind: str, code: FailureCode
) -> None:
    sid = world.schedule(start=D, kind=kind)
    world.provider.queue(_decline(code))
    world.run()
    (gift,) = world.gift_ids(sid)
    assert _next_attempt(world, gift) is None
    assert world.one("select status from schedules where id = %s", sid) == "active"
    assert len(world.outbox.of(TemplateKind.GIFT_FAILED)) == 1
    assert _alerts(world, "gift_failed_final") == [str(gift)]  # R1


def test_an_authentication_request_off_session_fails_the_gift_without_retry(world: World) -> None:
    sid = world.schedule(start=D)
    world.provider.queue(Step.REQUIRES_ACTION)
    world.run()
    (gift,) = world.gift_ids(sid)
    assert world.gifts(sid) == [(D, "failed")]
    assert _attempts(world, gift) == [(1, "requires_action", "authentication_required")]
    assert _next_attempt(world, gift) is None
    assert world.outbox.of(TemplateKind.GIFT_FAILED)[0].params["failure_code"] == (
        "authentication_required"
    )


@pytest.mark.parametrize(
    "code",
    [F.PAYMENT_STOPPED, F.AUTHORIZATION_REVOKED, F.ACCOUNT_CLOSED, F.EXPIRED_CARD,
     F.LOST_OR_STOLEN, F.DEBIT_NOT_AUTHORIZED],
)  # fmt: skip
def test_a_stop_or_revoke_blocks_the_method_and_every_schedule_on_it(
    world: World, code: FailureCode
) -> None:
    giver = world.new_giver()
    first = world.schedule(start=D, giver=giver)
    paused = world.schedule(start=D + timedelta(days=2), giver=giver)
    with world.tx() as conn:
        world.scheduler.pause_schedule(conn, paused, at=world.clock.now())
    unrelated = world.schedule(start=D + timedelta(days=2))
    world.provider.queue(_decline(code))
    world.run()
    (gift,) = world.gift_ids(first)
    assert _next_attempt(world, gift) is None
    assert world.one("select status from payment_methods where id = %s", giver[1]) == "blocked"
    for sid in (first, paused):
        assert world.one("select status from schedules where id = %s", sid) == "blocked"
        assert (
            world.one(
                "select a.revoked_reason_code from schedules s join authorizations a"
                " on a.id = s.authorization_id where s.id = %s",
                sid,
            )
            == "payment_method_blocked"
        )
    assert world.one("select status from schedules where id = %s", unrelated) == "active"
    blocked = world.outbox.of(TemplateKind.PAYMENT_METHOD_BLOCKED)
    assert [q.params for q in blocked] == [
        {"payment_method_id": str(giver[1]), "failure_code": code.value}
    ]
    # Never tried again, and the blocked schedules are not charged.
    world.go_to(D + timedelta(days=10))
    world.run()
    assert world.gifts(paused) == []
    assert len(_attempts(world, gift)) == 1


def test_a_retry_waiting_on_a_method_that_is_then_blocked_is_cancelled(world: World) -> None:
    giver = world.new_giver()
    soft = world.schedule(start=D, giver=giver)
    hard = world.schedule(start=D + timedelta(days=1), giver=giver)
    world.provider.queue(_decline(F.INSUFFICIENT_FUNDS))
    world.run()
    (soft_gift,) = world.gift_ids(soft)
    assert _next_attempt(world, soft_gift) == D + timedelta(days=1)
    # Tomorrow: the retry runs first (stopped payment), then the other schedule is blocked.
    world.go_to(D + timedelta(days=1))
    world.provider.queue(_decline(F.PAYMENT_STOPPED))
    world.run()
    assert world.gifts(soft) == [(D, "failed")]
    assert world.gifts(hard) == []
    assert world.one("select status from schedules where id = %s", hard) == "blocked"


def test_a_bank_debit_on_its_way_is_left_processing(world: World) -> None:
    sid = world.schedule(start=D, kind="bank")
    world.provider.queue(Step.PROCESSING)
    world.run()
    (gift,) = world.gift_ids(sid)
    assert world.gifts(sid) == [(D, "processing")]
    assert _attempts(world, gift) == [(1, "processing", None)]
    world.clock.advance(timedelta(hours=1))
    world.run()
    assert len(world.provider.payments) == 1


def test_a_retry_is_not_charged_once_the_schedule_is_paused(world: World) -> None:
    sid = world.schedule(start=D)
    world.provider.queue(_decline(F.TRY_AGAIN_LATER))
    world.run()
    (gift,) = world.gift_ids(sid)
    with world.tx() as conn:
        world.scheduler.pause_schedule(conn, sid, at=world.clock.now())
    world.go_to(D + timedelta(days=1))
    world.run()
    assert world.gifts(sid) == [(D, "cancelled")]
    assert (
        world.one(
            "select reason_code from gift_events where gift_id = %s order by seq desc limit 1", gift
        )
        == "not_wanted_at_charge_time"
    )
    assert len(_attempts(world, gift)) == 1


def test_a_retry_on_an_account_no_longer_active_is_cancelled(world: World) -> None:
    sid = world.schedule(start=D)
    world.provider.queue(_decline(F.TRY_AGAIN_LATER))
    world.run()
    import uuid

    world.factory.account_id = ProviderAccountId(uuid.uuid4())  # the church changed accounts
    world.go_to(D + timedelta(days=1))
    world.run()
    assert world.gifts(sid) == [(D, "cancelled")]


def test_a_retry_that_would_pass_the_ceiling_waits(world: World) -> None:
    w = make_world(world.pool, world.clock, ceiling_cents=6000)
    sid = w.schedule(start=D, amount=5000)
    w.provider.queue(_decline(F.TRY_AGAIN_LATER))
    w.run()
    other = w.schedule(start=D + timedelta(days=1), amount=5000)
    w.go_to(D + timedelta(days=1))
    w.provider.queue(Step.SUCCEED)
    report = w.run()
    # The retry went first and used the day; the new gift was over the ceiling.
    assert report.outcome is Outcome.STOPPED_CEILING
    assert w.gifts(sid) == [(D, "succeeded")]
    assert w.gifts(other) == [(D + timedelta(days=1), "cancelled")]


def test_a_retry_that_would_pass_the_ceiling_stays_due(world: World) -> None:
    w = make_world(world.pool, world.clock, ceiling_cents=6000)
    sid = w.schedule(start=D, amount=5500)
    w.provider.queue(_decline(F.TRY_AGAIN_LATER))
    w.run()
    (gift,) = w.gift_ids(sid)
    # An earlier run today already asked for $10.
    w.go_to(D + timedelta(days=1))
    with w.tx() as conn:
        conn.execute(
            "insert into scheduler_runs (tenant_id, run_date, started_at, finished_at, outcome,"
            " total_cents) values (%s, %s, %s, %s, 'completed', 1000)",
            (w.tenant_id, D + timedelta(days=1), w.clock.now(), w.clock.now()),
        )
    w.clock.advance(timedelta(minutes=1))
    assert w.run().outcome is Outcome.STOPPED_CEILING
    assert _next_attempt(w, gift) == D + timedelta(days=1)
    assert len(_attempts(w, gift)) == 1
    assert len(w.outbox.of(TemplateKind.OFFICER_ALERT)) == 1
    w.go_to(D + timedelta(days=2))
    w.run()
    assert w.gifts(sid) == [(D, "succeeded")]


def test_an_unreachable_processor_stops_the_run_and_the_gifts_wait(world: World) -> None:
    sids = [world.schedule(start=D) for _ in range(3)]
    world.provider.queue(Step.UNAVAILABLE)
    report = world.run()
    assert report.outcome is Outcome.FAILED
    assert report.error_code == "provider_unavailable"
    made = [s for s in sids if world.gifts(s)]
    assert len(made) == 1
    (gift,) = world.gift_ids(made[0])
    assert world.gifts(made[0]) == [(D, "created")]
    assert _attempts(world, gift) == [(1, "not_sent", None)]
    # The rest were not touched and are still due.
    for sid in set(sids) - set(made):
        assert world.one("select next_due_date from schedules where id = %s", sid) == D
    # The processor is back an hour later: everything is charged once.
    world.clock.advance(timedelta(hours=1))
    assert world.run().outcome is Outcome.COMPLETED
    for sid in sids:
        assert world.gifts(sid) == [(D, "succeeded")]
    assert [a[0] for a in _attempts(world, gift)] == [1, 2]
    world.assert_never_charged_twice()


def test_a_refused_request_is_never_sent_and_the_run_goes_on(world: World) -> None:
    sids = [world.schedule(start=D) for _ in range(2)]
    world.provider.queue(Step.REFUSED)
    assert world.run().outcome is Outcome.COMPLETED
    assert sorted(world.gifts(s)[0][1] for s in sids) == ["created", "succeeded"]
    world.go_to(D + timedelta(days=1))
    world.run()
    assert [world.gifts(s)[0][1] for s in sids] == ["succeeded", "succeeded"]


def test_a_gift_never_sent_for_days_is_not_charged_late(world: World) -> None:
    sid = world.schedule(start=D)
    world.provider.queue(Step.REFUSED)
    world.run()
    world.go_to(D + timedelta(days=4))
    world.run()
    assert world.gifts(sid) == [(D, "cancelled")]
    assert world.provider.payments == []
    assert [q.params["day"] for q in world.outbox.of(TemplateKind.GIFT_SKIPPED)] == [D.isoformat()]


def test_a_gift_never_sent_too_many_times_is_given_up(world: World) -> None:
    sid = world.schedule(start=D)
    world.provider.queue(Step.REFUSED, Step.REFUSED, Step.REFUSED)
    for hour in range(4):
        world.go_to(D, 9 + hour)
        world.run()
    (gift,) = world.gift_ids(sid)
    assert [a[1] for a in _attempts(world, gift)] == ["not_sent"] * 3
    assert world.gifts(sid) == [(D, "cancelled")]


def test_a_retry_whose_request_is_refused_is_tried_the_next_day(world: World) -> None:
    sid = world.schedule(start=D)
    world.provider.queue(_decline(F.TRY_AGAIN_LATER), Step.UNAVAILABLE)
    world.run()
    (gift,) = world.gift_ids(sid)
    world.go_to(D + timedelta(days=1))
    world.run()
    assert _next_attempt(world, gift) == D + timedelta(days=2)
    world.go_to(D + timedelta(days=2))
    world.run()
    assert world.gifts(sid) == [(D, "succeeded")]


def test_one_bad_schedule_does_not_stop_the_others(world: World) -> None:
    sids = [world.schedule(start=D) for _ in range(3)]
    world.ledger.fail_on["create_gift"] = 2  # the second gift's write is refused
    report = world.run()
    assert report.outcome is Outcome.FAILED
    assert report.error_code == "item_failed"
    assert sorted(len(world.gifts(s)) for s in sids) == [0, 1, 1]
    # The refused one rolled back whole: still due, charged by the next run.
    world.clock.advance(timedelta(hours=1))
    world.run()
    assert all(world.gifts(s) == [(D, "succeeded")] for s in sids)


def test_an_unexpected_error_outside_any_item_marks_the_run_failed_and_is_raised(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    import giving.scheduler.runner as runner

    world.schedule(start=D)

    def broken(conn: object) -> list[object]:
        raise RuntimeError("bug")

    with monkeypatch.context() as patch:
        patch.setattr(runner.repo, "waiting_gifts", broken)
        with pytest.raises(RuntimeError):
            world.run()
    assert world.one("select outcome, error_code from scheduler_runs") == (
        "failed",
        "error.runtimeerror",
    )
    # The lock and the run row were let go: the next run works.
    world.clock.advance(timedelta(minutes=5))
    assert world.run().outcome is Outcome.COMPLETED


def test_an_unexpected_error_in_one_item_marks_the_run_failed_and_sets_it_down(
    world: World,
) -> None:
    """Hardening fix A item 8 (R2 F5): any error of one item, a bug included, is that item's
    alone: it is recorded in ``stuck_items``, the run goes on and reports itself failed."""
    world.schedule(start=D)

    def broken() -> None:
        raise RuntimeError("bug")

    world.provider.before_call = broken
    report = world.run()
    assert (report.outcome, report.error_code) == (Outcome.FAILED, "item_failed")
    assert world.one("select outcome, error_code from scheduler_runs") == (
        "failed",
        "item_failed",
    )
    assert world.one("select last_error_code from stuck_items") == "error.runtimeerror"
    # The lock and the run row were let go: the next run works and finds the attempt.
    world.provider.before_call = None
    world.clock.advance(timedelta(minutes=5))
    assert world.run().outcome is Outcome.COMPLETED


@pytest.mark.parametrize("what", ["method_blocked", "authorization_revoked"])
def test_a_schedule_whose_method_became_unusable_is_blocked_not_charged(
    world: World, what: str
) -> None:
    giver = world.new_giver()
    sid = world.schedule(start=D, giver=giver)
    later = world.schedule(start=D + timedelta(days=5), giver=giver)
    with world.tx() as conn:
        if what == "method_blocked":
            conn.execute("update payment_methods set status = 'blocked' where id = %s", (giver[1],))
        else:
            conn.execute(
                "update authorizations set revoked_at = %s, revoked_reason_code = 'giver_stopped'"
                " where schedule_id = %s",
                (world.clock.now(), sid),
            )
    world.run()
    assert world.gifts(sid) == []
    assert world.one("select status from schedules where id = %s", sid) == "blocked"
    assert world.provider.calls == []
    # Review M3: blocked properly, never silently: the authorization revoked, and the giver
    # told (the method's email, or the skipped date when only the authorization ended).
    assert world.one(
        "select revoked_at is not null from authorizations where schedule_id = %s", sid
    )
    if what == "method_blocked":
        assert world.one("select status from schedules where id = %s", later) == "blocked"
        assert [q.params for q in world.outbox.of(TemplateKind.PAYMENT_METHOD_BLOCKED)] == [
            {"payment_method_id": str(giver[1]), "failure_code": "other"}
        ]
        assert world.outbox.of(TemplateKind.GIFT_SKIPPED) == []
    else:
        assert world.one("select status from schedules where id = %s", later) == "active"
        assert len(world.outbox.of(TemplateKind.GIFT_SKIPPED)) == 1
    assert _alerts(world, "gift_skipped") == [str(sid)]


@pytest.mark.parametrize("what", ["disabled", "no_customer"])
def test_a_giver_who_cannot_be_charged_has_the_date_skipped(world: World, what: str) -> None:
    giver = world.new_giver()
    sid = world.schedule(start=D, giver=giver, cadence=Cadence.WEEKLY)
    with world.tx() as conn:
        if what == "disabled":
            conn.execute("update givers set status = 'disabled' where id = %s", (giver[0],))
        else:
            conn.execute(
                "update givers set processor_customer_ref = null where id = %s", (giver[0],)
            )
    world.run()
    assert world.gifts(sid) == []
    assert world.one("select status, next_due_date from schedules where id = %s", sid) == (
        "active",
        D + timedelta(days=7),
    )
    # Skipped and told (R1): the officers always; the giver unless no longer active.
    assert _alerts(world, "gift_skipped") == [str(sid)]
    assert len(world.outbox.of(TemplateKind.GIFT_SKIPPED)) == (0 if what == "disabled" else 1)


def test_a_gift_listed_for_the_run_but_settled_since_is_left_alone(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from giving.scheduler import repository as repo

    sid = world.schedule(start=D)
    world.run()
    (gift,) = world.gift_ids(sid)
    # A stale listing names a gift that is no longer waiting or due for a retry.
    monkeypatch.setattr(repo, "waiting_gifts", lambda conn: [gift])
    monkeypatch.setattr(repo, "retries_due", lambda conn, day: [gift])
    world.clock.advance(timedelta(hours=1))
    assert world.run().outcome is Outcome.COMPLETED
    assert len(world.provider.payments) == 1
    assert world.gifts(sid) == [(D, "succeeded")]
