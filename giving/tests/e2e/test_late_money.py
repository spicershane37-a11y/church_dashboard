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


# --- Fix-round-3 item 1: money on a gift that is not failed -----------------------------------


def _the_refused_charge_landed_after_all(world: World, gift: str) -> None:
    """The processor said it never received the charge, but it did: the same request, under
    the same key, takes the money now. ``contracts.provider`` rules this out for a refusal;
    the program must not charge twice even so (R3)."""
    from uuid import UUID

    from giving.core.ids import GiftId
    from giving.db.tx import tenant_tx
    from giving.scheduler.charging import ChargeContext, charge_request

    stack = world.stack
    with tenant_tx(stack.pool, world.tenant_id) as conn:
        record = stack.ledger.get_gift(conn, GiftId(UUID(gift)))
        attempt = stack.ledger.latest_attempt(conn, record.id)
        assert attempt is not None
        assert record.payment_method_id is not None
        method = stack.givers.get_payment_method(conn, record.payment_method_id)
        customer = stack.givers.get_giver(conn, record.giver_id).processor_customer_ref
    assert customer is not None
    request = charge_request(record, attempt, ChargeContext(method=method, customer_ref=customer))
    world.fake().charge_saved(request, idempotency_key=attempt.idempotency_key)


def _taken_for(world: World, gift: str) -> int:
    """Every payment at the processor that took money for this gift, ours or not."""
    return len(
        [
            p
            for p in world.fake()._payments.values()
            if p.reference == gift and p.status.value in {"succeeded", "processing"}
        ]
    )


@pytest.mark.long
def test_money_through_a_charge_held_as_never_sent_stops_that_date(real_stack: RealStack) -> None:
    """A repeating gift's charge is refused as never received and waits for its next try;
    then its money shows taken after all. The money is recorded (an unmatched payment naming
    the gift, R4), the gift is set aside for a person and the officers told, and nothing is
    ever charged again for that due date (the database refuses a new attempt). The next
    month is charged as usual."""
    world = world_on(real_stack, date(2027, 6, 1))
    schedule_id = monthly(world, date(2027, 6, 1))
    world.stack.clock.set(at(date(2027, 7, 1)))
    world.fake().script_charges(ChargeScript(scenario=Scenario.UNAVAILABLE))
    (run,) = world.jobs("daily_run", ok=False)  # the processor unreachable: the run stops
    assert [f[1] for f in run.failed] == ["provider_unavailable"]
    ((gift, status, attempt),) = world.rows(
        "select g.id::text, g.status, a.status from gifts g join gift_attempts a"
        " on a.gift_id = g.id where g.schedule_id = %s and g.due_date = '2027-07-01'",
        schedule_id,
    )
    assert (status, attempt) == ("created", "not_sent")
    _the_refused_charge_landed_after_all(world, gift)
    world.deliver()
    assert world.rows("select claimed_gift_id::text from unmatched_payments") == [(gift,)]
    assert world.rows(
        "select status from stuck_items where kind = 'money_held' and subject_id = %s", gift
    ) == [("set_aside",)]
    assert _alerts(world, "money_held") == 1
    run_days(world, 40)  # every hourly job, every day: the run never fails over it
    assert _taken_for(world, gift) == 1
    assert [g[:3] for g in gifts_of(world, schedule_id)][:3] == [
        ("2027-06-01", "succeeded", 1),
        ("2027-07-01", "created", 1),  # one attempt: never charged again
        ("2027-08-01", "succeeded", 1),
    ]
    assert _alerts(world, "item_set_aside") == 0
    assert _alerts(world, "gift_skipped") == 0
    world.assert_money_agrees()


@pytest.mark.long
def test_only_the_steward_explains_the_held_money_and_then_the_deposit_agrees(
    real_stack: RealStack,
) -> None:
    """Fix-round-3 item 4: the deposit holding the held money does not agree with the books;
    officers and the bookkeeper see only that it has something to explain and cannot explain
    it (refused and written down); the steward, with a reason and a fresh code, records that
    it was refunded; the payment is decided, the gift leaves the people's list (still never
    charged again), and the deposit agrees."""
    from giving.contracts.authz import Role

    world = world_on(real_stack, date(2027, 6, 1))
    schedule_id = monthly(world, date(2027, 6, 1))
    world.stack.clock.set(at(date(2027, 7, 1)))
    world.fake().script_charges(ChargeScript(scenario=Scenario.UNAVAILABLE))
    world.jobs("daily_run", ok=False)
    ((gift,),) = world.rows(
        "select id::text from gifts where schedule_id = %s and due_date = '2027-07-01'",
        schedule_id,
    )
    _the_refused_charge_landed_after_all(world, gift)
    world.deliver()
    site = world.site
    payout = site.payout()
    assert world.rows("select reconcile_status from payouts where id = %s", payout) == [
        ("mismatch",)
    ]
    ((line,),) = world.rows(
        "select l.id::text from payout_lines l join unmatched_payments u"
        " on u.payment_ref = l.payment_ref where l.payout_id = %s",
        payout,
    )
    path = f"{site.base}/church/deposits/{payout}/lines/{line}/explain"
    form = {"resolution": "refunded_by_church", "reason": "fix_failed_gift", "note": ""}
    site.sign_in_officer()
    site.step_up()
    page = site.client.get(f"{site.base}/church/deposits/{payout}")
    assert "Something in this deposit is not explained yet" in page.text
    assert "$50.00" not in page.text.split("Deposit arriving", 1)[1].split("</p>", 1)[1]
    assert site.post(path, form).status_code == 403  # an officer
    bookkeeper = site.person(81, Role.BOOKKEEPER)
    bookkeeper.fresh_code()
    assert bookkeeper.post(path, form).status_code == 403
    steward = site.person(82, Role.STEWARD)
    steward.fresh_code()
    lines = steward.post(f"{site.base}/church/deposits/{payout}/lines", form)
    assert f"/lines/{line}/explain" in lines.text  # the one payment to explain
    done = steward.post(path, form)
    assert done.status_code == 303, done.text
    assert world.rows(
        "select status, resolution_code from unmatched_payments where claimed_gift_id = %s", gift
    ) == [("resolved", "refunded_by_church")]
    assert world.rows("select reconcile_status from payouts where id = %s", payout) == [
        ("matched",)
    ]
    assert world.rows(
        "select status from stuck_items where kind = 'money_held' and subject_id = %s", gift
    ) == [("resolved",)]
    assert [e[0] for e in site.audited("explain_unmatched_payment")] == [
        "denied:not_permitted", "denied:not_permitted", "done"
    ]  # fmt: skip
    assert steward.post(path, form).status_code == 404  # decided once: nothing left to explain
    run_days(world, 35)
    assert _taken_for(world, gift) == 1  # still never charged again
    assert gifts_of(world, schedule_id)[2] == ("2027-08-01", "succeeded", 1)
