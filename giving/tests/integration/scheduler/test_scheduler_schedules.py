# SPDX-License-Identifier: AGPL-3.0-or-later
"""A schedule's life: set up, activate, pause, resume, change, block, cancel (PLAN 4.2 and
6.4: "Pause, resume, change amount, change date, cancel on the due day, cancel while a bank
gift is on its way"; "A card replaced by the bank carries on")."""

from __future__ import annotations

from datetime import date, timedelta

import psycopg
import pytest

from giving.contracts.email import TemplateKind
from giving.contracts.ledger import Cadence
from giving.contracts.provider import FailureCode, MethodKind
from giving.contracts.scheduler import NewSchedule
from giving.contracts.settings import STANDARD_CARD_RATE
from giving.core.errors import Conflict, InvalidInput, NotFound
from giving.core.money import Cents
from giving.scheduler import ScheduleChange
from tests.integration.scheduler.harness import Scripted, Step, World, make_world

D = date(2026, 12, 1)


def _status(world: World, sid: object) -> str:
    value: str = world.one("select status from schedules where id = %s", sid)
    return value


def _next(world: World, sid: object) -> date:
    value: date = world.one("select next_due_date from schedules where id = %s", sid)
    return value


def _new(world: World, **overrides: object) -> NewSchedule:
    giver_id, _ = world.new_giver()
    values: dict[str, object] = {
        "giver_id": giver_id,
        "fund_id": world.fund_id,
        "amount_cents": Cents(2500),
        "cadence": Cadence.MONTHLY,
        "start_date": D,
        "anchor_day_1": 1,
    }
    values.update(overrides)
    return NewSchedule(**values)  # type: ignore[arg-type]


# --- set up ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "overrides",
    [
        {"amount_cents": Cents(0)},
        {"fee_cover_cents": Cents(2600)},
        {"fee_cover_cents": Cents(100)},  # no rate or method
        {"fee_cover_cents": Cents(100), "fee_rate": STANDARD_CARD_RATE},  # no method
        {"anchor_day_1": None},
        {"cadence": Cadence.WEEKLY},  # the weekly anchor must be the start's weekday
        {"start_date": D - timedelta(days=1), "anchor_day_1": 30},
        # Review L3: a start date off the rule (monthly on the 15th starting the 14th).
        {"start_date": date(2026, 12, 14), "anchor_day_1": 15},
        {"cadence": Cadence.SEMIMONTHLY, "start_date": date(2026, 12, 2), "anchor_day_2": 16},
        # Review L4: a start more than a year ahead; an amount outside the church's limits.
        {"start_date": date(2027, 12, 3), "anchor_day_1": 3},
        {"amount_cents": Cents(499)},
        {"amount_cents": Cents(1_000_001)},
    ],
)
def test_a_schedule_that_does_not_add_up_is_refused(
    world: World, overrides: dict[str, object]
) -> None:
    with world.tx() as conn, pytest.raises(InvalidInput):
        world.scheduler.create_pending_schedule(
            conn, _new(world, **overrides), at=world.clock.now()
        )


@pytest.mark.parametrize(
    "overrides",
    [
        {"start_date": date(2027, 2, 28), "anchor_day_1": 31},  # the 31st's February date
        {"cadence": Cadence.SEMIMONTHLY, "start_date": date(2026, 12, 16), "anchor_day_2": 16},
        # Nearly a year ahead, on the rule (the 1st). Not the last day allowed: that is
        # 2027-12-02, a year and a day (R1 defect note; tests/mutation_found/
        # test_scheduler_schedule_rules.py tests the edge itself).
        {"start_date": date(2027, 12, 1)},
        {"amount_cents": Cents(500)},
    ],
)
def test_a_schedule_on_its_rule_within_a_year_and_its_limits_is_accepted(
    world: World, overrides: dict[str, object]
) -> None:
    with world.tx() as conn:
        world.scheduler.create_pending_schedule(
            conn, _new(world, **overrides), at=world.clock.now()
        )


def test_a_covered_fee_is_charged_with_the_gift(world: World) -> None:
    sid = world.schedule(start=D, amount=5000, fee_cover=176)
    world.run()
    assert world.provider.payments[0].request.amount_cents == 5176
    assert world.one(
        "select amount_cents, fee_cover_cents, fee_rate_pct_bp, method_kind from gifts"
        " where schedule_id = %s",
        sid,
    ) == (5000, 176, 290, "card")


def test_activation_happens_once_and_tells_the_giver_once(world: World) -> None:
    giver_id, pm = world.new_giver()
    with world.tx() as conn:
        sid = world.scheduler.create_pending_schedule(conn, _new(world, giver_id=giver_id),
                                                      at=world.clock.now())  # fmt: skip
    auth = world.authorize(giver_id, pm, sid)
    for _ in range(2):  # the return page and the webhook, either order
        with world.tx() as conn:
            world.scheduler.activate_schedule(
                conn, sid, payment_method_id=pm, authorization_id=auth,
                first_gift_taken=False, at=world.clock.now(),
            )  # fmt: skip
    assert _status(world, sid) == "active"
    assert [q.params for q in world.outbox.of(TemplateKind.SCHEDULE_CONFIRMATION)] == [
        {"schedule_id": str(sid), "authorization_id": str(auth)}
    ]
    other_auth = world.authorize(giver_id, pm, sid)
    with world.tx() as conn, pytest.raises(Conflict):
        world.scheduler.activate_schedule(
            conn, sid, payment_method_id=pm, authorization_id=other_auth,
            first_gift_taken=False, at=world.clock.now(),
        )  # fmt: skip


def test_activation_needs_this_schedules_own_authorization(world: World) -> None:
    giver = world.new_giver()
    a = world.schedule(start=D, giver=giver)
    a_auth = world.one("select authorization_id from schedules where id = %s", a)
    with world.tx() as conn:
        b = world.scheduler.create_pending_schedule(conn, _new(world, giver_id=giver[0]),
                                                    at=world.clock.now())  # fmt: skip
    with world.tx() as conn, pytest.raises(psycopg.errors.RaiseException):
        world.scheduler.activate_schedule(
            conn, b, payment_method_id=giver[1], authorization_id=a_auth,
            first_gift_taken=False, at=world.clock.now(),
        )  # fmt: skip


def test_another_churchs_schedule_is_not_found(world: World) -> None:
    other = make_world(world.pool, world.clock)
    theirs = other.schedule(start=D)
    with world.tx() as conn, pytest.raises(NotFound):
        world.scheduler.pause_schedule(conn, theirs, at=world.clock.now())
    with world.tx() as conn, pytest.raises(NotFound):
        world.scheduler.cancel_schedule(conn, theirs, at=world.clock.now())
    world.run()
    assert other.gifts(theirs) == []


# --- pause and resume --------------------------------------------------------------------------


def test_pause_and_resume_skip_the_dates_in_between(world: World) -> None:
    sid = world.schedule(start=D, cadence=Cadence.WEEKLY)
    world.run()
    for _ in range(2):  # pausing twice is harmless
        with world.tx() as conn:
            world.scheduler.pause_schedule(conn, sid, at=world.clock.now())
    assert _status(world, sid) == "paused"
    world.go_to(D + timedelta(days=7))
    world.run()
    world.go_to(D + timedelta(days=17))
    for _ in range(2):
        with world.tx() as conn:
            world.scheduler.resume_schedule(conn, sid, at=world.clock.now())
    assert _status(world, sid) == "active"
    assert _next(world, sid) == D + timedelta(days=21)
    world.go_to(D + timedelta(days=21))
    world.run()
    assert world.gifts(sid) == [(D, "succeeded"), (D + timedelta(days=21), "succeeded")]


def test_the_fund_of_an_active_or_paused_schedule_is_not_archived(world: World) -> None:
    """Decision 34 in the real ledger (join note item 6): a live repeating gift keeps its fund
    open, whether it is active or paused; once it is cancelled the fund may close."""
    sid = world.schedule(start=D)
    for step in ("active", "paused"):
        if step == "paused":
            with world.tx() as conn:
                world.scheduler.pause_schedule(conn, sid, at=world.clock.now())
        assert _status(world, sid) == step
        with world.tx() as conn, pytest.raises(Conflict, match="live repeating"):
            world.stack.ledger.archive_fund(conn, world.fund_id, at=world.clock.now())
    with world.tx() as conn:
        world.scheduler.cancel_schedule(conn, sid, at=world.clock.now())
        world.stack.ledger.archive_fund(conn, world.fund_id, at=world.clock.now())
        assert world.stack.ledger.list_funds(conn) == []


def test_resuming_on_a_day_already_charged_does_not_charge_it_again(world: World) -> None:
    sid = world.schedule(start=D, cadence=Cadence.WEEKLY)
    world.run()
    with world.tx() as conn:
        world.scheduler.pause_schedule(conn, sid, at=world.clock.now())
        world.scheduler.resume_schedule(conn, sid, at=world.clock.now())
    assert _next(world, sid) == D + timedelta(days=7)
    world.clock.advance(timedelta(hours=1))
    world.run()
    assert len(world.gifts(sid)) == 1


def test_only_an_active_schedule_pauses_and_only_a_paused_one_resumes(world: World) -> None:
    giver_id, _ = world.new_giver()
    with world.tx() as conn:
        pending = world.scheduler.create_pending_schedule(
            conn, _new(world, giver_id=giver_id), at=world.clock.now()
        )
    with world.tx() as conn, pytest.raises(Conflict):
        world.scheduler.pause_schedule(conn, pending, at=world.clock.now())
    with world.tx() as conn, pytest.raises(Conflict):
        world.scheduler.resume_schedule(conn, pending, at=world.clock.now())


# --- cancel --------------------------------------------------------------------------------------


def test_cancel_on_the_due_day_after_the_charge(world: World) -> None:
    sid = world.schedule(start=D)
    world.run()
    for _ in range(2):  # cancelling twice is harmless
        with world.tx() as conn:
            world.scheduler.cancel_schedule(conn, sid, at=world.clock.now())
    assert _status(world, sid) == "cancelled"
    assert (
        world.one(
            "select a.revoked_reason_code from schedules s join authorizations a"
            " on a.id = s.authorization_id where s.id = %s",
            sid,
        )
        == "schedule_cancelled"
    )
    assert len(world.outbox.of(TemplateKind.SCHEDULE_CANCELLED)) == 1
    world.go_to(date(2027, 1, 1))
    world.run()
    assert world.gifts(sid) == [(D, "succeeded")]
    with world.tx() as conn, pytest.raises(Conflict):
        world.scheduler.resume_schedule(conn, sid, at=world.clock.now())


def test_cancel_stops_a_waiting_retry_but_not_a_bank_debit_on_its_way(world: World) -> None:
    giver = world.new_giver(kind="bank")
    on_its_way = world.schedule(start=D, kind="bank", giver=giver)
    retrying = world.schedule(start=D, kind="bank")
    world.provider.queue(
        Scripted(Step.PROCESSING), Scripted(Step.DECLINE, FailureCode.INSUFFICIENT_FUNDS)
    )
    world.run()
    by_status = {world.gifts(s)[0][1]: s for s in (on_its_way, retrying)}
    for sid in by_status.values():
        with world.tx() as conn:
            world.scheduler.cancel_schedule(conn, sid, at=world.clock.now())
    assert world.gifts(by_status["processing"]) == [(D, "processing")]
    assert world.gifts(by_status["failed"]) == [(D, "cancelled")]
    world.go_to(D + timedelta(days=3))
    world.run()
    assert len(world.provider.payments) == 2


def test_cancelling_a_schedule_never_set_up_sends_nothing(world: World) -> None:
    giver_id, _ = world.new_giver()
    with world.tx() as conn:
        sid = world.scheduler.create_pending_schedule(conn, _new(world, giver_id=giver_id),
                                                      at=world.clock.now())  # fmt: skip
        world.scheduler.cancel_schedule(conn, sid, at=world.clock.now())
    assert _status(world, sid) == "cancelled"
    assert world.outbox.sent == []


# --- block ---------------------------------------------------------------------------------------


def test_blocking_a_method_blocks_each_schedule_on_it_and_no_other(world: World) -> None:
    giver = world.new_giver()
    sids = sorted([world.schedule(start=D + timedelta(days=1), giver=giver) for _ in range(3)])
    other = world.schedule(start=D + timedelta(days=1))
    with world.tx() as conn:
        blocked = world.scheduler.block_schedules_using(conn, giver[1], at=world.clock.now())
    assert blocked == sids
    assert [_status(world, s) for s in sids] == ["blocked"] * 3
    assert _status(world, other) == "active"
    with world.tx() as conn:
        assert world.scheduler.block_schedules_using(conn, giver[1], at=world.clock.now()) == []


# --- change --------------------------------------------------------------------------------------


def _change(world: World, sid: object, **values: object) -> None:
    with world.tx() as conn:
        world.scheduler.change_schedule(conn, sid, ScheduleChange(**values), at=world.clock.now())  # type: ignore[arg-type]


def test_a_new_amount_needs_a_new_authorization_and_applies_from_the_next_date(
    world: World,
) -> None:
    giver = world.new_giver()
    sid = world.schedule(start=D, giver=giver)
    world.run()
    old_auth = world.one("select authorization_id from schedules where id = %s", sid)
    new_auth = world.authorize(giver[0], giver[1], sid)
    _change(world, sid, payment_method_id=giver[1], authorization_id=new_auth,
            amount_cents=Cents(7500))  # fmt: skip
    assert world.one("select revoked_reason_code from authorizations where id = %s", old_auth) == (
        "giver_changed_gift"
    )
    assert _next(world, sid) == date(2027, 1, 1)  # today's gift is not charged again
    assert [q.params["authorization_id"] for q in world.outbox.of(TemplateKind.SCHEDULE_CHANGED)
            ] == [str(new_auth)]  # fmt: skip
    world.go_to(date(2027, 1, 1))
    world.run()
    assert [p.request.amount_cents for p in world.provider.payments] == [5000, 7500]


def test_a_card_replaced_by_a_bank_account_carries_on(world: World) -> None:
    giver = world.new_giver()
    sid = world.schedule(start=D, giver=giver)
    world.provider.queue(Scripted(Step.DECLINE, FailureCode.EXPIRED_CARD))
    world.run()
    assert _status(world, sid) == "blocked"
    bank = world.new_method(giver[0], kind="bank")
    auth = world.authorize(giver[0], bank, sid, "bank")
    world.go_to(D + timedelta(days=3))
    _change(world, sid, payment_method_id=bank, authorization_id=auth, amount_cents=Cents(5000))
    assert _status(world, sid) == "active"
    assert (
        world.one(
            "select a.revoked_reason_code from authorizations a where a.schedule_id = %s"
            " and a.payment_method_id = %s",
            sid,
            giver[1],
        )
        == "payment_method_blocked"
    )
    world.go_to(date(2027, 1, 1))
    world.provider.queue(Step.PROCESSING)
    world.run()
    assert world.gifts(sid)[-1] == (date(2027, 1, 1), "processing")
    assert world.provider.payments[-1].request.method_kind is MethodKind.BANK
    assert world.provider.payments[-1].request.mandate_ref is not None


def test_changing_only_the_method_keeps_a_paused_schedule_paused(world: World) -> None:
    giver = world.new_giver()
    sid = world.schedule(start=D + timedelta(days=1), giver=giver)
    with world.tx() as conn:
        world.scheduler.pause_schedule(conn, sid, at=world.clock.now())
    card = world.new_method(giver[0])
    auth = world.authorize(giver[0], card, sid)
    old_auth = world.one("select authorization_id from schedules where id = %s", sid)
    _change(world, sid, payment_method_id=card, authorization_id=auth, amount_cents=Cents(5000))
    assert _status(world, sid) == "paused"
    assert world.one("select revoked_reason_code from authorizations where id = %s", old_auth) == (
        "giver_changed_method"
    )


def test_new_dates_start_from_the_new_start_date(world: World) -> None:
    giver = world.new_giver()
    sid = world.schedule(start=D, giver=giver, cadence=Cadence.WEEKLY)
    world.run()
    auth = world.authorize(giver[0], giver[1], sid)
    values = {"payment_method_id": giver[1], "authorization_id": auth,
              "amount_cents": Cents(5000), "cadence": Cadence.SEMIMONTHLY,
              "anchor_day_1": 15, "anchor_day_2": 31}  # fmt: skip
    # Fix-round-3 item 2: after a charge on 1 December, a twice-monthly gift's new days start
    # in the next calendar month, never on 15 December (two charges too close).
    with pytest.raises(Conflict, match="has moved"):
        _change(world, sid, start_date=date(2026, 12, 15), **values)
    start = date(2027, 1, 15)
    _change(world, sid, start_date=start, **values)
    assert _next(world, sid) == start
    for day in (date(2026, 12, 15), start, date(2027, 1, 31), date(2027, 2, 15)):
        world.go_to(day)
        world.run()
    assert [g[0] for g in world.gifts(sid)] == [
        D, start, date(2027, 1, 31), date(2027, 2, 15)
    ]  # fmt: skip


def test_a_change_cancels_a_retry_under_the_old_terms(world: World) -> None:
    giver = world.new_giver()
    sid = world.schedule(start=D, giver=giver)
    world.provider.queue(Scripted(Step.DECLINE, FailureCode.INSUFFICIENT_FUNDS))
    world.run()
    auth = world.authorize(giver[0], giver[1], sid)
    _change(world, sid, payment_method_id=giver[1], authorization_id=auth,
            amount_cents=Cents(2500))  # fmt: skip
    assert world.gifts(sid) == [(D, "cancelled")]
    assert (
        world.one("select reason_code from gift_events where to_status = 'cancelled'")
        == "giver_cancelled"
    )


def test_changes_that_do_not_fit_are_refused(world: World) -> None:
    giver = world.new_giver()
    sid = world.schedule(start=D, giver=giver)
    current = world.one("select authorization_id from schedules where id = %s", sid)
    fresh = world.authorize(giver[0], giver[1], sid)
    other_sid = world.schedule(start=D, giver=giver)
    other_auth = world.authorize(giver[0], giver[1], other_sid)
    base = {"payment_method_id": giver[1], "amount_cents": Cents(5000)}
    with pytest.raises(Conflict):  # the same authorization again
        _change(world, sid, authorization_id=current, **base)
    with pytest.raises(Conflict):  # another schedule's authorization
        _change(world, sid, authorization_id=other_auth, **base)
    with pytest.raises(InvalidInput):  # a covered fee worked out for a bank
        _change(world, sid, authorization_id=fresh, fee_cover_cents=Cents(80),
                fee_rate=STANDARD_CARD_RATE, method_kind=MethodKind.BANK, **base)  # fmt: skip
    with pytest.raises(InvalidInput):
        _change(world, sid, authorization_id=fresh, amount_cents=Cents(-1),
                payment_method_id=giver[1])  # fmt: skip
    with pytest.raises(InvalidInput):  # review L4: outside the church's limits
        _change(world, sid, authorization_id=fresh, amount_cents=Cents(400),
                payment_method_id=giver[1])  # fmt: skip
    for dates in (
        {"cadence": Cadence.MONTHLY},
        {"cadence": Cadence.MONTHLY, "start_date": D - timedelta(days=1), "anchor_day_1": 30},
        {"cadence": Cadence.MONTHLY, "start_date": D, "anchor_day_1": None},
        {"cadence": Cadence.MONTHLY, "start_date": D, "anchor_day_1": 2},  # review L3
        {"cadence": Cadence.MONTHLY, "start_date": date(2028, 1, 1), "anchor_day_1": 1},  # L4
    ):
        with pytest.raises(InvalidInput):
            _change(world, sid, authorization_id=fresh, **base, **dates)
    with world.tx() as conn:
        world.scheduler.cancel_schedule(conn, sid, at=world.clock.now())
    with pytest.raises(Conflict):
        _change(world, sid, authorization_id=fresh, **base)


@pytest.mark.parametrize("status", ["blocked", "removed"])
def test_resume_or_change_onto_a_method_that_cannot_be_used_is_a_conflict(
    world: World, status: str
) -> None:
    """Review L5: refused with ``Conflict``, never the database rule's raw error."""
    giver = world.new_giver()
    sid = world.schedule(start=D + timedelta(days=1), giver=giver)
    other = world.schedule(start=D + timedelta(days=1))
    with world.tx() as conn:
        world.scheduler.pause_schedule(conn, sid, at=world.clock.now())
        conn.execute("update payment_methods set status = %s where id = %s", (status, giver[1]))
    with world.tx() as conn, pytest.raises(Conflict):
        world.scheduler.resume_schedule(conn, sid, at=world.clock.now())
    auth = world.authorize(giver[0], giver[1], sid)
    with pytest.raises(Conflict):
        _change(world, sid, payment_method_id=giver[1], authorization_id=auth,
                amount_cents=Cents(5000))  # fmt: skip
    assert _status(world, sid) == "paused"
    assert _status(world, other) == "active"


def test_resume_after_the_authorization_ended_is_a_conflict(world: World) -> None:
    from giving.contracts.reasons import RevocationReason

    sid = world.schedule(start=D + timedelta(days=1))
    auth = world.one("select authorization_id from schedules where id = %s", sid)
    with world.tx() as conn:
        world.scheduler.pause_schedule(conn, sid, at=world.clock.now())
        world.ledger.revoke_authorization(
            conn, auth, reason=RevocationReason.GIVER_STOPPED, at=world.clock.now()
        )
    with world.tx() as conn, pytest.raises(Conflict):
        world.scheduler.resume_schedule(conn, sid, at=world.clock.now())


def test_a_schedule_names_its_set_up_page_once(world: World) -> None:
    """Contract-gaps 15 (``set_setup_checkout``), on a pending schedule only, once."""
    with world.tx() as conn:
        sid = world.scheduler.create_pending_schedule(conn, _new(world), at=world.clock.now())
        world.scheduler.set_setup_checkout(
            conn, sid, checkout_ref="cs_FAKE_SETUP1", account_id=world.account_id,
            at=world.clock.now(),
        )  # fmt: skip
        with pytest.raises(Conflict):
            world.scheduler.set_setup_checkout(
                conn, sid, checkout_ref="cs_FAKE_SETUP2", account_id=world.account_id,
                at=world.clock.now(),
            )  # fmt: skip
    active = world.schedule(start=D)
    with world.tx() as conn, pytest.raises(Conflict):
        world.scheduler.set_setup_checkout(
            conn, active, checkout_ref="cs_FAKE_SETUP3", account_id=world.account_id,
            at=world.clock.now(),
        )  # fmt: skip
