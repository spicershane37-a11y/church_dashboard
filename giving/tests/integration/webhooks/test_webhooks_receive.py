# SPDX-License-Identifier: AGPL-3.0-or-later
"""Receiving: verification on the raw body, the church from the address only, mode, replay,
and the body never kept (BUILD.md P07; contracts.webhooks; ENGINEERING-STANDARDS S19)."""

from __future__ import annotations

import logging
import uuid
from dataclasses import replace
from datetime import timedelta

import pytest

from giving.contracts.provider import (
    CheckoutStatus,
    MethodKind,
    PaymentStatus,
    ProviderObject,
    ProviderObjectKind,
)
from giving.core.ids import ProviderAccountId, TenantId
from tests.integration.webhooks.conftest import World
from tests.integration.webhooks.fakes import (
    SIGNATURE_HEADER,
    Delivery,
    checkout_obj,
    payment_obj,
    ref,
    sign,
)

pytestmark = pytest.mark.db


def _other(world: World) -> ProviderObject:
    return ProviderObject(kind=ProviderObjectKind.OTHER, ref=ref("ch"))


def _count_events(world: World) -> int:
    return int(world.one("select count(*) from provider_events"))


# --- Verification ---------------------------------------------------------------------------


def test_an_event_we_do_not_act_on_is_recorded_skipped_without_opening_the_key(
    world: World,
) -> None:
    """Decision 31: no object id, or a kind we do not act on: ``skipped``, answered 200,
    nothing fetched, and the key is not opened (only acting opens it, decision 32)."""
    delivery = world.processor.emit("customer.updated", _other(world))
    reply = world.receive(delivery)
    assert (reply.status_code, reply.outcome) == (200, "skipped")
    assert world.event_row(delivery.event_id) == ("skipped", 1, True)
    assert world.processor.fetches == []
    assert world.factory.opened == []
    assert world.receive(delivery).outcome == "skipped"  # a repeat is answered from the record


def test_a_verified_event_opens_the_key_once_to_act(world: World) -> None:
    gift = world.charged_gift(method=MethodKind.CARD)
    delivery = world.processor.emit(
        "payment_intent.succeeded",
        payment_obj(ref("pi"), status=PaymentStatus.SUCCEEDED, amount=5000, gift_id=gift.id,
                    attempt_id=gift.attempt_id, created_at=world.clock.now()),
    )  # fmt: skip
    assert world.receive(delivery).outcome == "applied"
    assert world.factory.opened == [world.account_id]
    assert world.receive(delivery).outcome == "applied"  # a repeat opens nothing
    assert world.factory.opened == [world.account_id]


@pytest.mark.parametrize(
    "spoil",
    [
        pytest.param(lambda d, w: replace(d, headers={}), id="no-signature"),
        pytest.param(
            lambda d, w: replace(d, headers={SIGNATURE_HEADER: "nonsense"}), id="malformed"
        ),
        pytest.param(
            lambda d, w: replace(d, body=d.body.replace(b"customer", b"cuztomer")),
            id="body-changed-after-signing",
        ),
        pytest.param(
            lambda d, w: replace(d, headers=sign(d.body, "whsec_FAKE999", w.clock.now())),
            id="wrong-secret",
        ),
        pytest.param(
            lambda d, w: replace(
                d, headers=sign(d.body, w.processor.secret, w.clock.now() - timedelta(hours=1))
            ),
            id="stale-timestamp",
        ),
        pytest.param(
            lambda d, w: replace(
                d, body=b"not json", headers=sign(b"not json", w.processor.secret, w.clock.now())
            ),
            id="signed-but-malformed-body",
        ),
    ],
)
def test_an_event_that_fails_verification_is_refused_and_not_recorded(
    world: World, spoil: object
) -> None:
    delivery = world.processor.emit("customer.updated", _other(world))
    bad = spoil(delivery, world)  # type: ignore[operator]
    reply = world.receive(bad)
    assert (reply.status_code, reply.outcome) == (400, None)
    assert _count_events(world) == 0
    assert world.processor.fetches == []
    assert world.factory.opened == []  # review F5: no key opened for an unsigned post


def test_verification_happens_on_the_exact_raw_bytes(world: World) -> None:
    """Re-serialising the same JSON (another spacing) breaks the signature: the program
    must hand over the bytes it received, untouched."""
    delivery = world.processor.emit("customer.updated", _other(world))
    respaced = delivery.body.replace(b", ", b",")
    assert respaced != delivery.body
    assert world.receive(replace(delivery, body=respaced)).status_code == 400
    assert world.receive(delivery).status_code == 200


def test_header_names_are_matched_whatever_their_case(world: World) -> None:
    delivery = world.processor.emit("customer.updated", _other(world))
    lowered = {k.lower(): v for k, v in delivery.headers.items()}
    assert world.receive(replace(delivery, headers=lowered)).status_code == 200


# --- The church comes from the address only -------------------------------------------------


def test_an_unknown_church_or_account_is_404(world: World) -> None:
    delivery = world.processor.emit("customer.updated", _other(world))
    assert world.receive(delivery, tenant_id=TenantId(uuid.uuid4())).status_code == 404
    assert world.receive(delivery, account_id=ProviderAccountId(uuid.uuid4())).status_code == 404
    assert _count_events(world) == 0


def test_church_as_account_at_church_bs_address_is_not_found(
    world: World, other_world: World
) -> None:
    """Church B's address naming church A's account: row-level security hides A's account
    from B's transaction, so it is 404 and nothing is written anywhere."""
    delivery = world.processor.emit("customer.updated", _other(world))
    reply = world.receive(delivery, tenant_id=other_world.tenant_id, account_id=world.account_id)
    assert reply.status_code == 404
    assert _count_events(world) == 0
    assert _count_events(other_world) == 0


def test_an_event_for_church_a_posted_to_church_bs_address_fails_verification(
    world: World, other_world: World
) -> None:
    """Church A's genuine event sent to church B's own address and account: B's secret does
    not verify it."""
    other_world.factory.processors.update(world.factory.processors)
    gift = world.checkout_gift()
    payment = ref("pi")
    world.processor.put(
        payment_obj(payment, status=PaymentStatus.SUCCEEDED, amount=5000, gift_id=gift.id,
                    attempt_id=gift.attempt_id, created_at=world.clock.now())
    )  # fmt: skip
    delivery = world.processor.emit(
        "checkout.session.completed",
        checkout_obj(gift.checkout_ref or "", gift_id=gift.id, status=CheckoutStatus.COMPLETE,
                     amount=5000, payment_ref=payment),
    )  # fmt: skip
    reply = other_world.receive(delivery)
    assert reply.status_code == 400
    assert _count_events(other_world) == 0
    assert world.gift_status(gift.id) == "pending"
    assert world.outbox.kinds() == []
    assert other_world.outbox.kinds() == []


def test_an_account_is_reached_whatever_its_status(world: World) -> None:
    """A disabled or replaced account's events are still verified with its own secret."""
    second = world.second_account()
    processor = world.factory.processors[second]
    delivery = processor.emit("customer.updated", _other(world))
    assert world.receive(delivery, account_id=second).status_code == 200
    assert world.receive(delivery).status_code == 400  # the first account's secret differs


# --- Test and live ---------------------------------------------------------------------------


def test_a_live_event_on_a_test_account_is_refused(world: World) -> None:
    delivery = world.processor.emit("customer.updated", _other(world), livemode=True)
    assert world.receive(delivery).status_code == 400
    assert _count_events(world) == 0


def test_a_test_event_on_a_live_account_is_refused(world: World) -> None:
    live = world.second_account(mode="live", processor="stripe")
    processor = world.factory.processors[live]
    refused = processor.emit("customer.updated", _other(world), livemode=False)
    assert world.receive(refused, account_id=live).status_code == 400
    accepted = processor.emit("customer.updated", _other(world), livemode=True)
    assert world.receive(accepted, account_id=live).status_code == 200


def test_an_event_too_odd_to_record_is_refused(world: World) -> None:
    delivery = world.processor.emit("Customer.Updated", _other(world))
    assert world.receive(delivery).status_code == 400
    long_id = world.processor.emit("customer.updated", ProviderObject(
        kind=ProviderObjectKind.OTHER, ref="x" * 201))  # fmt: skip
    assert world.receive(long_id).status_code == 400
    assert _count_events(world) == 0


# --- Repeats ---------------------------------------------------------------------------------


def test_a_replayed_event_is_answered_from_the_record_and_applied_once(world: World) -> None:
    gift = world.charged_gift(method=MethodKind.CARD)
    payment = ref("pi")
    delivery = world.processor.emit(
        "payment_intent.succeeded",
        payment_obj(payment, status=PaymentStatus.SUCCEEDED, amount=5000, gift_id=gift.id,
                    attempt_id=gift.attempt_id, created_at=world.clock.now()),
    )  # fmt: skip
    first = world.receive(delivery)
    world.clock.advance(timedelta(minutes=1))
    again = world.processor.deliver(world.processor.events[-1])
    second = world.receive(again)
    assert (first.status_code, first.outcome) == (200, "applied")
    assert (second.status_code, second.outcome) == (200, "applied")
    assert world.processor.fetches == [delivery.event_id]  # fetched once
    assert world.ledger.calls.count("move_gift:succeeded") == 1
    assert world.event_row(delivery.event_id) == ("applied", 1, True)
    assert world.outbox.kinds() == ["gift_receipt"]


def test_two_deliveries_at_the_same_moment_apply_once(world: World) -> None:
    """The unique event id makes the second transaction wait for the first and then find
    its row."""
    import threading

    gift = world.charged_gift(method=MethodKind.CARD)
    delivery = world.processor.emit(
        "payment_intent.succeeded",
        payment_obj(ref("pi"), status=PaymentStatus.SUCCEEDED, amount=5000, gift_id=gift.id,
                    attempt_id=gift.attempt_id, created_at=world.clock.now()),
    )  # fmt: skip
    replies = []
    threads = [
        threading.Thread(target=lambda: replies.append(world.receive(delivery))) for _ in range(3)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(r.status_code for r in replies) == [200, 200, 200]
    assert world.ledger.calls.count("move_gift:succeeded") == 1
    assert world.gift_status(gift.id) == "succeeded"
    assert world.one("select count(*) from gift_events where gift_id = %s", gift.id) == 3


# --- The body is never kept ------------------------------------------------------------------

MARKERS = ("Test Giver 001", "giver001@example.test")


def test_the_body_is_never_stored_or_logged(world: World, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    gift = world.charged_gift(method=MethodKind.CARD)
    extra = {"billing_details": {"name": MARKERS[0], "email": MARKERS[1]}}
    delivery = world.processor.emit(
        "payment_intent.succeeded",
        payment_obj(ref("pi"), status=PaymentStatus.SUCCEEDED, amount=5000, gift_id=gift.id,
                    attempt_id=gift.attempt_id, created_at=world.clock.now()),
        extra=extra,
    )  # fmt: skip
    assert MARKERS[0].encode() in delivery.body
    assert world.receive(delivery).status_code == 200
    bad = Delivery(delivery.event_id, delivery.body + b" ", delivery.headers)
    assert world.receive(bad).status_code == 400
    stored = world.all("select row_to_json(e)::text from provider_events e")
    assert len(stored) == 1
    columns = world.all(
        "select column_name from information_schema.columns where table_name = 'provider_events'"
    )
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert delivery.event_id in logged  # the log does say what happened
    for marker in MARKERS:
        assert marker not in stored[0]
        assert marker not in logged
    assert not {"body", "payload", "data", "raw_body"} & set(columns)
