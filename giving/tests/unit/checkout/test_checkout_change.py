# SPDX-License-Identifier: AGPL-3.0-or-later
"""A giver's change to a schedule (contract-gaps 23): the wording shown, rendered again and
refused if it differs, then recorded for the schedule and the change's method; every value in
the change is checked on the server as ``start`` checks a new gift."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import date, timedelta
from typing import Any

import pytest

from giving.checkout.service import REVIEW_AGAIN, CheckoutService, _conforms
from giving.checkout.wording import CHANGE_WORDING_VERSIONS
from giving.contracts.checkout import GiftRequest
from giving.contracts.ledger import (
    AuthorizationKind,
    Cadence,
    PaymentMethodStatus,
    ScheduleStatus,
)
from giving.contracts.provider import MethodKind
from giving.contracts.scheduler import ScheduleChange
from giving.contracts.settings import STANDARD_CARD_RATE, Features, Limits
from giving.core.errors import ConfigError, Conflict, InvalidInput, NotFound
from giving.core.ids import AuthorizationId, ScheduleId, new_uuid
from giving.core.money import Cents
from tests.conftest import EPOCH
from tests.unit.checkout.fakes import World, person

TODAY = date(2026, 12, 1)


def active_schedule(world: World, kind: MethodKind = MethodKind.CARD) -> ScheduleId:
    request = GiftRequest(
        fund_id=world.fund_id, amount_cents=Cents(5000), cadence=Cadence.MONTHLY,
        start_date=TODAY, method_kind=kind, **person(),
    )  # fmt: skip
    world.service.start(world.tenant_id, world.shown(request), at=EPOCH)
    world.provider.pay(world.provider.last_session().redirect.checkout_ref, kind=kind)
    world.service.complete_checkout(
        world.conn,
        world.provider.fetch_checkout(world.provider.last_session().redirect.checkout_ref),
        at=EPOCH,
    )
    schedule_id = list(world.scheduler.rows)[-1]
    row = world.scheduler.rows[schedule_id]
    assert row.status is ScheduleStatus.ACTIVE
    row.next_due_date = date(2027, 1, 1)
    return schedule_id


def change_for(world: World, schedule_id: ScheduleId, **kw: Any) -> ScheduleChange:
    row = world.scheduler.rows[schedule_id]
    assert row.payment_method_id is not None
    values: dict[str, Any] = {
        "payment_method_id": row.payment_method_id,
        "authorization_id": AuthorizationId(new_uuid()),  # not read: not made yet
        "amount_cents": Cents(7500),
    }
    values.update(kw)
    return ScheduleChange(**values)


def text_of(world: World, schedule_id: ScheduleId, change: ScheduleChange) -> str:
    return world.service.authorization_text_for_change(world.conn, schedule_id, change, at=EPOCH)


def sha(text: str) -> bytes:
    return hashlib.sha256(text.encode("utf-8")).digest()


def test_a_change_is_shown_then_recorded_exactly_as_shown(world: World) -> None:
    schedule_id = active_schedule(world)
    change = change_for(world, schedule_id)
    shown = text_of(world, schedule_id, change)
    assert "$75.00" in shown
    assert "starting January 1, 2027" in shown  # the next due date, dates unchanged
    assert "I give Test Church 001" in shown  # no name: P05 cannot open one
    auth_id = world.service.record_change_authorization(
        world.conn, schedule_id, change, shown_text_sha256=sha(shown), at=EPOCH
    )
    auth = world.ledger.authorizations[auth_id]
    assert auth.text == shown
    assert auth.schedule_id == schedule_id
    assert auth.payment_method_id == change.payment_method_id
    assert auth.kind is AuthorizationKind.RECURRING_CARD
    assert auth.wording_version == CHANGE_WORDING_VERSIONS[AuthorizationKind.RECURRING_CARD]
    assert auth.accepted_at == EPOCH


def test_a_change_whose_wording_differs_from_what_was_shown_is_refused(world: World) -> None:
    schedule_id = active_schedule(world)
    change = change_for(world, schedule_id)
    shown = text_of(world, schedule_id, change)
    before = dict(world.ledger.authorizations)
    with pytest.raises(Conflict, match="review it again"):
        world.service.record_change_authorization(
            world.conn, schedule_id, replace(change, amount_cents=Cents(8000)),
            shown_text_sha256=sha(shown), at=EPOCH,
        )  # fmt: skip
    assert world.ledger.authorizations == before
    assert REVIEW_AGAIN.startswith("The wording changed")


def test_new_dates_follow_the_start_date(world: World) -> None:
    schedule_id = active_schedule(world)
    start = TODAY + timedelta(days=16)  # the 17th
    change = change_for(
        world, schedule_id, cadence=Cadence.SEMIMONTHLY, start_date=start, anchor_day_1=2,
        anchor_day_2=17,
    )  # fmt: skip
    assert "twice a month, on the 2nd and the 17th" in text_of(world, schedule_id, change)
    with pytest.raises(InvalidInput):
        text_of(world, schedule_id, replace(change, anchor_day_1=3))


@pytest.mark.parametrize(
    ("start", "day", "fits"),
    [
        (date(2027, 2, 28), 31, True),  # the 31st, starting on February's last day
        (date(2027, 2, 28), 29, True),
        (date(2027, 2, 28), 28, True),
        (date(2027, 2, 28), 27, False),
        (date(2027, 2, 27), 31, False),  # not the month's last day
        (date(2027, 1, 30), 31, False),  # January has a 31st
    ],
)
def test_a_monthly_day_past_a_short_months_end_starts_on_its_last_day(
    world: World, start: date, day: int, fits: bool
) -> None:
    """Fix-round-3 item 2: a giver moving to the 31st may start in February."""
    schedule_id = active_schedule(world)
    change = change_for(
        world, schedule_id, cadence=Cadence.MONTHLY, start_date=start, anchor_day_1=day
    )
    if fits:
        assert f"every month on the {day}" in text_of(world, schedule_id, change)
    else:
        with pytest.raises(InvalidInput, match="not the days"):
            text_of(world, schedule_id, change)


def test_a_day_past_a_months_end_is_only_for_a_monthly_gift(world: World) -> None:
    schedule_id = active_schedule(world)
    for extra in ({"anchor_day_2": 31}, {"anchor_weekday": 7}):
        change = change_for(
            world, schedule_id, cadence=Cadence.MONTHLY, start_date=date(2027, 2, 28),
            anchor_day_1=31, **extra,
        )  # fmt: skip
        with pytest.raises(InvalidInput, match="not the days"):
            text_of(world, schedule_id, change)
    change = change_for(
        world, schedule_id, cadence=Cadence.WEEKLY, start_date=date(2027, 2, 28),
        anchor_day_1=31,
    )  # fmt: skip
    with pytest.raises(InvalidInput, match="not the days"):
        text_of(world, schedule_id, change)


@pytest.mark.parametrize(
    ("start", "days", "fits"),
    [
        (date(2027, 2, 28), (16, 31), True),  # the 31st on February's last day
        (date(2027, 2, 28), (14, 29), True),
        (date(2027, 2, 28), (15, 31), False),  # not 15 days apart
        (date(2027, 2, 27), (16, 31), False),
        (date(2027, 2, 28), (13, 28), True),  # the days the start gives
    ],
)
def test_twice_a_month_days_past_a_short_months_end(
    world: World, start: date, days: tuple[int, int], fits: bool
) -> None:
    schedule_id = active_schedule(world)
    change = change_for(
        world, schedule_id, cadence=Cadence.SEMIMONTHLY, start_date=start,
        anchor_day_1=days[0], anchor_day_2=days[1],
    )  # fmt: skip
    if fits:
        assert "twice a month" in text_of(world, schedule_id, change)
    else:
        with pytest.raises(InvalidInput, match="not the days"):
            text_of(world, schedule_id, change)


@pytest.mark.parametrize("start", [TODAY - timedelta(days=1), TODAY + timedelta(days=367), None])
def test_new_dates_start_from_today_within_a_year(world: World, start: date | None) -> None:
    schedule_id = active_schedule(world)
    change = change_for(world, schedule_id, cadence=Cadence.MONTHLY, start_date=start)
    with pytest.raises(InvalidInput):
        text_of(world, schedule_id, change)


def test_a_cadence_the_church_does_not_offer_is_refused(world: World) -> None:
    schedule_id = active_schedule(world)
    world.tenancy.set(features=Features(cadences=frozenset({Cadence.MONTHLY})))
    change = change_for(
        world, schedule_id, cadence=Cadence.WEEKLY, start_date=TODAY, anchor_weekday=2
    )
    with pytest.raises(InvalidInput):
        text_of(world, schedule_id, change)


def test_a_covered_fee_must_be_the_one_worked_out_today(world: World) -> None:
    schedule_id = active_schedule(world)
    good = change_for(
        world, schedule_id, amount_cents=Cents(10_000), fee_cover_cents=Cents(330),
        fee_rate=STANDARD_CARD_RATE, method_kind=MethodKind.CARD,
    )  # fmt: skip
    assert "$3.30 is the amount I chose to add" in text_of(world, schedule_id, good)
    for bad in (
        replace(good, fee_cover_cents=Cents(300)),  # not today's fee
        replace(good, fee_cover_cents=Cents(0)),  # a rate with no fee
    ):
        with pytest.raises(InvalidInput):
            text_of(world, schedule_id, bad)
    world.tenancy.set(features=Features(cover_fee=False))
    with pytest.raises(InvalidInput):
        text_of(world, schedule_id, good)


def test_the_amount_must_be_within_the_churchs_limits(world: World) -> None:
    schedule_id = active_schedule(world)
    world.tenancy.set(limits=Limits(Cents(500), Cents(6000)))
    with pytest.raises(InvalidInput):
        text_of(world, schedule_id, change_for(world, schedule_id))


def test_a_method_of_another_kind_than_said_or_offered_is_refused(world: World) -> None:
    schedule_id = active_schedule(world)
    with pytest.raises(InvalidInput):
        text_of(world, schedule_id, change_for(world, schedule_id, method_kind=MethodKind.BANK))
    world.tenancy.set(features=Features(card=False))
    with pytest.raises(InvalidInput):
        text_of(world, schedule_id, change_for(world, schedule_id))


def test_another_givers_or_an_unusable_method_is_refused(world: World) -> None:
    schedule_id = active_schedule(world)
    change = change_for(world, schedule_id)
    method = world.givers.methods[change.payment_method_id]
    world.givers.methods[method.id] = replace(method, status=PaymentMethodStatus.BLOCKED)
    with pytest.raises(Conflict):
        text_of(world, schedule_id, change)
    world.givers.methods[method.id] = replace(method, giver_id=new_uuid())  # type: ignore[arg-type]
    with pytest.raises(Conflict):
        text_of(world, schedule_id, change)


@pytest.mark.parametrize("status", [ScheduleStatus.PENDING_SETUP, ScheduleStatus.CANCELLED])
def test_only_a_set_up_uncancelled_schedule_is_changed(
    world: World, status: ScheduleStatus
) -> None:
    schedule_id = active_schedule(world)
    change = change_for(world, schedule_id)
    world.scheduler.rows[schedule_id].status = status
    with pytest.raises(Conflict):
        text_of(world, schedule_id, change)
    with pytest.raises(NotFound):
        text_of(world, ScheduleId(new_uuid()), change)


def test_a_schedule_whose_fund_is_gone_cannot_be_worded(world: World) -> None:
    schedule_id = active_schedule(world)
    change = change_for(world, schedule_id)
    world.ledger.funds.clear()
    with pytest.raises(NotFound):
        text_of(world, schedule_id, change)


def test_a_bank_schedule_change_has_the_bank_wording(world: World) -> None:
    schedule_id = active_schedule(world, MethodKind.BANK)
    text = text_of(world, schedule_id, change_for(world, schedule_id))
    assert "Permission For A Repeating Bank Gift" in text


def test_checkout_without_its_pool_refuses_to_start_or_sweep(world: World) -> None:
    service = CheckoutService(
        tenancy=world.tenancy, givers=world.givers, ledger=world.ledger,  # type: ignore[arg-type]
        scheduler=world.scheduler, reconcile=world.reconcile,  # type: ignore[arg-type]
        providers=world.factory, enqueue_email=world.outbox,  # type: ignore[arg-type]
        vault=object(), return_urls=world.service._urls, reads=world.reads,  # type: ignore[arg-type]
    )  # fmt: skip
    with pytest.raises(ConfigError):
        service.expire_abandoned(world.tenant_id, at=EPOCH)
    assert _conforms(service) is service
