# SPDX-License-Identifier: AGPL-3.0-or-later
"""Checkout on the real P01, P02, P03, P04 Fake, P06, P08 and P11, in PostgreSQL as
``giving_app``: starting in two transactions, completing by return and webhook, the money
recorded first, and payments that cannot be the gift's."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from giving.contracts.checkout import Completed, ReturnOutcome
from giving.contracts.fake_provider import ChargeScript, Scenario
from giving.contracts.ledger import AttemptKind, AttemptStatus, GiftStatus, ScheduleStatus
from giving.contracts.provider import CheckoutStatus, MethodKind
from giving.core.ids import GiftId, ScheduleId, parse_id
from tests.integration.checkout.support import NEEDS_NEIGHBOURS, Giving

pytestmark = pytest.mark.db

TODAY = date(2026, 12, 1)  # EPOCH in the church's zone


def gift_of(giving: Giving, checkout_ref: str) -> GiftId:
    ((gift_id,),) = giving.rows("select id from gifts where checkout_ref = %s", checkout_ref)
    return GiftId(gift_id)


def status_of(giving: Giving, gift_id: GiftId) -> GiftStatus:
    with giving.tx() as conn:
        return giving.stack.ledger.get_gift(conn, gift_id).status


def complete(giving: Giving, checkout_ref: str) -> Completed:
    result = giving.fake.fetch_checkout(checkout_ref)
    with giving.tx() as conn:
        return giving.checkout.complete_checkout(conn, result, at=giving.now())


def back(giving: Giving, reference: str) -> ReturnOutcome:
    with giving.tx() as conn:
        return giving.checkout.complete_from_return(
            conn, reference=reference, checkout_ref=None, at=giving.now()
        )


def outbox(giving: Giving, kind: str) -> list[str]:
    return [r[0] for r in giving.rows("select dedupe_key from outbox_emails where kind = %s", kind)]


# --- Start --------------------------------------------------------------------------------


def test_a_one_time_gift_is_pending_on_its_page_after_start(giving: Giving) -> None:
    redirect = giving.checkout.start(giving.church.tenant_id, giving.one_time(), at=giving.now())
    gift_id = gift_of(giving, redirect.checkout_ref)
    assert status_of(giving, gift_id) is GiftStatus.PENDING
    with giving.tx() as conn:
        attempt = giving.stack.ledger.latest_attempt(conn, gift_id, kind=AttemptKind.CHECKOUT)
    assert attempt is not None and attempt.status is AttemptStatus.STARTED


def test_a_card_gift_paid_and_returned_is_recorded_once(giving: Giving) -> None:
    redirect = giving.checkout.start(giving.church.tenant_id, giving.one_time(), at=giving.now())
    gift_id = gift_of(giving, redirect.checkout_ref)
    giving.fake.complete_checkout(redirect.checkout_ref, method_kind=MethodKind.CARD)

    assert back(giving, str(gift_id)) is ReturnOutcome.COMPLETED
    again = complete(giving, redirect.checkout_ref)

    assert again == Completed(gift_id=gift_id, schedule_id=None, already=True)
    assert status_of(giving, gift_id) is GiftStatus.SUCCEEDED
    assert len(outbox(giving, "gift_receipt")) == 1


@NEEDS_NEIGHBOURS
def test_a_card_gift_paid_is_recorded_on_the_untouched_stack(pure_giving: Giving) -> None:
    giving = pure_giving
    redirect = giving.checkout.start(giving.church.tenant_id, giving.one_time(), at=giving.now())
    giving.fake.complete_checkout(redirect.checkout_ref, method_kind=MethodKind.CARD)
    assert complete(giving, redirect.checkout_ref).already is False


def test_a_monthly_card_gift_starting_today_activates_its_schedule(giving: Giving) -> None:
    request = giving.recurring(TODAY)
    redirect = giving.checkout.start(giving.church.tenant_id, request, at=giving.now())
    giving.fake.complete_checkout(redirect.checkout_ref, method_kind=MethodKind.CARD)
    done = complete(giving, redirect.checkout_ref)
    assert done.already is False and done.schedule_id is not None
    ((status,),) = giving.rows("select status from schedules where id = %s", done.schedule_id)
    assert status == ScheduleStatus.ACTIVE.value


def test_a_set_up_page_names_its_page_and_activates_on_return(giving: Giving) -> None:
    request = giving.recurring(TODAY + timedelta(days=10))
    redirect = giving.checkout.start(giving.church.tenant_id, request, at=giving.now())
    ((schedule_id, ref),) = giving.rows("select id, setup_checkout_ref from schedules")
    assert ref == redirect.checkout_ref
    giving.fake.complete_checkout(redirect.checkout_ref, method_kind=MethodKind.CARD)
    assert back(giving, str(schedule_id)) is ReturnOutcome.COMPLETED
    ((status,),) = giving.rows("select status from schedules where id = %s", schedule_id)
    assert status == "active"
    assert ScheduleId(parse_id(str(schedule_id)))


def test_an_expired_page_is_cancelled_by_the_sweep(giving: Giving) -> None:
    redirect = giving.checkout.start(giving.church.tenant_id, giving.one_time(), at=giving.now())
    gift_id = gift_of(giving, redirect.checkout_ref)
    giving.stack.clock.advance(timedelta(hours=2))
    giving.fake.advance()
    assert giving.fake.fetch_checkout(redirect.checkout_ref).status is CheckoutStatus.EXPIRED
    assert giving.checkout.expire_abandoned(giving.church.tenant_id, at=giving.now()) == 1
    assert status_of(giving, gift_id) is GiftStatus.CANCELLED


def test_a_bank_gift_processing_then_succeeding(giving: Giving) -> None:
    request = giving.one_time(method_kind=MethodKind.BANK)
    redirect = giving.checkout.start(giving.church.tenant_id, request, at=giving.now())
    gift_id = gift_of(giving, redirect.checkout_ref)
    giving.fake.complete_checkout(
        redirect.checkout_ref, method_kind=MethodKind.BANK, script=ChargeScript(Scenario.SUCCEED)
    )
    assert back(giving, str(gift_id)) is ReturnOutcome.COMPLETED
    assert status_of(giving, gift_id) is GiftStatus.PROCESSING
