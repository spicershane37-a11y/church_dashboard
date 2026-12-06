# SPDX-License-Identifier: AGPL-3.0-or-later
"""A giver's repeating gift from the give page to the year-end statement, over HTTP (I2 item
1): set up by card and by bank, the first gift taken on the processor's page, Manage My
Giving (sign in by emailed link, change the amount and the card or bank account through the
new permission, pause, stop), the next due gifts charged by the real job runner, and the
statement in January. The money facts are checked after each step."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

import pytest

from giving.contracts.fake_provider import EventOrder
from giving.contracts.provider import MethodKind
from tests.e2e.support import World
from tests.fixtures.factories import giver_email, giver_name

pytestmark = pytest.mark.db


def set_up_monthly(world: World, n: int, kind: MethodKind, **changes: str) -> tuple[str, str]:
    """Giver ``n`` sets up a monthly gift (first gift today) and pays on the page."""
    ref = world.start(n, frequency="monthly", method=kind.value, **changes)
    gift = world.gift_of(ref)
    world.pay(ref, kind)
    assert "Thank you" in world.come_back(gift, ref).text
    world.deliver(EventOrder.EACH_TWICE)
    world.confirm_from_receipt(gift)  # R3 F6: the giver says it is theirs
    return world.schedule_of(ref), gift


def schedule(world: World, schedule_id: str) -> tuple[str, int, int, str, object]:
    ((status, amount, cover, method, due),) = world.rows(
        "select status, amount_cents, fee_cover_cents, payment_method_id::text, next_due_date"
        " from schedules where id = %s",
        schedule_id,
    )
    return str(status), int(amount), int(cover), str(method), due


def change(world: World, schedule_id: str, **values: str) -> str:
    """The change form, its review (the new permission shown) and the confirm button."""
    form = world.site.client.get(f"{world.base}/manage/schedules/{schedule_id}/change")
    assert form.status_code == 200
    method = values.pop("method", None) or re.findall(r'<option value="([^"]+)"', form.text)[0]
    data = {"amount": "50.00", "method": method, "cover_fee": "", **values}
    review = world.site.post(f"{world.base}/manage/schedules/{schedule_id}/change/review", data)
    assert review.status_code == 200, review.text
    shown = re.search(r'name="shown" value="([0-9a-f]+)"', review.text)
    assert shown is not None
    confirm = world.site.post(
        f"{world.base}/manage/schedules/{schedule_id}/change/confirm",
        {**data, "shown": shown.group(1)},
    )
    assert confirm.status_code == 303, confirm.text
    return shown.group(1)


@pytest.mark.parametrize("kind", [MethodKind.CARD, MethodKind.BANK])
def test_a_monthly_gift_from_set_up_to_the_second_month(world: World, kind: MethodKind) -> None:
    schedule_id, first = set_up_monthly(world, 1, kind)
    status, amount, _, _, due = schedule(world, schedule_id)
    assert (status, amount) == ("active", 5000)
    assert due == datetime(2027, 1, 1, tzinfo=UTC).date()
    world.advance(timedelta(days=5))  # a bank debit settles
    world.deliver()
    # Day by day to the next due date: one charge on it, and none before or after.
    for _ in range(35):
        world.advance(timedelta(days=1))
        world.hourly()
        world.deliver()
        world.hourly()  # the same day's run again: nothing more
    facts = world.assert_money_agrees()
    by_schedule = [g for g in facts.gifts if g[4] == schedule_id]
    assert [g[5].isoformat() for g in by_schedule] == ["2026-12-01", "2027-01-01"]
    assert all(g[1] == "succeeded" for g in by_schedule), by_schedule
    assert len(facts.taken()) == 2
    assert first in {g[0] for g in by_schedule}


def test_manage_my_giving_change_amount_and_method_then_pause_and_stop(world: World) -> None:
    card_schedule, _ = set_up_monthly(world, 1, MethodKind.CARD)
    bank_schedule, _ = set_up_monthly(world, 1, MethodKind.BANK)  # a bank account saved too
    world.site.sign_in_giver(1)
    page = world.site.client.get(f"{world.base}/manage")
    assert page.status_code == 200
    assert "Card ending 4242" in page.text
    assert "Bank account ending 6789" in page.text or "ending 6789" in page.text
    # Change the card gift's amount, and pay it from the bank account instead.
    ((bank_method,),) = world.rows(
        "select payment_method_id::text from schedules where id = %s", bank_schedule
    )
    change(world, card_schedule, amount="75.25", method=bank_method)
    status, amount, _, method, _ = schedule(world, card_schedule)
    assert (status, amount, method) == ("active", 7525, bank_method)
    # The permission the giver agreed to is stored as shown, with the new terms.
    ((count,),) = world.rows(
        "select count(*) from authorizations where giver_id ="
        " (select giver_id from schedules where id = %s)",
        card_schedule,
    )
    assert count >= 3  # two set-ups and the change
    # Pause, start again, stop; a paused or stopped gift is not charged on its date.
    for what, expected in (("pause", "paused"), ("resume", "active"), ("cancel", "cancelled")):
        assert (
            world.site.post(f"{world.base}/manage/schedules/{card_schedule}/{what}").status_code
            == 303
        )
        assert schedule(world, card_schedule)[0] == expected
    world.advance(timedelta(days=32))
    world.hourly()
    world.deliver()
    facts = world.assert_money_agrees()
    card_gifts = [g for g in facts.gifts if g[4] == card_schedule]
    assert len(card_gifts) == 1  # only the first gift, taken on the page
    # The bank gift goes on: one more gift on 1 January.
    assert len([g for g in facts.gifts if g[4] == bank_schedule]) == 2


@pytest.mark.parametrize(
    ("day", "first", "later"),
    [("15", "2027-01-15", "2027-02-15"), ("1", "2027-01-01", "2027-02-01")],
)
def test_manage_my_giving_move_the_day_never_charges_twice_in_a_month(
    world: World, day: str, first: str, later: str
) -> None:
    """Fix-round-3 item 2, end to end: the first gift is taken today (1 December) on the
    processor's page; the giver moves the day in Manage My Giving, is shown the exact next
    date, agrees, and the real job runner charges that date and the next month's, never a
    second December charge and nothing before the date shown."""
    schedule_id, _ = set_up_monthly(world, 1, MethodKind.CARD)
    world.site.sign_in_giver(1)
    form = world.site.client.get(f"{world.base}/manage/schedules/{schedule_id}/change")
    method = re.findall(r'<option value="([0-9a-f-]{36})"', form.text)[0]
    data = {"amount": "50.00", "method": method, "cover_fee": "", "day": day}
    review = world.site.post(f"{world.base}/manage/schedules/{schedule_id}/change/review", data)
    shown_date = datetime.fromisoformat(first).strftime("%B %-d, %Y")
    assert f"your next gift will be taken on {shown_date}" in review.text
    shown = re.search(r'name="shown" value="([0-9a-f]+)"', review.text)
    assert shown is not None
    confirm = world.site.post(
        f"{world.base}/manage/schedules/{schedule_id}/change/confirm",
        {**data, "shown": shown.group(1)},
    )
    assert confirm.status_code == 303
    assert schedule(world, schedule_id)[4].isoformat() == first
    for _ in range(80):
        world.advance(timedelta(days=1))
        world.hourly()
        world.deliver()
    facts = world.assert_money_agrees()
    dates = [g[5].isoformat() for g in facts.gifts if g[4] == schedule_id]
    assert dates == ["2026-12-01", first, later]
    taken = [p for p in facts.taken() if p.reference in {g[0] for g in facts.gifts}]
    assert len(taken) == 3  # one each: never two in a month
    attempts = world.rows(
        "select g.due_date, a.started_at from gift_attempts a join gifts g on g.id = a.gift_id"
        " where g.schedule_id = %s order by a.started_at",
        schedule_id,
    )
    assert all(started.date() >= due for due, started in attempts[1:])  # none before shown


def test_the_change_confirmed_twice_is_one_change_and_no_charge(world: World) -> None:
    schedule_id, _ = set_up_monthly(world, 1, MethodKind.CARD)
    world.site.sign_in_giver(1)
    change(world, schedule_id, amount="60.00")
    taken = len(world.assert_money_agrees().taken())
    change(world, schedule_id, amount="60.00")  # the giver goes back and confirms again
    assert schedule(world, schedule_id)[1] == 6000
    assert len(world.assert_money_agrees().taken()) == taken


def test_a_changed_permission_with_an_old_wording_is_refused(world: World) -> None:
    schedule_id, _ = set_up_monthly(world, 1, MethodKind.CARD)
    world.site.sign_in_giver(1)
    ((method,),) = world.rows(
        "select payment_method_id::text from schedules where id = %s", schedule_id
    )
    data = {"amount": "90.00", "method": method, "cover_fee": "", "shown": "00" * 32}
    answer = world.site.post(f"{world.base}/manage/schedules/{schedule_id}/change/confirm", data)
    assert answer.status_code == 200  # the review again, with words
    assert schedule(world, schedule_id)[1] == 5000


def test_the_year_end_statement_after_a_year_of_gifts(world: World) -> None:
    schedule_id, _ = set_up_monthly(world, 1, MethodKind.CARD, amount="31.37")
    one_time = world.start(1, amount="12.34")
    world.pay(one_time)
    world.deliver()
    world.come_back(world.gift_of(one_time), one_time)
    world.confirm_from_receipt(world.gift_of(one_time))
    # Into January: the January gift is charged; December's two go on the 2026 statement.
    for _ in range(40):
        world.advance(timedelta(days=1))
        world.hourly()
        world.deliver()
        world.jobs("statements_year", "outbox")
    ((year, count),) = world.rows("select year, count(*) from statements group by year")
    assert (year, count) == (2026, 1)
    world.site.sign_in_giver(1)
    page = world.site.client.get(f"{world.base}/manage")
    found = re.search(r"/manage/statements/([0-9a-f-]{36})", page.text)
    assert found is not None
    text = world.site.client.get(f"{world.base}/manage/statements/{found.group(1)}")
    assert text.status_code == 200
    assert "attachment" in text.headers["content-disposition"]
    assert "$31.37" in text.text
    assert "$12.34" in text.text
    assert "$43.71" in text.text  # the year's total
    assert giver_name(1) in text.text or giver_email(1) not in text.text
    facts = world.assert_money_agrees()
    assert len([g for g in facts.gifts if g[4] == schedule_id]) == 2
