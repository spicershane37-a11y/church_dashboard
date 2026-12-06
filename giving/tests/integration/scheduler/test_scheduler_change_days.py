# SPDX-License-Identifier: AGPL-3.0-or-later
"""Moving a repeating gift's day (fix-round-3 item 2; R3).

The rule (``SchedulerApi.next_date_for_change``, enforced by ``change_schedule``): the new
day's first date is the first one in the period after the period of the last charge that
succeeded, is pending or processing, is unknown or is held (monthly and twice a month: the
next calendar month; weekly and every two weeks: at least one full period after that charge's
due date); with nothing charged, the first one from today. Never before today, never on a
date that already has a gift. The giver is shown that exact date; ``change_schedule`` refuses
any other.

Every test runs the real scheduler day by day afterwards and checks what was charged."""

from __future__ import annotations

import itertools
from collections import Counter
from datetime import date, timedelta
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from giving.contracts.ledger import Cadence
from giving.contracts.provider import FailureCode, PaymentStatus
from giving.core.errors import Conflict
from giving.core.ids import GiverId, PaymentMethodId, ScheduleId
from giving.core.money import Cents
from giving.scheduler import ScheduleChange
from tests.integration.scheduler.harness import Scripted, Step, World

pytestmark = pytest.mark.db

D = date(2026, 12, 1)  # a Tuesday
WEEKLY = {Cadence.WEEKLY, Cadence.BIWEEKLY}


class Gift:
    """A schedule and its giver, with the moves made to it."""

    def __init__(self, world: World, cadence: Cadence, start: date) -> None:
        self.world = world
        self.cadence = cadence
        self.giver: tuple[GiverId, PaymentMethodId] = world.new_giver()
        day_2 = start.day + 15 if cadence is Cadence.SEMIMONTHLY else None
        self.id: ScheduleId = world.schedule(
            start=start, giver=self.giver, cadence=cadence, day_2=day_2
        )

    def anchors(self, day: int) -> dict[str, int | None]:
        if self.cadence in WEEKLY:
            return {"anchor_weekday": day, "anchor_day_1": None, "anchor_day_2": None}
        if self.cadence is Cadence.MONTHLY:
            return {"anchor_weekday": None, "anchor_day_1": day, "anchor_day_2": None}
        return {"anchor_weekday": None, "anchor_day_1": day, "anchor_day_2": day + 15}

    def shown(self, day: int) -> date:
        """What the review page shows."""
        with self.world.tx() as conn:
            first: date = self.world.scheduler.next_date_for_change(
                conn, self.id, cadence=self.cadence, **self.anchors(day)
            )
        return first

    def move(self, day: int, first: date | None = None) -> date:
        """Move the gift to ``day`` with the date shown (or ``first``), as the confirm step
        does: a new authorization first, then the change."""
        first = first or self.shown(day)
        auth = self.world.authorize(self.giver[0], self.giver[1], self.id)
        change = ScheduleChange(
            payment_method_id=self.giver[1], authorization_id=auth, amount_cents=Cents(5000),
            cadence=self.cadence, start_date=first, **self.anchors(day),
        )  # fmt: skip
        with self.world.tx() as conn:
            self.world.scheduler.change_schedule(conn, self.id, change, at=self.world.clock.now())
        return first

    def charged(self) -> list[date]:
        """Due dates of this schedule's gifts whose payment took money, in order."""
        taking = {PaymentStatus.SUCCEEDED, PaymentStatus.PROCESSING}
        refs = {p.request.reference for p in self.world.provider.payments if p.status in taking}
        rows = self.world.rows(
            "select id::text, due_date from gifts where schedule_id = %s order by due_date",
            self.id,
        )
        return [due for gift, due in rows if gift in refs]


def days(world: World, until: date) -> None:
    """Every day up to ``until``: the run and the resolver."""
    day = world.today()
    while day <= until:
        if world.at_local(day) > world.clock.now():
            world.go_to(day)
        world.run()
        world.resolve()
        day += timedelta(days=1)


# --- monthly: across a due date, both ways ---------------------------------------------------


def test_from_the_1st_to_the_15th_on_the_5th_after_the_1st_was_charged(world: World) -> None:
    gift = Gift(world, Cadence.MONTHLY, D)
    world.run()
    world.go_to(date(2026, 12, 5))
    assert gift.move(15) == date(2027, 1, 15)  # never the 15th of December too
    days(world, date(2027, 2, 20))
    assert gift.charged() == [D, date(2027, 1, 15), date(2027, 2, 15)]


def test_from_the_15th_to_the_1st_on_the_20th(world: World) -> None:
    gift = Gift(world, Cadence.MONTHLY, date(2026, 12, 15))
    days(world, date(2026, 12, 20))
    assert gift.move(1) == date(2027, 1, 1)
    days(world, date(2027, 2, 3))
    assert gift.charged() == [date(2026, 12, 15), date(2027, 1, 1), date(2027, 2, 1)]


def test_before_the_first_charge_the_new_day_may_be_this_month(world: World) -> None:
    """Nothing charged yet (the first gift is on the 15th): moving to the 10th on the 5th
    charges the 10th, and the 15th is not charged."""
    gift = Gift(world, Cadence.MONTHLY, date(2026, 12, 15))
    world.go_to(date(2026, 12, 5))
    assert gift.move(10) == date(2026, 12, 10)
    days(world, date(2027, 1, 20))
    assert gift.charged() == [date(2026, 12, 10), date(2027, 1, 10)]


def test_with_nothing_charged_the_first_date_is_from_today(world: World) -> None:
    gift = Gift(world, Cadence.MONTHLY, date(2027, 1, 20))
    world.go_to(date(2026, 12, 2))
    assert gift.shown(1) == date(2027, 1, 1)  # the 1st of December has passed
    assert gift.move(3) == date(2026, 12, 3)


def test_on_the_due_day_before_the_run_the_new_day_counts_from_today(world: World) -> None:
    gift = Gift(world, Cadence.MONTHLY, D)
    world.run()
    world.go_to(date(2027, 1, 1), hour=6)  # the run has not been yet
    assert gift.move(1) == date(2027, 1, 1)  # the same day: still once this month
    days(world, date(2027, 1, 2))
    assert gift.charged() == [D, date(2027, 1, 1)]


# --- month ends ------------------------------------------------------------------------------


def test_moving_to_the_31st_falls_on_a_short_months_last_day(world: World) -> None:
    gift = Gift(world, Cadence.MONTHLY, date(2027, 1, 15))
    days(world, date(2027, 1, 20))
    assert gift.move(31) == date(2027, 2, 28)
    days(world, date(2027, 4, 1))
    assert gift.charged() == [date(2027, 1, 15), date(2027, 2, 28), date(2027, 3, 31)]


def test_moving_off_the_31st_to_the_30th_in_february(world: World) -> None:
    gift = Gift(world, Cadence.MONTHLY, date(2027, 1, 31))
    days(world, date(2027, 2, 2))
    assert gift.move(30) == date(2027, 2, 28)  # the 30th's February date
    days(world, date(2027, 3, 31))
    assert gift.charged() == [date(2027, 1, 31), date(2027, 2, 28), date(2027, 3, 30)]


# --- charges not finished ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "step",
    [Step.TIMEOUT_NO_CHARGE, Step.PROCESSING, Step.REQUIRES_ACTION],
    ids=["unknown", "processing", "held"],
)
def test_a_charge_not_finished_counts_as_charged(world: World, step: Step) -> None:
    gift = Gift(world, Cadence.MONTHLY, D)
    world.script(gift.id, step)
    world.run()
    world.go_to(date(2026, 12, 2))
    assert gift.move(15) == date(2027, 1, 15)


def test_a_gift_left_unknown_with_nothing_open_counts_as_charged(world: World) -> None:
    """A gift still ``unknown`` whose attempt was closed (stranded, for a person: review M2)
    may have taken the money: its date counts by the gift's own status."""
    gift = Gift(world, Cadence.MONTHLY, D)
    world.script(gift.id, Step.TIMEOUT_NO_CHARGE)
    world.run()
    from giving.contracts.ledger import AttemptOutcome, AttemptStatus

    (gift_id,) = world.gift_ids(gift.id)
    with world.tx() as conn:
        (attempt,) = conn.execute(
            "select id from gift_attempts where gift_id = %s", (gift_id,)
        ).fetchone()
        world.ledger.finish_attempt(
            conn, attempt, AttemptOutcome(AttemptStatus.NOT_SENT), at=world.clock.now(),
            expect=AttemptStatus.UNKNOWN,
        )  # fmt: skip
    assert world.gifts(gift.id) == [(D, "unknown")]
    world.go_to(date(2026, 12, 2))
    assert gift.move(15) == date(2027, 1, 15)


def test_a_failed_gift_waiting_for_its_retry_is_cancelled_and_does_not_count(
    world: World,
) -> None:
    gift = Gift(world, Cadence.MONTHLY, D)
    world.script(gift.id, Scripted(Step.DECLINE, FailureCode.TRY_AGAIN_LATER))
    world.run()
    assert gift.move(15) == date(2026, 12, 15)
    days(world, date(2027, 1, 20))
    assert world.gifts(gift.id) == [
        (D, "cancelled"), (date(2026, 12, 15), "succeeded"), (date(2027, 1, 15), "succeeded")
    ]  # fmt: skip
    assert gift.charged() == [date(2026, 12, 15), date(2027, 1, 15)]


def test_a_retry_in_flight_counts_as_charged(world: World) -> None:
    gift = Gift(world, Cadence.MONTHLY, D)
    world.script(gift.id, Scripted(Step.DECLINE, FailureCode.TRY_AGAIN_LATER),
                 Step.TIMEOUT_AFTER_CHARGE)  # fmt: skip
    world.run()
    world.go_to(date(2026, 12, 2))
    world.run()  # the retry: its answer is lost, the money was taken
    assert gift.move(15) == date(2027, 1, 15)
    days(world, date(2027, 1, 20))
    assert gift.charged() == [D, date(2027, 1, 15)]


def test_an_unknown_charge_from_before_a_move_is_never_replayed(world: World) -> None:
    """Its answer was lost before the move: after the move it is only looked up (a replay
    might be the first time the request reaches the processor), and, not found, it is never
    confirmed. Nothing is charged before the date shown."""
    gift = Gift(world, Cadence.MONTHLY, D)
    world.script(gift.id, Step.TIMEOUT_NO_CHARGE)
    world.run()
    world.go_to(date(2026, 12, 2))
    assert gift.move(15) == date(2027, 1, 15)
    days(world, date(2027, 1, 16))
    (old, _) = world.gift_ids(gift.id)
    assert world.rows("select status from gift_attempts where gift_id = %s", old) == [("not_sent",)]
    assert gift.charged() == [date(2027, 1, 15)]


def test_a_bank_debit_that_fails_after_a_move_is_not_retried_before_the_date_shown(
    world: World,
) -> None:
    from giving.contracts.ledger import AttemptOutcome, AttemptStatus, GiftStatus
    from giving.contracts.reasons import GiftEventReason

    gift = Gift(world, Cadence.MONTHLY, D)
    world.script(gift.id, Step.PROCESSING)
    world.run()
    world.go_to(date(2026, 12, 2))
    assert gift.move(15) == date(2027, 1, 15)  # the debit on its way counts
    (old,) = world.gift_ids(gift.id)
    world.go_to(date(2026, 12, 4))
    at, code = world.clock.now(), FailureCode.INSUFFICIENT_FUNDS
    with world.tx() as conn:  # what P07 does when the bank says no
        (attempt,) = conn.execute(
            "select id from gift_attempts where gift_id = %s", (old,)
        ).fetchone()
        world.ledger.finish_attempt(
            conn, attempt, AttemptOutcome(AttemptStatus.FAILED, failure_code=code), at=at
        )
        world.ledger.move_gift(
            conn, old, GiftStatus.FAILED, reason=GiftEventReason.PAYMENT_FAILED, at=at,
            zone="America/New_York", attempt_id=attempt,
        )  # fmt: skip
        world.scheduler.record_failure(conn, old, attempt, code, at=at)
    days(world, date(2027, 1, 16))
    assert world.gifts(gift.id) == [(D, "cancelled"), (date(2027, 1, 15), "succeeded")]
    assert len(world.rows("select 1 from gift_attempts where gift_id = %s", old)) == 1


def test_money_held_for_a_gift_counts_as_charged(world: World) -> None:
    """Fix-round-3 item 1's money: the gift is never tried again and its date counts."""
    from giving.contracts.reasons import UnmatchedReason

    gift = Gift(world, Cadence.MONTHLY, D)
    world.script(gift.id, Step.REFUSED)
    world.run()
    (gift_id,) = world.gift_ids(gift.id)
    with world.tx() as conn:
        world.ledger.record_unmatched_payment(
            conn, provider_account_id=world.account_id, payment_ref="pi_FAKEHELD01",
            amount_cents=Cents(5000), claimed_gift_id=gift_id,
            reason=UnmatchedReason.DUPLICATE_PAYMENT, at=world.clock.now(),
        )  # fmt: skip
    world.go_to(date(2026, 12, 2))
    assert gift.move(15) == date(2027, 1, 15)


# --- weekly and every two weeks ---------------------------------------------------------------


def test_weekly_moved_later_in_the_week_waits_a_full_week(world: World) -> None:
    gift = Gift(world, Cadence.WEEKLY, D)  # Tuesdays
    world.run()
    world.go_to(date(2026, 12, 2))
    assert gift.move(5) == date(2026, 12, 11)  # a Friday at least 7 days after the 1st
    days(world, date(2026, 12, 20))
    assert gift.charged() == [D, date(2026, 12, 11), date(2026, 12, 18)]


def test_weekly_moved_earlier_in_the_week(world: World) -> None:
    gift = Gift(world, Cadence.WEEKLY, date(2026, 12, 4))  # Fridays
    days(world, date(2026, 12, 5))
    assert gift.move(1) == date(2026, 12, 14)  # the Monday at least 7 days after the 4th
    days(world, date(2026, 12, 22))
    assert gift.charged() == [date(2026, 12, 4), date(2026, 12, 14), date(2026, 12, 21)]


def test_every_two_weeks_waits_a_full_two_weeks(world: World) -> None:
    gift = Gift(world, Cadence.BIWEEKLY, D)
    world.run()
    world.go_to(date(2026, 12, 3))
    assert gift.move(4) == date(2026, 12, 17)  # Thursday, 14 days or more after the 1st
    days(world, date(2027, 1, 1))
    assert gift.charged() == [D, date(2026, 12, 17), date(2026, 12, 31)]


def test_twice_a_month_moves_to_the_next_month(world: World) -> None:
    gift = Gift(world, Cadence.SEMIMONTHLY, D)  # the 1st and the 16th
    world.run()
    world.go_to(date(2026, 12, 2))
    assert gift.move(5) == date(2027, 1, 5)  # the 20th of December would be too close
    days(world, date(2027, 1, 21))
    assert gift.charged() == [D, date(2027, 1, 5), date(2027, 1, 20)]


def test_twice_a_month_on_the_16th_and_31st_starts_on_februarys_last_day(world: World) -> None:
    gift = Gift(world, Cadence.SEMIMONTHLY, date(2027, 3, 1))
    world.go_to(date(2027, 2, 20))
    assert gift.move(16) == date(2027, 2, 28)  # nothing charged yet: from today
    days(world, date(2027, 4, 1))
    assert gift.charged() == [date(2027, 2, 28), date(2027, 3, 16), date(2027, 3, 31)]


def test_a_date_that_already_has_a_gift_is_never_the_new_first_date(world: World) -> None:
    """The 1st's charge was declined (nothing charged), and the giver keeps the 1st on the
    same day: the 1st of December already has its gift (cancelled by the change), so the
    first date is January's (one gift per schedule and date)."""
    gift = Gift(world, Cadence.MONTHLY, D)
    world.script(gift.id, Scripted(Step.DECLINE, FailureCode.TRY_AGAIN_LATER))
    world.run()
    assert gift.move(1) == date(2027, 1, 1)
    days(world, date(2027, 1, 2))
    assert world.gifts(gift.id) == [(D, "cancelled"), (date(2027, 1, 1), "succeeded")]


def test_a_new_cadence_waits_for_the_old_cadences_period_too(world: World) -> None:
    """Through the scheduler's own interface a change may also change the cadence: monthly
    charged on 1 December, then weekly from Tuesdays: the first weekly date is in January
    (the old period, the month, has had its charge), not 8 December."""
    gift = Gift(world, Cadence.MONTHLY, D)
    world.run()
    with world.tx() as conn:
        first = world.scheduler.next_date_for_change(
            conn, gift.id, cadence=Cadence.WEEKLY, anchor_weekday=2
        )
    assert first == date(2027, 1, 5)


def test_new_weekly_days_need_a_weekday(world: World) -> None:
    from giving.core.errors import InvalidInput

    gift = Gift(world, Cadence.MONTHLY, D)
    for weekday in (None, 0, 8):
        with pytest.raises(InvalidInput, match="weekday"), world.tx() as conn:
            world.scheduler.next_date_for_change(
                conn, gift.id, cadence=Cadence.WEEKLY, anchor_weekday=weekday
            )


def test_a_new_monthly_cadence_waits_for_its_own_period(world: World) -> None:
    """Weekly charged on Tuesday 1 December, then monthly on the 10th: the old period (a
    week) would allow 10 December, but the new one (the month) has had its charge."""
    gift = Gift(world, Cadence.WEEKLY, D)
    world.run()
    with world.tx() as conn:
        first = world.scheduler.next_date_for_change(
            conn, gift.id, cadence=Cadence.MONTHLY, anchor_day_1=10
        )
    assert first == date(2027, 1, 10)


# --- what the giver was shown ------------------------------------------------------------------


def test_a_date_that_moved_since_it_was_shown_is_refused(world: World) -> None:
    gift = Gift(world, Cadence.MONTHLY, date(2026, 12, 3))
    shown = gift.shown(10)
    assert shown == date(2026, 12, 10)
    days(world, date(2026, 12, 3))  # the 3rd is charged meanwhile
    with pytest.raises(Conflict, match="has moved"):
        gift.move(10, first=shown)
    assert gift.move(10) == date(2027, 1, 10)
    with pytest.raises(Conflict, match="has moved"):  # nor a later date than the rule's
        gift.move(10, first=date(2027, 2, 10))


# --- the property: no period has two charges, none sooner than shown ---------------------------

_years = itertools.count(1)


def _check_periods(cadence: Cadence, charged: list[date]) -> None:
    if cadence in WEEKLY:
        step = 7 if cadence is Cadence.WEEKLY else 14
        assert all(b - a >= timedelta(days=step) for a, b in itertools.pairwise(charged)), charged
        return
    per_month = Counter((d.year, d.month) for d in charged)
    most = 1 if cadence is Cadence.MONTHLY else 2
    assert max(per_month.values(), default=0) <= most, charged


_OUTCOMES = st.sampled_from(
    [Step.SUCCEED, Step.SUCCEED, Step.DECLINE, Step.TIMEOUT_AFTER_CHARGE, Step.TIMEOUT_NO_CHARGE]
)


@settings(
    max_examples=12,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
)
@given(
    cadence=st.sampled_from(list(Cadence)),
    plan=st.lists(
        st.tuples(st.integers(0, 12), st.integers(1, 31), st.booleans()), min_size=1, max_size=6
    ),
    outcomes=st.lists(_OUTCOMES, min_size=12, max_size=12),
)
def test_no_sequence_of_moves_and_runs_charges_twice_in_a_period(
    world: World, cadence: Cadence, plan: list[tuple[int, int, bool]], outcomes: list[Step]
) -> None:
    """Any days moved to, at any time, with charges that succeed, fail and are retried, or
    lose their answer: no period has two charges, and between one move and the next nothing
    is charged for a date sooner than the date the giver was shown."""
    start = (D + timedelta(days=400 * next(_years))).replace(day=1)  # its own stretch of time
    world.go_to(start)
    gift = Gift(world, cadence, start)
    world.script(gift.id, *[Scripted(s, FailureCode.TRY_AGAIN_LATER) if s is Step.DECLINE
                            else Scripted(s) for s in outcomes])  # fmt: skip
    shown: list[tuple[Any, date]] = []
    for wait, raw_day, run_first in plan:
        if run_first:
            days(world, world.today() + timedelta(days=wait))
        day = (raw_day - 1) % 7 + 1 if cadence in WEEKLY else raw_day
        day = min(day, 16) if cadence is Cadence.SEMIMONTHLY else day
        world.clock.advance(timedelta(minutes=1))  # the giver comes after the run
        moved_at = world.clock.now()
        shown.append((moved_at, gift.move(day)))
        if not run_first:
            days(world, world.today() + timedelta(days=wait))
    days(world, world.today() + timedelta(days=45))
    _check_periods(cadence, gift.charged())
    # Never sooner than shown: an attempt started after a move is for a date on or after the
    # date shown then (later moves only ever show a date of their own).
    ends = [m for m, _ in shown[1:]] + [world.clock.now() + timedelta(days=1)]
    for (moved_at, first), until in zip(shown, ends, strict=True):
        early = world.rows(
            "select g.due_date from gift_attempts a join gifts g on g.id = a.gift_id"
            " where g.schedule_id = %s and a.started_at >= %s and a.started_at < %s"
            " and g.due_date < %s",
            gift.id,
            moved_at,
            until,
            first,
        )
        assert early == [], (moved_at, first, early)
    world.assert_never_charged_twice()
    with world.tx() as conn:
        world.scheduler.cancel_schedule(conn, gift.id, at=world.clock.now())
