# SPDX-License-Identifier: AGPL-3.0-or-later
"""A completed hosted page whose payment reads ``failed`` by the time it is completed (a bank
debit that failed between the page and our read), on the real stack with ``FakeProvider``
(R6). The rule I1-ops applied to the scheduler and to payment events, now on the checkout
path (join note, item 3): **an attempt is closed as failed only once its processor payment is
final and took no money.** The payment is canceled first, with no transaction open (R5); if
the cancel is not confirmed the attempt is held (it keeps blocking, the officers are alerted
and it is listed as set aside, counted by the daily self-check until the payment is final);
money taken after all is recorded (R4).

Both ways a completion arrives are covered: the processor's event (the webhook hands checkout
the payment's state after the cancel) and the giver's return page (checkout cancels itself)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from giving.contracts.checkout import ReturnOutcome
from giving.contracts.fake_provider import ChargeScript, Fault, Scenario
from giving.contracts.ledger import GiftStatus
from giving.contracts.provider import FailureCode, MethodKind
from giving.core.ids import GiftId
from tests.fixtures.pool import CheckedOut
from tests.integration.checkout.support import Giving

pytestmark = pytest.mark.db

FAILS = ChargeScript(
    Scenario.BANK_FAILS, failure_code=FailureCode.ACCOUNT_CLOSED, settle_after=timedelta(days=1)
)


def failed_since_the_page(
    giving: Giving, monkeypatch: pytest.MonkeyPatch
) -> tuple[GiftId, str, list[Any]]:
    """A one-time bank gift whose page completed (the debit processing, so the page reads
    ready) and whose debit fails **right after the page is read**, before its payment is: the
    window in which checkout once closed the attempt as failed on a payment that is not final
    (I1-ops note 6a). Returns the gift, the payment and the page's completion event, signed
    and not yet delivered."""
    request = giving.one_time(method_kind=MethodKind.BANK)
    redirect = giving.checkout.start(giving.church.tenant_id, request, at=giving.now())
    result = giving.fake.complete_checkout(
        redirect.checkout_ref, method_kind=MethodKind.BANK, script=FAILS
    )
    completed = [e for e in giving.fake.take_events() if b"checkout.session.completed" in e.body]
    fake = giving.fake
    failed: list[bool] = []
    for name in ("fetch_checkout", "fetch_event_object"):
        original = getattr(fake, name)

        def then_the_debit_fails(*args: Any, _original: Any = original) -> Any:
            found = _original(*args)
            if not failed:
                failed.append(True)
                giving.stack.clock.advance(timedelta(days=2))
                fake.advance()  # the debit fails; its own events are not delivered here
            return found

        monkeypatch.setattr(fake, name, then_the_debit_fails)
    ((gift_id,),) = giving.rows("select id from gifts where checkout_ref = %s", result.checkout_ref)
    assert result.payment_ref is not None
    return GiftId(gift_id), result.payment_ref, completed


def deliver(giving: Giving, events: list[Any]) -> None:
    for event in events:
        reply = giving.stack.webhooks.receive(
            giving.church.tenant_id, giving.church.account_id, event.body, event.headers
        )
        assert reply.status_code == 200


def attempt_of(giving: Giving, gift_id: GiftId) -> tuple[str, str | None]:
    ((status, code),) = giving.rows(
        "select status, failure_code from gift_attempts where gift_id = %s", gift_id
    )
    return str(status), code


def gift_status(giving: Giving, gift_id: GiftId) -> GiftStatus:
    ((status,),) = giving.rows("select status from gifts where id = %s", gift_id)
    return GiftStatus(status)


def held(giving: Giving) -> list[tuple[str, str]]:
    return [
        (str(r[0]), str(r[1]))
        for r in giving.rows(
            "select subject_id, status from stuck_items where kind = 'held_attempt'"
        )
    ]


def attempt_id(giving: Giving, gift_id: GiftId) -> str:
    ((found,),) = giving.rows("select id::text from gift_attempts where gift_id = %s", gift_id)
    return str(found)


def set_aside_alerts(giving: Giving) -> list[str]:
    return [
        str(r[0])
        for r in giving.rows(
            "select dedupe_key from outbox_emails where kind = 'officer_alert'"
            " and dedupe_key like 'officer_alert:item_set_aside:%%'"
        )
    ]


def back(giving: Giving, gift_id: GiftId) -> ReturnOutcome:
    return giving.checkout.complete_from_return(
        giving.church.tenant_id, reference=str(gift_id), checkout_ref=None, at=giving.now()
    )


@pytest.mark.parametrize("way", ["event", "return"])
def test_a_failed_payment_is_canceled_before_its_attempt_is_closed(
    giving: Giving, way: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    gift_id, payment_ref, completed = failed_since_the_page(giving, monkeypatch)
    if way == "event":
        deliver(giving, completed)
    else:
        assert back(giving, gift_id) is ReturnOutcome.NOTHING_TO_DO
    assert giving.fake.fetch_payment(payment_ref).status.value == "canceled"
    assert gift_status(giving, gift_id) is GiftStatus.FAILED
    assert attempt_of(giving, gift_id) == ("failed", "account_closed")  # final: freed
    assert held(giving) == []
    assert set_aside_alerts(giving) == []


@pytest.mark.parametrize("way", ["event", "return"])
def test_a_failed_payment_whose_cancel_is_not_confirmed_is_held_and_counted(
    giving: Giving, way: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The protection proved by removal (join note, item 3, and item 4 for the counting): the
    attempt stays blocking, the officers are alerted, it is listed as set aside and the daily
    self-check counts it until the payment is final; money taken later is recorded once."""
    gift_id, payment_ref, completed = failed_since_the_page(giving, monkeypatch)
    giving.fake.inject(Fault.CANCEL_FAILS)
    if way == "event":
        deliver(giving, completed)
    else:
        assert back(giving, gift_id) is ReturnOutcome.NOTHING_TO_DO
    assert giving.fake.fetch_payment(payment_ref).status.value == "failed"  # not canceled
    attempt = attempt_id(giving, gift_id)
    assert gift_status(giving, gift_id) is GiftStatus.FAILED
    assert attempt_of(giving, gift_id) == ("requires_action", "account_closed")  # blocking
    assert held(giving) == [(attempt, "set_aside")]
    assert len(set_aside_alerts(giving)) == 1
    report = giving.stack.reconciler.run_self_check(giving.church.tenant_id)
    assert f"held_attempt:{attempt}" in {f.subject_id for f in report.findings}
    assert report.alarming
    # The giver's bank takes the money after all: recorded, once, and no longer held.
    giving.fake.confirm_later(payment_ref)
    deliver(giving, giving.fake.take_events())
    assert gift_status(giving, gift_id) is GiftStatus.SUCCEEDED
    assert attempt_of(giving, gift_id)[0] == "succeeded"
    report = giving.stack.reconciler.run_self_check(giving.church.tenant_id)
    assert f"held_attempt:{attempt}" not in {f.subject_id for f in report.findings}
    assert held(giving) == [(attempt, "resolved")]


def test_a_failed_payment_that_took_the_money_at_the_cancel_is_recorded(
    giving: Giving, monkeypatch: pytest.MonkeyPatch
) -> None:
    gift_id, _, _ = failed_since_the_page(giving, monkeypatch)
    fake = giving.fake
    original = fake.cancel_payment

    def taken_first(ref: str) -> Any:
        fake.confirm_later(ref)  # the debit went through just before the cancel arrived
        return original(ref)

    monkeypatch.setattr(fake, "cancel_payment", taken_first)
    assert back(giving, gift_id) is ReturnOutcome.COMPLETED
    assert gift_status(giving, gift_id) is GiftStatus.SUCCEEDED
    assert attempt_of(giving, gift_id)[0] == "succeeded"
    assert held(giving) == []


def test_the_return_page_cancels_with_no_connection_held(
    giving: Giving, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R5: the cancel, like every processor call of the return page, is made while the pool
    has no connection checked out."""
    gift_id, _, _ = failed_since_the_page(giving, monkeypatch)
    fake = giving.fake
    original = fake.cancel_payment
    in_use: list[int] = []
    # Counted at the program's own getconn and putconn (tests/fixtures/pool.py), not from the
    # pool's statistics, which take a returned connection back in a worker thread: the old
    # count failed now and then under load (R2 F7).
    checked_out = CheckedOut(giving.stack.pool, monkeypatch)

    def watched(ref: str) -> Any:
        in_use.append(checked_out.count)
        return original(ref)

    monkeypatch.setattr(fake, "cancel_payment", watched)
    back(giving, gift_id)
    assert in_use == [0]


# --- The debit failed before the page was read at all (follow-ups note, item 3) -----------


def failed_before_the_page(giving: Giving) -> tuple[GiftId, str, list[Any]]:
    """A one-time bank gift whose page completed and whose debit **failed before anything
    read the page**: the page then reads its method not ready. It once was refused as "not
    ready" and waited for the payment's event, counted by the sweep as failing. Returns the
    gift, the payment and the events of the page and of the failure, not yet delivered."""
    request = giving.one_time(method_kind=MethodKind.BANK)
    redirect = giving.checkout.start(giving.church.tenant_id, request, at=giving.now())
    result = giving.fake.complete_checkout(
        redirect.checkout_ref, method_kind=MethodKind.BANK, script=FAILS
    )
    giving.stack.clock.advance(timedelta(days=2))
    giving.fake.advance()  # the debit fails
    assert not giving.fake.fetch_checkout(redirect.checkout_ref).method_ready
    ((gift_id,),) = giving.rows("select id from gifts where checkout_ref = %s", result.checkout_ref)
    assert result.payment_ref is not None
    return GiftId(gift_id), result.payment_ref, giving.fake.take_events()


def giver_told(giving: Giving, gift_id: GiftId) -> int:
    """The failure notices queued for the gift's attempt (``gift_failed:<attempt id>``)."""
    ((count,),) = giving.rows(
        "select count(*) from outbox_emails where kind = 'gift_failed' and dedupe_key like %s",
        f"%{attempt_id(giving, gift_id)}%",
    )
    return int(count)


def sweep_failures(giving: Giving) -> list[tuple[str, int]]:
    return [
        (str(r[0]), int(r[1]))
        for r in giving.rows(
            "select subject_id, tries from stuck_items where kind = 'checkout_expiry'"
            " and status <> 'resolved'"
        )
    ]


def complete_by(giving: Giving, way: str, gift_id: GiftId, events: list[Any]) -> None:
    if way == "event":
        deliver(giving, [e for e in events if b"checkout.session.completed" in e.body])
    elif way == "return":
        assert back(giving, gift_id) is ReturnOutcome.NOTHING_TO_DO
    else:
        giving.checkout.expire_abandoned(giving.church.tenant_id, at=giving.now())


@pytest.mark.parametrize("way", ["event", "return", "sweep"])
def test_a_page_whose_debit_already_failed_is_canceled_and_closed_quietly(
    giving: Giving, way: str
) -> None:
    """Canceled at the processor: the gift is closed failed and the giver told; no hold, no
    alert, no item counted as failing by the sweep."""
    gift_id, payment_ref, events = failed_before_the_page(giving)
    complete_by(giving, way, gift_id, events)
    assert giving.fake.fetch_payment(payment_ref).status.value == "canceled"
    assert gift_status(giving, gift_id) is GiftStatus.FAILED
    assert attempt_of(giving, gift_id) == ("failed", "account_closed")  # final: freed
    assert giver_told(giving, gift_id) == 1
    assert held(giving) == []
    assert set_aside_alerts(giving) == []
    assert sweep_failures(giving) == []
    # Seen again (the payment's own events, the sweep, the page): nothing more happens.
    deliver(giving, events)
    giving.checkout.expire_abandoned(giving.church.tenant_id, at=giving.now())
    assert back(giving, gift_id) is ReturnOutcome.NOTHING_TO_DO
    assert giver_told(giving, gift_id) == 1
    assert sweep_failures(giving) == []


@pytest.mark.parametrize("way", ["event", "return", "sweep"])
def test_a_page_whose_debit_already_failed_and_whose_cancel_is_not_confirmed_is_held(
    giving: Giving, way: str
) -> None:
    gift_id, payment_ref, events = failed_before_the_page(giving)
    giving.fake.inject(Fault.CANCEL_FAILS)
    complete_by(giving, way, gift_id, events)
    assert giving.fake.fetch_payment(payment_ref).status.value == "failed"
    attempt = attempt_id(giving, gift_id)
    assert gift_status(giving, gift_id) is GiftStatus.FAILED
    assert attempt_of(giving, gift_id) == ("requires_action", "account_closed")  # blocking
    assert held(giving) == [(attempt, "set_aside")]
    assert len(set_aside_alerts(giving)) == 1
    assert giver_told(giving, gift_id) == 1


def test_a_page_whose_debit_already_failed_but_took_the_money_at_the_cancel_is_recorded(
    giving: Giving, monkeypatch: pytest.MonkeyPatch
) -> None:
    gift_id, _, _ = failed_before_the_page(giving)
    fake = giving.fake
    original = fake.cancel_payment

    def taken_first(ref: str) -> Any:
        fake.confirm_later(ref)
        return original(ref)

    monkeypatch.setattr(fake, "cancel_payment", taken_first)
    assert back(giving, gift_id) is ReturnOutcome.COMPLETED
    assert gift_status(giving, gift_id) is GiftStatus.SUCCEEDED
    assert attempt_of(giving, gift_id)[0] == "succeeded"
    assert held(giving) == []
