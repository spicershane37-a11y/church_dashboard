# SPDX-License-Identifier: AGPL-3.0-or-later
"""Offline checks on the Stripe side: every field we read exists in the pinned library's
own type definitions, and no fixture holds anything that looks like a live secret."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import stripe

from tests.security.test_fixtures_look_fake import problems
from tests.unit.providers import stripe_fixtures as fx


def annotations(cls: type) -> set[str]:
    names: set[str] = set()
    for klass in cls.__mro__:
        names |= set(getattr(klass, "__annotations__", {}))
    return names


# Every top-level field stripe_shapes, events and the probe read, by object.
READ: list[tuple[type, set[str]]] = [
    (
        stripe.checkout.Session,
        {
            "id",
            "object",
            "mode",
            "status",
            "client_reference_id",
            "amount_total",
            "currency",
            "customer",
            "payment_intent",
            "setup_intent",
            "url",
            "expires_at",
        },
    ),
    (
        stripe.PaymentIntent,
        {
            "id",
            "object",
            "status",
            "amount",
            "currency",
            "metadata",
            "customer",
            "payment_method",
            "payment_method_types",
            "last_payment_error",
            "latest_charge",
            "created",
        },
    ),
    (
        stripe.Charge,
        {
            "id",
            "payment_intent",
            "status",
            "failure_code",
            "failure_balance_transaction",
            "balance_transaction",
            "payment_method_details",
        },
    ),
    (stripe.SetupIntent, {"payment_method", "mandate"}),
    (stripe.PaymentMethod, {"id", "object", "type", "customer", "card", "us_bank_account"}),
    (stripe.Refund, {"id", "object", "amount", "currency", "status", "payment_intent", "created"}),
    (stripe.Dispute, {"id", "object", "amount", "currency", "status", "payment_intent", "created"}),
    (
        stripe.Payout,
        {
            "id",
            "object",
            "amount",
            "currency",
            "arrival_date",
            "status",
            "created",
            "automatic",
        },
    ),
    (
        stripe.BalanceTransaction,
        {
            "id",
            "object",
            "amount",
            "fee",
            "net",
            "currency",
            "reporting_category",
            "source",
            "created",
        },
    ),
    (stripe.Event, {"id", "object", "type", "created", "livemode", "account", "data"}),
    (stripe.Account, {"id"}),
]


@pytest.mark.parametrize(("cls", "fields"), READ, ids=lambda v: getattr(v, "__name__", ""))
def test_every_field_we_read_exists_in_the_pinned_library(cls: type, fields: set[str]) -> None:
    assert fields - annotations(cls) == set()


def test_nested_fields_we_read_exist_in_the_pinned_library() -> None:
    details = stripe.Charge.PaymentMethodDetails
    assert {"type", "card", "us_bank_account"} <= annotations(details)
    assert {"brand", "country", "funding"} <= annotations(details.Card)
    assert {"mandate"} <= annotations(details.UsBankAccount)
    assert {"brand", "last4", "funding"} <= annotations(stripe.PaymentMethod.Card)
    assert {"bank_name", "last4"} <= annotations(stripe.PaymentMethod.UsBankAccount)
    assert {"code", "decline_code", "payment_intent"} <= annotations(stripe.ErrorObject)


def every_string(value: Any) -> list[str]:
    if isinstance(value, dict):
        return [s for k, v in value.items() for s in [str(k), *every_string(v)]]
    if isinstance(value, list):
        return [s for v in value for s in every_string(v)]
    return [str(value)]


@pytest.mark.parametrize("fixture", fx.ALL_FIXTURES, ids=lambda f: str(f.get("object", "error")))
def test_no_fixture_holds_a_live_looking_secret(fixture: dict[str, Any]) -> None:
    text = json.dumps(fixture)
    assert problems(text) == []
    for value in every_string(fixture):
        assert not value.startswith(("sk_", "rk_live_", "whsec_")) or "FAKE" in value


def test_the_fixture_files_themselves_hold_no_live_looking_secret() -> None:
    here = Path(__file__).parent
    for path in sorted(here.glob("*.py")):
        assert problems(path.read_text(encoding="utf-8")) == [], path.name
