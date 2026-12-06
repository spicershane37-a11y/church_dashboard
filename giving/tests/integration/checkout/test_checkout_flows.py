# SPDX-License-Identifier: AGPL-3.0-or-later
"""Checkout on the real P01, P02, P03, P04 Fake, P06, P08 and P11, in PostgreSQL as
``giving_app`` (R6): starting in two transactions, completing by return and webhook, the money
recorded first when the real P02 refuses the method (review checkout F1), the sweep isolating
each item (F2), payments that cannot be the gift's (F3), the wording shown (F5), the return page
opening no key for a final gift (F6), and the completion lock against a real second
transaction (review removal R1)."""

from __future__ import annotations

import hashlib
import threading
from dataclasses import replace
from datetime import date, timedelta
from typing import Any

import pytest

from giving.contracts.checkout import Completed, ReturnOutcome
from giving.contracts.fake_provider import ChargeScript, Scenario
from giving.contracts.ledger import AttemptKind, AttemptStatus, GiftStatus, ScheduleStatus
from giving.contracts.provider import CheckoutStatus, MethodKind, PaymentMethodState
from giving.contracts.scheduler import ScheduleChange
from giving.core.errors import Conflict
from giving.core.ids import AuthorizationId, GiftId, new_uuid
from giving.core.money import Cents
from giving.ledger import Ledger
from giving.providers.fake import FakeProvider
from tests.fixtures.factories import giver_name
from tests.fixtures.pool import CheckedOut
from tests.integration.checkout.support import Giving

pytestmark = pytest.mark.db

TODAY = date(2026, 12, 1)  # EPOCH in the church's zone


def gift_of(giving: Giving, checkout_ref: str) -> GiftId:
    ((gift_id,),) = giving.rows("select id from gifts where checkout_ref = %s", checkout_ref)
    return GiftId(gift_id)


def status_of(giving: Giving, gift_id: GiftId) -> GiftStatus:
    ((status,),) = giving.rows("select status from gifts where id = %s", gift_id)
    return GiftStatus(status)


def schedule_status(giving: Giving, schedule_id: object) -> str:
    ((status,),) = giving.rows("select status from schedules where id = %s", schedule_id)
    return str(status)


def complete(giving: Giving, checkout_ref: str) -> Completed:
    result = giving.fake.fetch_checkout(checkout_ref)
    with giving.tx() as conn:
        return giving.checkout.complete_checkout(conn, result, at=giving.now())


def back(giving: Giving, reference: object) -> ReturnOutcome:
    return giving.checkout.complete_from_return(
        giving.church.tenant_id, reference=str(reference), checkout_ref=None, at=giving.now()
    )


def outbox(giving: Giving, kind: str) -> list[str]:
    rows = giving.rows("select dedupe_key from outbox_emails where kind = %s", kind)
    return [r[0] for r in rows]


def alerts(giving: Giving, code: str) -> list[str]:
    return [k for k in outbox(giving, "officer_alert") if k.startswith(f"officer_alert:{code}:")]


def keys_opened(giving: Giving) -> int:
    ((n,),) = giving.rows("select count(*) from audit_log where action = 'provider.key_opened'")
    return int(n)


def later(giving: Giving, delta: timedelta) -> None:
    giving.stack.clock.advance(delta)
    giving.fake.advance()


# --- Start --------------------------------------------------------------------------------


def test_a_one_time_gift_is_pending_on_its_page_after_start(giving: Giving) -> None:
    redirect = giving.checkout.start(giving.church.tenant_id, giving.one_time(), at=giving.now())
    gift_id = gift_of(giving, redirect.checkout_ref)
    assert status_of(giving, gift_id) is GiftStatus.PENDING
    with giving.tx() as conn:
        attempt = giving.stack.ledger.latest_attempt(conn, gift_id, kind=AttemptKind.CHECKOUT)
    assert attempt is not None
    assert attempt.status is AttemptStatus.STARTED
    assert attempt.checkout_ref == redirect.checkout_ref


def test_start_on_the_untouched_stack(pure_giving: Giving) -> None:
    giving = pure_giving
    redirect = giving.checkout.start(giving.church.tenant_id, giving.one_time(), at=giving.now())
    assert status_of(giving, gift_of(giving, redirect.checkout_ref)) is GiftStatus.PENDING


def test_a_crash_after_the_page_was_made_is_settled_by_the_sweep(
    giving: Giving, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review F4: the first transaction committed, the processor made the page, then the
    second transaction failed. The sweep replays the identical request with the same key,
    learns the same page, names it and settles it."""
    real = Ledger.set_checkout_ref

    def crash(*args: Any, **kw: Any) -> None:
        raise Conflict("the connection was lost")

    monkeypatch.setattr(Ledger, "set_checkout_ref", crash)
    with pytest.raises(Conflict):
        giving.checkout.start(giving.church.tenant_id, giving.one_time(), at=giving.now())
    monkeypatch.setattr(Ledger, "set_checkout_ref", real)
    ((gift_id, status),) = giving.rows("select id, status from gifts")
    assert status == "created"
    later(giving, timedelta(minutes=61))
    assert giving.checkout.expire_abandoned(giving.church.tenant_id, at=giving.now()) == 1
    assert status_of(giving, gift_id) is GiftStatus.CANCELLED
    assert giving.fake.calls.count("create_checkout") == 2  # asked once, replayed once
    ((ref,),) = giving.rows("select checkout_ref from gifts where id = %s", gift_id)
    assert giving.fake.fetch_checkout(ref).status is CheckoutStatus.EXPIRED


# --- Completing ---------------------------------------------------------------------------


def test_a_card_gift_paid_and_returned_is_recorded_once(giving: Giving) -> None:
    redirect = giving.checkout.start(giving.church.tenant_id, giving.one_time(), at=giving.now())
    gift_id = gift_of(giving, redirect.checkout_ref)
    giving.fake.complete_checkout(redirect.checkout_ref, method_kind=MethodKind.CARD)

    assert back(giving, gift_id) is ReturnOutcome.COMPLETED
    again = complete(giving, redirect.checkout_ref)

    assert again == Completed(gift_id=gift_id, schedule_id=None, already=True)
    assert status_of(giving, gift_id) is GiftStatus.SUCCEEDED
    assert len(outbox(giving, "gift_receipt")) == 1


def test_a_card_gift_paid_is_recorded_on_the_untouched_stack(pure_giving: Giving) -> None:
    giving = pure_giving
    redirect = giving.checkout.start(giving.church.tenant_id, giving.one_time(), at=giving.now())
    giving.fake.complete_checkout(redirect.checkout_ref, method_kind=MethodKind.CARD)
    assert complete(giving, redirect.checkout_ref).already is False


def test_a_final_gift_opens_no_key_on_the_return_page(giving: Giving) -> None:
    """Review F6: the public page writes no audit row and asks the processor nothing."""
    redirect = giving.checkout.start(giving.church.tenant_id, giving.one_time(), at=giving.now())
    gift_id = gift_of(giving, redirect.checkout_ref)
    giving.fake.complete_checkout(redirect.checkout_ref, method_kind=MethodKind.CARD)
    complete(giving, redirect.checkout_ref)
    opened, calls = keys_opened(giving), len(giving.fake.calls)
    for _ in range(3):
        assert back(giving, gift_id) is ReturnOutcome.COMPLETED
    assert (keys_opened(giving), len(giving.fake.calls)) == (opened, calls)


def test_a_bank_gift_processing_then_succeeding(giving: Giving) -> None:
    request = giving.one_time(method_kind=MethodKind.BANK)
    redirect = giving.checkout.start(giving.church.tenant_id, request, at=giving.now())
    gift_id = gift_of(giving, redirect.checkout_ref)
    giving.fake.complete_checkout(
        redirect.checkout_ref, method_kind=MethodKind.BANK, script=ChargeScript(Scenario.SUCCEED)
    )
    assert back(giving, gift_id) is ReturnOutcome.COMPLETED
    assert status_of(giving, gift_id) is GiftStatus.PROCESSING
    later(giving, timedelta(days=5))
    assert complete(giving, redirect.checkout_ref).already is False
    assert status_of(giving, gift_id) is GiftStatus.SUCCEEDED


def test_a_monthly_card_gift_starting_today_activates_its_schedule(giving: Giving) -> None:
    redirect = giving.checkout.start(
        giving.church.tenant_id, giving.recurring(TODAY), at=giving.now()
    )
    giving.fake.complete_checkout(redirect.checkout_ref, method_kind=MethodKind.CARD)
    done = complete(giving, redirect.checkout_ref)
    assert done.already is False
    assert schedule_status(giving, done.schedule_id) == ScheduleStatus.ACTIVE.value
    assert len(outbox(giving, "schedule_confirmation")) == 1


def test_two_first_pages_of_a_new_giver_share_one_customer_and_both_complete(
    giving: Giving,
) -> None:
    """Review F1's trigger (E1) is gone with decision 5: a new giver who opens a one-time page
    and a monthly page before finishing either gets one processor customer, made before the
    first page, so the real P02 saves the monthly page's method and the schedule starts."""
    tid = giving.church.tenant_id
    once = giving.checkout.start(tid, giving.one_time(), at=giving.now())
    monthly = giving.checkout.start(tid, giving.recurring(TODAY), at=giving.now())
    assert {giving.fake.fetch_checkout(r.checkout_ref).customer_ref for r in (once, monthly)} == {
        giving.rows("select processor_customer_ref from givers")[0][0]
    }
    giving.fake.complete_checkout(once.checkout_ref, method_kind=MethodKind.CARD)
    giving.fake.complete_checkout(monthly.checkout_ref, method_kind=MethodKind.CARD)
    assert complete(giving, once.checkout_ref).already is False
    done = complete(giving, monthly.checkout_ref)
    assert schedule_status(giving, done.schedule_id) == "active"
    assert giving.fake.calls.count("create_customer") == 1


def test_the_money_is_recorded_when_the_real_givers_refuse_the_method(giving: Giving) -> None:
    """Review F1 (BLOCKER), R4: the real P02 refuses the monthly page's method (here: the
    giver was erased while the page was open). The first gift of the monthly gift is still
    recorded, the officers alerted, and the schedule waits for a person (an erased giver is
    sent no receipt: notify, review N6)."""
    tid = giving.church.tenant_id
    monthly = giving.checkout.start(tid, giving.recurring(TODAY), at=giving.now())
    giving.fake.complete_checkout(monthly.checkout_ref, method_kind=MethodKind.CARD)
    ((giver_id,),) = giving.rows("select id from givers")
    with giving.tx() as conn:
        giving.stack.givers.erase(conn, giver_id, vault=giving.stack.vault, at=giving.now())

    done = complete(giving, monthly.checkout_ref)

    gift_id = gift_of(giving, monthly.checkout_ref)
    assert done == Completed(gift_id=gift_id, schedule_id=done.schedule_id, already=False)
    assert status_of(giving, gift_id) is GiftStatus.SUCCEEDED
    assert giving.rows("select count(*) from unmatched_payments") == [(0,)]
    assert outbox(giving, "gift_receipt") == []
    assert schedule_status(giving, done.schedule_id) == "pending_setup"
    assert giving.rows("select count(*) from payment_methods") == [(0,)]
    assert alerts(giving, "schedule_not_started") != []
    # The processor's event for the same page later changes nothing and never raises.
    assert complete(giving, monthly.checkout_ref).already is True


def test_the_money_is_recorded_first_on_the_untouched_stack(pure_giving: Giving) -> None:
    giving = pure_giving
    tid = giving.church.tenant_id
    once = giving.checkout.start(tid, giving.one_time(), at=giving.now())
    monthly = giving.checkout.start(tid, giving.recurring(TODAY), at=giving.now())
    giving.fake.complete_checkout(once.checkout_ref, method_kind=MethodKind.CARD)
    giving.fake.complete_checkout(monthly.checkout_ref, method_kind=MethodKind.CARD)
    complete(giving, once.checkout_ref)
    complete(giving, monthly.checkout_ref)
    assert status_of(giving, gift_of(giving, monthly.checkout_ref)) is GiftStatus.SUCCEEDED


def test_a_bank_method_without_a_mandate_takes_the_checkouts(
    giving: Giving, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Contract-gaps 10: with Stripe the saved method carries no mandate (the shape the Fake
    must give after the providers fix); the real P02 refuses an active bank method without
    one, so P05 saves it with the checkout's mandate."""
    real = FakeProvider.fetch_payment_method

    def stripe_shaped(self: FakeProvider, ref: str) -> PaymentMethodState:
        return replace(real(self, ref), mandate_ref=None)

    monkeypatch.setattr(FakeProvider, "fetch_payment_method", stripe_shaped)
    redirect = giving.checkout.start(
        giving.church.tenant_id, giving.recurring(TODAY, kind=MethodKind.BANK), at=giving.now()
    )
    result = giving.fake.complete_checkout(redirect.checkout_ref, method_kind=MethodKind.BANK)
    done = complete(giving, redirect.checkout_ref)
    assert schedule_status(giving, done.schedule_id) == "active"
    assert giving.rows("select mandate_ref from payment_methods") == [(result.mandate_ref,)]


def test_a_payment_of_another_kind_is_unmatched_by_the_real_ledger(giving: Giving) -> None:
    """Review F3, E3: the page offered a card only but a bank debit came back; the real P03
    refuses it on the gift, so it is recorded once it has succeeded, and alerted."""
    request = giving.one_time(method_kind=MethodKind.CARD)
    redirect = giving.checkout.start(giving.church.tenant_id, request, at=giving.now())
    gift_id = gift_of(giving, redirect.checkout_ref)
    giving.fake.complete_checkout(redirect.checkout_ref, method_kind=MethodKind.CARD)
    result = giving.fake.fetch_checkout(redirect.checkout_ref)
    payment = giving.fake.fetch_payment(result.payment_ref or "")
    other = replace(payment, method_kind=MethodKind.BANK)
    real = FakeProvider.fetch_payment
    FakeProvider.fetch_payment = lambda self, ref: other  # type: ignore[method-assign,assignment]
    try:
        with giving.tx() as conn:
            done = giving.checkout.complete_checkout(conn, result, at=giving.now())
    finally:
        FakeProvider.fetch_payment = real  # type: ignore[method-assign]
    assert done.already is False
    assert status_of(giving, gift_id) is GiftStatus.PENDING
    rows = giving.rows("select id, reason_code from unmatched_payments")
    assert [r[1] for r in rows] == ["method_kind_differs"]
    assert alerts(giving, "unmatched_payment") == [
        f"officer_alert:unmatched_payment:{rows[0][0]}:2026-12-01:{giving.church.officer}"
    ]


def test_an_unmatched_payment_is_alerted_once_whatever_the_day(giving: Giving) -> None:
    """Review R12, with the real outbox (which de-duplicates per day): seen again the next
    day, the same unmatched payment is not alerted again."""
    tid = giving.church.tenant_id
    redirect = giving.checkout.start(tid, giving.one_time(), at=giving.now())
    giving.fake.complete_checkout(
        redirect.checkout_ref, method_kind=MethodKind.CARD, pay_twice=True
    )
    complete(giving, redirect.checkout_ref)
    second = next(
        s for s in giving.fake._checkouts.values() if s.ref != redirect.checkout_ref
    )  # the second tab's page
    assert complete(giving, second.ref).already is False
    later(giving, timedelta(days=1))
    assert complete(giving, second.ref).already is True
    assert len(alerts(giving, "unmatched_payment")) == 1
    assert [r[0] for r in giving.rows("select reason_code from unmatched_payments")] == [
        "duplicate_payment"
    ]


# --- The completion lock against a real second transaction (review removal R1) -------------


def test_two_completions_at_once_run_one_after_the_other(giving: Giving) -> None:
    redirect = giving.checkout.start(giving.church.tenant_id, giving.one_time(), at=giving.now())
    giving.fake.complete_checkout(redirect.checkout_ref, method_kind=MethodKind.CARD)
    result = giving.fake.fetch_checkout(redirect.checkout_ref)
    first_done, second_may_start = threading.Event(), threading.Event()
    answers: dict[str, Any] = {}

    def first() -> None:
        with giving.tx() as conn:
            answers["first"] = giving.checkout.complete_checkout(conn, result, at=giving.now())
            first_done.set()
            second_may_start.wait(5)
            # Hold the transaction open a moment while the second one tries.
            threading.Event().wait(0.5)

    def second() -> None:
        first_done.wait(5)
        second_may_start.set()
        try:
            with giving.tx() as conn:
                answers["second"] = giving.checkout.complete_checkout(conn, result, at=giving.now())
        except Exception as exc:  # noqa: BLE001 - recorded for the assertion below
            answers["second"] = exc

    threads = [threading.Thread(target=first), threading.Thread(target=second)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert answers["first"].already is False
    assert isinstance(answers["second"], Completed)
    assert answers["second"].already is True
    assert len(outbox(giving, "gift_receipt")) == 1


# --- The sweep ------------------------------------------------------------------------------


def test_an_expired_page_is_cancelled_by_the_sweep(giving: Giving) -> None:
    redirect = giving.checkout.start(giving.church.tenant_id, giving.one_time(), at=giving.now())
    gift_id = gift_of(giving, redirect.checkout_ref)
    later(giving, timedelta(hours=2))
    assert giving.fake.fetch_checkout(redirect.checkout_ref).status is CheckoutStatus.EXPIRED
    assert giving.checkout.expire_abandoned(giving.church.tenant_id, at=giving.now()) == 1
    assert status_of(giving, gift_id) is GiftStatus.CANCELLED


def test_one_stuck_checkout_never_blocks_the_rest(
    giving: Giving, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review F2, E2: one page's completion fails on every sweep; another giver's expired
    page is still cancelled, the stuck one is counted, set aside after its tries and alerted."""
    tid = giving.church.tenant_id
    stuck = giving.checkout.start(tid, giving.one_time(n=1), at=giving.now())
    other = giving.checkout.start(tid, giving.one_time(n=2), at=giving.now())
    stuck_gift = gift_of(giving, stuck.checkout_ref)
    real = FakeProvider.fetch_checkout

    def broken(self: FakeProvider, ref: str) -> Any:
        if ref == stuck.checkout_ref:
            raise Conflict("this page cannot be read")
        return real(self, ref)

    monkeypatch.setattr(FakeProvider, "fetch_checkout", broken)
    later(giving, timedelta(hours=2))
    assert giving.checkout.expire_abandoned(tid, at=giving.now()) == 1
    assert status_of(giving, gift_of(giving, other.checkout_ref)) is GiftStatus.CANCELLED
    for _ in range(6):
        later(giving, timedelta(hours=1))
        giving.checkout.expire_abandoned(tid, at=giving.now())
    rows = giving.rows("select status, tries, last_error_code from stuck_items")
    assert rows == [("set_aside", 5, "conflict")]
    assert alerts(giving, "item_set_aside") == [
        f"officer_alert:item_set_aside:{stuck_gift}:2026-12-01:{giving.church.officer}"
    ]


def test_the_sweep_on_the_untouched_stack(pure_giving: Giving) -> None:
    giving = pure_giving
    redirect = giving.checkout.start(giving.church.tenant_id, giving.one_time(), at=giving.now())
    later(giving, timedelta(hours=2))
    assert giving.checkout.expire_abandoned(giving.church.tenant_id, at=giving.now()) == 1
    assert status_of(giving, gift_of(giving, redirect.checkout_ref)) is GiftStatus.CANCELLED
    assert giving.rows("select count(*) from stuck_items") == [(0,)]


def test_a_set_up_is_cancelled_only_once_the_processor_says_expired(giving: Giving) -> None:
    """Review F8: the set-up page is stored (``set_setup_checkout``) and asked about."""
    tid = giving.church.tenant_id
    redirect = giving.checkout.start(
        tid, giving.recurring(TODAY + timedelta(days=10)), at=giving.now()
    )
    ((schedule_id, ref, account),) = giving.rows(
        "select id, setup_checkout_ref, setup_provider_account_id from schedules"
    )
    assert (ref, account) == (redirect.checkout_ref, giving.church.account_id)
    giving.stack.clock.advance(timedelta(minutes=61))
    # Not expired at the processor yet (the fake has not moved on): left alone.
    assert giving.fake.fetch_checkout(ref).status is CheckoutStatus.OPEN
    assert giving.checkout.expire_abandoned(tid, at=giving.now()) == 0
    giving.fake.advance()
    assert giving.checkout.expire_abandoned(tid, at=giving.now()) == 1
    assert schedule_status(giving, schedule_id) == "cancelled"
    assert len(outbox(giving, "schedule_cancelled")) == 1


def test_a_set_up_finished_but_never_reported_is_completed_by_the_sweep(giving: Giving) -> None:
    tid = giving.church.tenant_id
    redirect = giving.checkout.start(
        tid, giving.recurring(TODAY + timedelta(days=10)), at=giving.now()
    )
    giving.fake.complete_checkout(redirect.checkout_ref, method_kind=MethodKind.CARD)
    later(giving, timedelta(hours=2))
    assert giving.checkout.expire_abandoned(tid, at=giving.now()) == 0
    ((status,),) = giving.rows("select status from schedules")
    assert status == "active"


def test_a_set_up_page_names_its_page_and_activates_on_return(giving: Giving) -> None:
    request = giving.recurring(TODAY + timedelta(days=10))
    redirect = giving.checkout.start(giving.church.tenant_id, request, at=giving.now())
    ((schedule_id,),) = giving.rows("select id from schedules")
    assert back(giving, schedule_id) is ReturnOutcome.NOT_FINISHED
    giving.fake.complete_checkout(redirect.checkout_ref, method_kind=MethodKind.CARD)
    assert back(giving, schedule_id) is ReturnOutcome.COMPLETED
    assert schedule_status(giving, schedule_id) == "active"


# --- What the giver was shown (review F5) -----------------------------------------------------


def test_the_text_shown_before_midnight_is_not_stored_after_it(giving: Giving) -> None:
    """E6: shown on December 1st, pressed on December 2nd: refused, nothing written."""
    request = giving.recurring(TODAY + timedelta(days=10))
    giving.stack.clock.set(giving.now().replace(hour=5, minute=1) + timedelta(days=1))
    with pytest.raises(Conflict):
        giving.checkout.start(giving.church.tenant_id, request, at=giving.now())
    assert giving.rows("select count(*) from schedules") == [(0,)]
    assert giving.rows("select count(*) from authorizations") == [(0,)]


def test_the_email_confirming_a_change_does_not_carry_the_givers_name(giving: Giving) -> None:
    """Lead decision at the integration: the "your repeating gift has changed" email carries
    the change's wording, which names no giver (P05 cannot open identity), and nothing else
    adds the name. The first confirmation, made from the giver's own form, does name them."""
    tid = giving.church.tenant_id
    redirect = giving.checkout.start(tid, giving.recurring(TODAY, n=7), at=giving.now())
    giving.fake.complete_checkout(redirect.checkout_ref, method_kind=MethodKind.CARD)
    done = complete(giving, redirect.checkout_ref)
    assert done.schedule_id is not None
    giving.stack.delivery.deliver_due(giving.stack.pool, tid)  # the first confirmation goes
    ((method_id,),) = giving.rows(
        "select payment_method_id from schedules where id = %s", done.schedule_id
    )
    change = ScheduleChange(
        payment_method_id=method_id,
        authorization_id=AuthorizationId(new_uuid()),  # filled in once recorded (P05 note)
        amount_cents=Cents(7000),
        method_kind=MethodKind.CARD,
    )
    with giving.tx() as conn:
        text = giving.checkout.authorization_text_for_change(
            conn, done.schedule_id, change, at=giving.now()
        )
        made = giving.checkout.record_change_authorization(
            conn, done.schedule_id, change,
            shown_text_sha256=hashlib.sha256(text.encode()).digest(), at=giving.now(),
        )  # fmt: skip
        giving.stack.scheduler.change_schedule(
            conn, done.schedule_id, replace(change, authorization_id=made), at=giving.now()
        )
    giving.stack.delivery.deliver_due(giving.stack.pool, tid)
    emails = {
        part.split("(", 1)[1].split(",", 1)[0]: part
        for part in giving.stack.sent.getvalue().split("----- outbox email ")[1:]
    }
    assert giver_name(7) in emails["schedule_confirmation"]  # the giver's own permission
    assert giver_name(7) not in emails["schedule_changed"]
    assert "$70.00" in emails["schedule_changed"]


@pytest.mark.parametrize("recurring", [False, True])
def test_the_return_page_holds_no_connection_while_the_processor_is_asked(
    giving: Giving, recurring: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R5 on the real stack: every processor read of the return page happens while the pool
    has no connection checked out, so no transaction (and no row or advisory lock) is held
    across it (integration-seams section 7)."""
    request = giving.recurring(TODAY) if recurring else giving.one_time()
    redirect = giving.checkout.start(giving.church.tenant_id, request, at=giving.now())
    gift_id = gift_of(giving, redirect.checkout_ref)
    giving.fake.complete_checkout(redirect.checkout_ref, method_kind=MethodKind.CARD)
    fake = giving.fake
    # Counted exactly at getconn/putconn (tests/fixtures/pool.py), not from the pool's
    # statistics, which lag behind a returned connection (the old flake: [1, 1] == [2, 2]).
    out = CheckedOut(giving.stack.pool, monkeypatch)
    in_use: list[tuple[str, int]] = []
    for name in ("fetch_checkout", "fetch_payment", "fetch_payment_method"):
        original = getattr(fake, name)

        def watched(*args: Any, _name: str = name, _original: Any = original) -> Any:
            in_use.append((_name, out.count))
            return _original(*args)

        monkeypatch.setattr(fake, name, watched)
    assert back(giving, gift_id) is ReturnOutcome.COMPLETED
    asked = {name for name, _ in in_use}
    assert {"fetch_checkout", "fetch_payment"} <= asked
    assert ("fetch_payment_method" in asked) is recurring
    assert [count for _, count in in_use] == [0] * len(in_use)
    assert out.count == 0  # every connection the page took was given back
    assert status_of(giving, gift_id) is GiftStatus.SUCCEEDED
