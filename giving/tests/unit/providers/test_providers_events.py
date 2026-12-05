# SPDX-License-Identifier: AGPL-3.0-or-later
"""A verified event body becomes ids only, about the object our records follow (D15)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from giving.contracts.provider import ProviderObjectKind, WebhookRejected
from giving.providers.events import parse_event_body
from tests.unit.providers import stripe_fixtures as fx

K = ProviderObjectKind


def body(event: dict[str, Any]) -> bytes:
    return json.dumps(event).encode()


@pytest.mark.parametrize(
    ("event_type", "data_object", "kind", "ref"),
    [
        ("checkout.session.completed", {"id": "cs_FAKE1"}, K.CHECKOUT, "cs_FAKE1"),
        ("checkout.session.async_payment_failed", {"id": "cs_FAKE1"}, K.CHECKOUT, "cs_FAKE1"),
        ("payment_intent.succeeded", {"id": "pi_FAKE1"}, K.PAYMENT, "pi_FAKE1"),
        # A charge event is about its payment: the late fee, a refund, a bank return.
        ("charge.updated", {"id": "ch_FAKE1", "payment_intent": "pi_FAKE1"}, K.PAYMENT, "pi_FAKE1"),
        (
            "charge.failed",
            {"id": "ch_FAKE1", "payment_intent": {"id": "pi_FAKE1"}},
            K.PAYMENT,
            "pi_FAKE1",
        ),
        ("charge.succeeded", {"id": "ch_FAKE1", "payment_intent": None}, K.OTHER, "ch_FAKE1"),
        (
            "charge.dispute.created",
            {"id": "du_FAKE1", "payment_intent": "pi_FAKE1"},
            K.DISPUTE,
            "du_FAKE1",
        ),
        ("charge.refund.updated", {"id": "re_FAKE1"}, K.REFUND, "re_FAKE1"),
        ("refund.failed", {"id": "re_FAKE1"}, K.REFUND, "re_FAKE1"),
        ("payment_method.detached", {"id": "pm_FAKE1"}, K.PAYMENT_METHOD, "pm_FAKE1"),
        (
            "mandate.updated",
            {"id": "mandate_FAKE1", "payment_method": "pm_FAKE1"},
            K.PAYMENT_METHOD,
            "pm_FAKE1",
        ),
        ("mandate.updated", {"id": "mandate_FAKE1"}, K.OTHER, "mandate_FAKE1"),
        ("payout.paid", {"id": "po_FAKE1"}, K.PAYOUT, "po_FAKE1"),
        ("customer.updated", {"id": "cus_FAKE1", "email": fx.EMAIL}, K.OTHER, "cus_FAKE1"),
    ],
)
def test_each_event_names_the_object_to_fetch(
    event_type: str, data_object: dict[str, Any], kind: ProviderObjectKind, ref: str
) -> None:
    event = parse_event_body(body(fx.event(event_type, data_object)), livemode=False)
    assert (event.object_kind, event.object_ref, event.type) == (kind, ref, event_type)
    assert event.event_id == "evt_FAKE001"
    assert event.created_at == datetime.fromtimestamp(fx.CREATED, UTC)
    assert event.account_ref is None
    assert fx.EMAIL not in repr(event)


def test_the_account_is_kept_when_stated() -> None:
    raw = body(fx.event("payout.paid", {"id": "po_FAKE1"}, account="acct_FAKE1"))
    assert parse_event_body(raw, livemode=False).account_ref == "acct_FAKE1"


def test_an_event_from_the_other_mode_is_refused() -> None:
    raw = body(fx.event("payout.paid", {"id": "po_FAKE1"}, livemode=True))
    with pytest.raises(WebhookRejected, match="mode"):
        parse_event_body(raw, livemode=False)
    assert parse_event_body(raw, livemode=True).livemode


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"not json",
        b"\xff\xfe",
        b"[]",
        b"[" * 100_000,
        b"x" * (1024 * 1024 + 1),
        body({**fx.event("payout.paid", {"id": "po_FAKE1"}), "object": "payout"}),
        body({**fx.event("payout.paid", {"id": "po_FAKE1"}), "type": 7}),
        body({**fx.event("payout.paid", {"id": "po_FAKE1"}), "created": "yesterday"}),
        body({**fx.event("payout.paid", {"id": "po_FAKE1"}), "created": 10**20}),
        body({**fx.event("payout.paid", {"id": "po_FAKE1"}), "livemode": "false"}),
        body({**fx.event("payout.paid", {"id": "po_FAKE1"}), "id": " evt_FAKE1"}),
        body({**fx.event("payout.paid", {"id": "po_FAKE1"}), "account": 5}),
        body({**fx.event("payout.paid", {"id": "po_FAKE1"}), "data": []}),
        body(fx.event("payout.paid", {"object": "payout"})),
        body(fx.event("payout.paid", {"id": ""})),
        body(fx.event("charge.updated", {"id": "ch_FAKE1", "payment_intent": 5})),
        body({"id": "evt_FAKE1", "object": "event", "type": "x", "data": {"object": {1: 2}}}),
    ],
)
def test_a_malformed_body_is_refused_and_not_quoted(raw: bytes) -> None:
    with pytest.raises(WebhookRejected) as raised:
        parse_event_body(raw, livemode=False)
    # Nothing of the body travels on in a traceback.
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None or raised.value.__suppress_context__
