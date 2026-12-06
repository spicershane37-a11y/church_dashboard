# SPDX-License-Identifier: AGPL-3.0-or-later
"""Late money on a gift closed "outcome never confirmed" (fix-round-2 C2; R3, R4).

A repeating gift's charge whose answer was lost, and that the processor could not find in the
lookup window, is closed: attempt ``not_sent``, gift ``failed`` with no retry, the giver and
the officers told (decision 2). If its payment then shows taken, by an event, the catch-up,
the held-payments job or an officer asking from the settle screen, the money is recorded as
that gift on the processor's own date with a receipt, the officers are alerted, and it is in
the deposit like any gift. Nothing is ever charged again for that due date.
"""

from __future__ import annotations

from datetime import date, timedelta
from zoneinfo import ZoneInfo

import pytest

from giving.contracts.fake_provider import ChargeScript, Scenario
from tests.e2e.support import World
from tests.e2e.test_recurring_over_time import (
    at,
    gifts_of,
    monthly,
    one_charge_per_date,
    run_days,
    world_on,
)
from tests.fixtures.real_stack import RealStack

pytestmark = pytest.mark.db


def _alerts(world: World, code: str) -> int:
    ((n,),) = world.rows(
        "select count(distinct dedupe_key) from outbox_emails where dedupe_key like %s",
        f"officer_alert:{code}:%",
    )
    return int(n)


def _never_confirmed(world: World, delay: timedelta) -> tuple[str, str]:
    """A monthly gift whose 1 July charge is taken by the processor ``delay`` later, after
    the lookup window: closed never confirmed. Returns the schedule and that gift."""
    schedule_id = monthly(world, date(2027, 6, 1))
    world.stack.clock.set(at(date(2027, 6, 30)))
    world.fake().script_charges(
        ChargeScript(scenario=Scenario.SLOW_ANSWER, delay=delay),
        *[ChargeScript(scenario=Scenario.UNAVAILABLE)] * 200,
    )
    run_days(world, 4, hours=tuple(range(0, 24, 1)))
    ((gift, status, attempt),) = world.rows(
        "select g.id::text, g.status, a.status from gifts g join gift_attempts a"
        " on a.gift_id = g.id where g.schedule_id = %s and g.due_date = '2027-07-01'",
        schedule_id,
    )
    assert (status, attempt) == ("failed", "not_sent")
    assert _alerts(world, "outcome_never_confirmed") == 1
    world.fake()._scripts.clear()
    return schedule_id, str(gift)


@pytest.mark.long
def test_money_that_shows_up_after_the_gift_was_closed_is_recorded_once(
    real_stack: RealStack,
) -> None:
    world = world_on(real_stack, date(2027, 6, 1))
    schedule_id, gift = _never_confirmed(world, timedelta(days=8))
    run_days(world, 6)  # the payment appears at the processor, with its event
    ((status, attempt, effective, payment),) = world.rows(
        "select g.status, a.status, g.effective_date, g.payment_ref from gifts g"
        " join gift_attempts a on a.gift_id = g.id where g.id = %s",
        gift,
    )
    assert (status, attempt) == ("succeeded", "succeeded")
    (taken,) = [p for p in world.fake()._payments.values() if p.ref == payment]
    assert taken.succeeded_at is not None
    # Dated when the processor took it (decision 1), in the church's zone: not 1 July (the
    # due date) and not the day we heard.
    assert effective == taken.succeeded_at.astimezone(ZoneInfo("America/New_York")).date()
    assert _alerts(world, "late_money_recorded") == 1
    receipts = world.rows(
        "select count(*) from outbox_emails where dedupe_key like %s", f"gift_receipt:{gift}%"
    )
    assert receipts == [(1,)]
    run_days(world, 30)
    assert [g[:3] for g in gifts_of(world, schedule_id)][:3] == [
        ("2027-06-01", "succeeded", 1),
        ("2027-07-01", "succeeded", 1),  # one attempt: never charged again
        ("2027-08-01", "succeeded", 1),
    ]
    one_charge_per_date(world)
    assert world.rows("select count(*) from unmatched_payments") == [(0,)]


@pytest.mark.long
def test_an_officer_asking_the_processor_records_the_late_money_and_nothing_twice(
    real_stack: RealStack,
) -> None:
    """The settle screen lists the closed gift; asking the processor once its money shows
    records it (the event, delivered afterwards, changes nothing more), and the deposit
    holding it reconciles with no unmatched payment."""
    world = world_on(real_stack, date(2027, 6, 1))
    schedule_id, gift = _never_confirmed(world, timedelta(days=8))
    world.stack.clock.set(world.now() + timedelta(days=6))
    world.fake().advance()  # the payment is taken; its event is not delivered yet
    site = world.site
    site.sign_in_officer()
    site.step_up()
    listed = site.client.get(f"{site.base}/church/settle").text
    ((attempt,),) = world.rows("select a.id::text from gift_attempts a where a.gift_id = %s", gift)
    assert attempt in listed
    assert "We could not confirm whether this gift was taken" in listed
    answer = site.post(f"{site.base}/church/settle/{attempt}")
    assert "The processor says the money was taken" in answer.text
    assert world.rows("select status from gifts where id = %s", gift) == [("succeeded",)]
    assert _alerts(world, "late_money_recorded") == 1
    assert attempt not in site.client.get(f"{site.base}/church/settle").text
    world.deliver()  # the event now: already recorded, nothing more
    world.hourly()
    assert _alerts(world, "late_money_recorded") == 1
    assert world.rows(
        "select count(*) from outbox_emails where dedupe_key like %s", f"gift_receipt:{gift}%"
    ) == [(1,)]
    payout = site.payout()
    ((line_gift, state),) = world.rows(
        "select l.gift_id::text, p.reconcile_status from payout_lines l join payouts p"
        " on p.id = l.payout_id where l.payout_id = %s and l.category = 'charge'"
        " and l.gift_id = %s",
        payout,
        gift,
    )
    assert (line_gift, state) == (gift, "matched")
    assert gifts_of(world, schedule_id)[1] == ("2027-07-01", "succeeded", 1)
    one_charge_per_date(world)
    assert world.rows("select count(*) from unmatched_payments") == [(0,)]
