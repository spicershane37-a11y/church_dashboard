# SPDX-License-Identifier: AGPL-3.0-or-later
"""P07 against every real neighbour (R6): ``tests/fixtures/real_stack.py`` wires the real
packages on P04's ``FakeProvider`` and ``DefaultProviderFactory``, and the events here are the
ones that ``FakeProvider`` signs exactly as the processor would.

Several neighbours are being fixed at the same time as P07 (brief rule 5). A test that needs a
member a neighbour has not built yet is marked ``xfail(strict=True)`` with the package it waits
for; the integrator removes the marks once the eleven fixes are merged.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from giving.contracts.checkout import GiftRequest
from giving.contracts.fake_provider import ChargeScript, EventOrder, Fault, Scenario
from giving.contracts.provider import FailureCode, MethodKind
from giving.core.ids import GiftId
from giving.core.money import Cents
from giving.db import tenant_tx
from giving.webhooks import WebhookService
from tests.fixtures.factories import (
    START_DATE,
    activate_schedule,
    giver_email,
    giver_name,
    insert_authorization,
    insert_fund,
    insert_payment_method,
    insert_schedule,
)
from tests.fixtures.real_stack import ReadyChurch, RealStack, ready_church

pytestmark = pytest.mark.db

NEEDS_PROVIDERS = "needs providers fix (verifier_for_account, FakeProvider controls)"
NEEDS_LEDGER_GIVERS = "needs ledger fix (get_attempt) and vault-givers fix (payment_method_by_ref)"
NEEDS_OFFICER = "needs ready_church to make an officer whose email the real outbox can open"


def webhooks_for(stack: RealStack) -> WebhookService:
    """P07 as the wiring map builds it, with the scheduler (``real_stack`` does not pass it
    yet: see the hand-back's shared problems)."""
    return WebhookService(
        pool=stack.pool, providers=stack.factory, clock=stack.clock, vault=stack.vault,
        ledger=stack.ledger, checkout=stack.checkout, givers=stack.givers,
        reconcile=stack.reconciler, tenancy=stack.tenancy, enqueue_email=stack.outbox,
        scheduler=stack.scheduler,
    )  # fmt: skip


def _one(stack: RealStack, church: ReadyChurch, sql: str, *args: Any) -> Any:
    with tenant_tx(stack.pool, church.tenant_id) as conn:
        row = conn.execute(sql, args).fetchone()
    return None if row is None else (row[0] if len(row) == 1 else row)


def _all(stack: RealStack, church: ReadyChurch, sql: str, *args: Any) -> list[Any]:
    with tenant_tx(stack.pool, church.tenant_id) as conn:
        return [r[0] for r in conn.execute(sql, args).fetchall()]


def _key_openings(stack: RealStack, church: ReadyChurch) -> int:
    return int(
        _one(stack, church, "select count(*) from audit_log where action = 'provider.key_opened'")
    )


def _deliver(stack: RealStack, church: ReadyChurch, service: WebhookService,
             order: EventOrder = EventOrder.AS_HAPPENED) -> list[Any]:  # fmt: skip
    fake = stack.fakes.get(church.tenant_id, church.account_id)
    return [
        service.receive(church.tenant_id, church.account_id, e.body, e.headers)
        for e in fake.take_events(order)
    ]


def test_catch_up_of_a_church_with_no_events_finds_its_place(real_stack: RealStack) -> None:
    """Runs today on the real factory, FakeProvider and accounts."""
    church = ready_church(real_stack)
    service = webhooks_for(real_stack)
    assert service.catch_up(church.tenant_id) == 0
    caught_up = _one(real_stack, church,
                     "select events_caught_up_at from provider_accounts where id = %s",
                     church.account_id)  # fmt: skip
    assert caught_up == real_stack.clock.now()


@pytest.mark.xfail(strict=True, reason=NEEDS_PROVIDERS)
def test_unsigned_posts_open_no_key_and_write_no_audit_entry(real_stack: RealStack) -> None:
    """Review F5, decision 32: five garbage posts give five 400s and no ``key_opened``."""
    church = ready_church(real_stack)
    service = webhooks_for(real_stack)
    before = _key_openings(real_stack, church)
    replies = [
        service.receive(church.tenant_id, church.account_id, b"garbage", {}) for _ in range(5)
    ]
    assert [r.status_code for r in replies] == [400] * 5
    assert _key_openings(real_stack, church) == before


@pytest.mark.xfail(strict=True, reason=f"{NEEDS_PROVIDERS}; {NEEDS_LEDGER_GIVERS}; checkout fix")
def test_a_one_time_card_gift_completes_in_any_order_through_the_real_packages(
    real_stack: RealStack,
) -> None:
    stack, church = real_stack, ready_church(real_stack)
    service = webhooks_for(stack)
    with tenant_tx(stack.pool, church.tenant_id) as conn:
        fund = insert_fund(conn, church.tenant_id, stack.clock)
    redirect = stack.checkout.start(  # type: ignore[call-arg, arg-type]
        church.tenant_id,
        GiftRequest(fund_id=fund, amount_cents=Cents(5000), email=giver_email(1),
                    name=giver_name(1), method_kind=MethodKind.CARD),
        at=stack.clock.now(),
    )  # fmt: skip
    fake = stack.fakes.get(church.tenant_id, church.account_id)
    fake.complete_checkout(redirect.checkout_ref, method_kind=MethodKind.CARD)
    replies = _deliver(stack, church, service, EventOrder.REVERSED)
    assert {r.status_code for r in replies} == {200}
    gift_id = GiftId(_one(stack, church, "select id from gifts"))
    assert _one(stack, church, "select status from gifts where id = %s", gift_id) == "succeeded"
    payment_ref = _one(stack, church, "select payment_ref from gifts where id = %s", gift_id)
    taken = fake.fetch_payment(payment_ref).succeeded_at
    assert taken is not None  # decision 1: the processor's own time
    assert _one(stack, church, "select succeeded_at from gifts where id = %s", gift_id) == taken
    assert _all(stack, church, "select kind from outbox_emails") == ["gift_receipt"]
    assert "failed" not in _all(stack, church, "select outcome from provider_events")


@pytest.mark.xfail(strict=True, reason=f"{NEEDS_PROVIDERS}; {NEEDS_LEDGER_GIVERS}")
def test_a_recurring_bank_debit_that_closes_the_account_days_later_blocks_the_schedule(
    real_stack: RealStack,
) -> None:
    """Review F1/F6, decision 7: the real scheduler's ``record_failure`` blocks the method
    and its schedule and tells the giver; the gift is failed (the money is recorded first)."""
    stack, church = real_stack, ready_church(real_stack)
    service = webhooks_for(stack)
    zone = ZoneInfo("America/New_York")
    stack.clock.set(datetime(START_DATE.year, START_DATE.month, START_DATE.day, 9, tzinfo=zone)
                    .astimezone(UTC))  # fmt: skip
    with tenant_tx(stack.pool, church.tenant_id) as conn:
        giver = stack.givers.find_or_create_by_email(
            conn, email=giver_email(2), name=giver_name(2), vault=stack.vault, at=stack.clock.now()
        ).id
        stack.givers.set_customer_ref(conn, giver, "cus_FAKE00000099")
        fund = insert_fund(conn, church.tenant_id, stack.clock)
        schedule = insert_schedule(conn, church.tenant_id, giver, fund, stack.clock)
        method = insert_payment_method(conn, church.tenant_id, giver, stack.clock, kind="bank")
        auth = insert_authorization(conn, church.tenant_id, giver, method, stack.clock,
                                    schedule_id=schedule, kind="recurring_bank")  # fmt: skip
        activate_schedule(conn, schedule, method, auth)
    fake = stack.fakes.get(church.tenant_id, church.account_id)
    fake.script_charges(ChargeScript(Scenario.BANK_FAILS, failure_code=FailureCode.ACCOUNT_CLOSED))
    stack.scheduler.run_day(church.tenant_id, run_date=START_DATE)
    stack.clock.advance(timedelta(days=4))
    fake.advance()
    assert {r.status_code for r in _deliver(stack, church, service)} == {200}
    assert _all(stack, church, "select status from gifts") == ["failed"]
    assert _one(stack, church, "select status from payment_methods where id = %s", method) == (
        "blocked")  # fmt: skip
    assert _one(stack, church, "select status from schedules where id = %s", schedule) == (
        "blocked")  # fmt: skip
    kinds = _all(stack, church, "select kind from outbox_emails order by created_at")
    assert {"gift_failed", "payment_method_blocked"} <= set(kinds)


@pytest.mark.xfail(strict=True, reason=NEEDS_PROVIDERS)
def test_an_event_whose_object_has_no_id_is_skipped(real_stack: RealStack) -> None:
    """Decision 31 with the processor's own shape of such an event."""
    church = ready_church(real_stack)
    service = webhooks_for(real_stack)
    fake = real_stack.fakes.get(church.tenant_id, church.account_id)
    event_id = fake.emit_objectless_event()
    assert [r.outcome for r in _deliver(real_stack, church, service)] == ["skipped"]
    assert _one(real_stack, church, "select outcome from provider_events where event_id = %s",
                event_id) == "skipped"  # fmt: skip


@pytest.mark.xfail(strict=True, reason=f"{NEEDS_PROVIDERS}; {NEEDS_OFFICER}")
def test_an_expired_cursor_is_reset_and_alerted(real_stack: RealStack) -> None:
    church = ready_church(real_stack)
    service = webhooks_for(real_stack)
    fake = real_stack.fakes.get(church.tenant_id, church.account_id)
    fake.emit_objectless_event()
    service.catch_up(church.tenant_id)
    fake.inject(Fault.LIST_EVENTS_CURSOR_EXPIRED)
    fake.emit_objectless_event()
    assert service.catch_up(church.tenant_id) == 0
    alerts = _all(real_stack, church, "select kind from outbox_emails")
    assert alerts.count("officer_alert") >= 1
