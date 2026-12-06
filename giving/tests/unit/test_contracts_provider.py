# SPDX-License-Identifier: AGPL-3.0-or-later
"""The processor contract: it can never move money, and its data types refuse bad values."""

from __future__ import annotations

import inspect
from datetime import UTC, datetime

import pytest

from giving.contracts.provider import (
    ALL_MONEY_ROUTES,
    Capabilities,
    ChargeResult,
    ChargeStatus,
    CheckoutMode,
    CheckoutRequest,
    FailureCode,
    KeyKind,
    MethodKind,
    OutcomeUnknown,
    PaymentProvider,
    PaymentState,
    PaymentStatus,
    PayoutLine,
    PayoutLineCategory,
    ProviderError,
    ProviderEvent,
    ProviderObject,
    ProviderObjectKind,
    RefundState,
    RefundStatus,
    SavedChargeRequest,
    classify_key,
    key_is_live,
)
from giving.core.errors import InvalidInput
from giving.core.money import Cents, SignedCents

NOW = datetime(2026, 12, 1, tzinfo=UTC)
NAIVE = datetime(2026, 12, 1)  # noqa: DTZ001 - deliberately naive


def test_the_processor_interface_has_no_method_that_can_move_money() -> None:
    methods = {name for name, _ in inspect.getmembers(PaymentProvider) if not name.startswith("_")}
    allowed_payout_readers = {"list_payouts", "list_payout_lines"}
    forbidden = {
        name
        for name in methods
        if any(word in name.lower() for word in ("refund", "transfer", "bank"))
        or ("payout" in name.lower() and name not in allowed_payout_readers)
    }
    assert forbidden == set()
    assert methods == {
        "probe_capabilities",
        "create_customer",  # decision 5: one customer per giver, moves no money
        "create_checkout",
        "fetch_checkout",
        "charge_saved",
        "fetch_payment",
        "cancel_payment",  # lead decision after I1-ops: moves no money, ends a payment
        "find_payment_for_attempt",
        "verify_webhook",
        "fetch_event_object",
        "list_events_since",
        "list_payouts",
        "list_payout_lines",
        "detach_payment_method",
        "fetch_payment_method",
    }


@pytest.mark.parametrize(
    ("key", "kind", "live"),
    [
        ("rk_test_FAKE001", KeyKind.RESTRICTED, False),
        ("rk_live_FAKE001", KeyKind.RESTRICTED, True),
        ("sk_test_FAKE001", KeyKind.UNRESTRICTED, False),
        ("pk_test_FAKE001", KeyKind.PUBLISHABLE, False),
        ("whatever", KeyKind.UNKNOWN, False),
    ],
)
def test_keys_are_classified_by_prefix(key: str, kind: KeyKind, live: bool) -> None:
    assert classify_key(key) is kind
    assert key_is_live(key) is live


SAFE = Capabilities(
    False, False, False, False, True, KeyKind.RESTRICTED, False, refused_routes=ALL_MONEY_ROUTES
)


def test_a_key_is_safe_only_when_every_money_route_was_refused() -> None:
    """Decision 29: one route the probe did not see refused leaves the key unsafe."""
    for route in ALL_MONEY_ROUTES:
        caps = Capabilities(
            False, False, False, False, True, KeyKind.RESTRICTED, False,
            refused_routes=ALL_MONEY_ROUTES - {route},
        )  # fmt: skip
        assert not caps.is_safe()
    assert Capabilities.from_json(SAFE.to_json()) == SAFE
    old = {k: v for k, v in SAFE.to_json().items() if k != "refused_routes"}
    assert not Capabilities.from_json(old).is_safe()  # probed before 0002: not safe
    with pytest.raises(InvalidInput):
        Capabilities.from_json({**SAFE.to_json(), "refused_routes": ["no_such_route"]})


def test_only_a_restricted_key_without_money_moving_powers_is_safe() -> None:
    assert SAFE.is_safe()
    assert SAFE.is_usable()
    assert not Capabilities(
        False, False, False, False, False, KeyKind.RESTRICTED, False, ALL_MONEY_ROUTES
    ).is_usable()
    for power in range(4):
        flags = [False] * 4
        flags[power] = True
        caps = Capabilities(
            *flags, True, KeyKind.RESTRICTED, False, refused_routes=ALL_MONEY_ROUTES
        )  # type: ignore[arg-type]
        assert not caps.is_safe()
    assert not Capabilities(
        False, False, False, False, True, KeyKind.UNRESTRICTED, False, ALL_MONEY_ROUTES
    ).is_safe()


def test_capabilities_round_trip_through_json_and_refuse_bad_json() -> None:
    assert Capabilities.from_json(SAFE.to_json()) == SAFE
    broken = dict(SAFE.to_json())
    del broken["can_refund"]
    with pytest.raises(InvalidInput):
        Capabilities.from_json(broken)
    with pytest.raises(InvalidInput):
        Capabilities.from_json({**SAFE.to_json(), "can_payout": "false"})
    with pytest.raises(InvalidInput):
        Capabilities.from_json({**SAFE.to_json(), "key_kind": "god_mode"})


def checkout(**changes: object) -> CheckoutRequest:
    fields: dict[str, object] = {
        "mode": CheckoutMode.PAYMENT,
        "amount_cents": Cents(5000),
        "method_kinds": (MethodKind.BANK, MethodKind.CARD),
        "reference": "gift-1",
        "attempt_reference": "attempt-1",
        "customer_ref": None,
        "success_url": "https://church.example.org/give/done",
        "cancel_url": "https://church.example.org/give",
        "description": "Gift to Test Fund",
        "save_method": False,
    }
    fields.update(changes)
    return CheckoutRequest(**fields)  # type: ignore[arg-type]


def test_a_valid_checkout_request_is_accepted() -> None:
    assert checkout().amount_cents == 5000
    setup = checkout(mode=CheckoutMode.SETUP, amount_cents=None, attempt_reference=None)
    assert setup.amount_cents is None
    assert checkout(expires_at=NOW).expires_at == NOW
    covered = checkout(covers_fee=True, method_kinds=(MethodKind.BANK,))
    assert covered.covers_fee


@pytest.mark.parametrize(
    "changes",
    [
        {"amount_cents": None},
        {"amount_cents": 0},
        {"amount_cents": -5},
        {"amount_cents": True},
        {"mode": CheckoutMode.SETUP},
        {"mode": CheckoutMode.SETUP, "amount_cents": None},
        {
            "mode": CheckoutMode.SETUP,
            "amount_cents": None,
            "attempt_reference": None,
            "covers_fee": True,
            "method_kinds": (MethodKind.CARD,),
        },
        {"attempt_reference": None},
        {"attempt_reference": " a"},
        {"covers_fee": True},
        {"method_kinds": ()},
        {"method_kinds": (MethodKind.CARD, MethodKind.CARD)},
        {"reference": ""},
        {"reference": " gift-1"},
        {"description": ""},
        {"success_url": "http://church.example.org/done"},
        {"cancel_url": "javascript:alert(1)"},
        {"expires_at": NAIVE},
        {"currency": "eur"},
    ],
)
def test_bad_checkout_requests_are_refused(changes: dict[str, object]) -> None:
    with pytest.raises(InvalidInput):
        checkout(**changes)


def saved(**changes: object) -> SavedChargeRequest:
    fields: dict[str, object] = {
        "customer_ref": "cus_FAKE1",
        "payment_method_ref": "pm_FAKE1",
        "method_kind": MethodKind.BANK,
        "amount_cents": Cents(5000),
        "reference": "gift-1",
        "attempt_reference": "attempt-1",
        "description": "Gift to Test Fund",
        "mandate_ref": "mandate_FAKE1",
    }
    fields.update(changes)
    return SavedChargeRequest(**fields)  # type: ignore[arg-type]


def test_saved_charge_requests_are_checked() -> None:
    assert saved().amount_cents == 5000
    assert saved(method_kind=MethodKind.CARD, mandate_ref=None).mandate_ref is None
    for changes in (
        {"amount_cents": 0},
        {"customer_ref": ""},
        {"description": ""},
        {"mandate_ref": None},
        {"currency": "cad"},
    ):
        with pytest.raises(InvalidInput):
            saved(**changes)


def test_charge_results_carry_a_failure_code_exactly_when_failed() -> None:
    assert ChargeResult(ChargeStatus.SUCCEEDED, "pi_FAKE1").failure_code is None
    ChargeResult(ChargeStatus.FAILED, None, FailureCode.INSUFFICIENT_FUNDS, "R01")
    ChargeResult(ChargeStatus.REQUIRES_ACTION, "pi_FAKE1", FailureCode.AUTHENTICATION_REQUIRED)
    with pytest.raises(InvalidInput):
        ChargeResult(ChargeStatus.FAILED, "pi_FAKE1")
    with pytest.raises(InvalidInput):
        ChargeResult(ChargeStatus.SUCCEEDED, "pi_FAKE1", FailureCode.OTHER)
    with pytest.raises(InvalidInput):
        ChargeResult(ChargeStatus.PROCESSING, None)


def payment(**changes: object) -> PaymentState:
    fields: dict[str, object] = {
        "payment_ref": "pi_FAKE1",
        "status": PaymentStatus.SUCCEEDED,
        "amount_cents": Cents(5000),
        "reference": "gift-1",
        "attempt_reference": "attempt-1",
        "customer_ref": "cus_FAKE1",
        "payment_method_ref": "pm_FAKE1",
        "method_kind": MethodKind.CARD,
        "created_at": NOW,
    }
    fields.update(changes)
    return PaymentState(**fields)  # type: ignore[arg-type]


def test_payment_states_need_an_aware_time_and_dollars() -> None:
    assert payment().fee_cents is None
    with pytest.raises(InvalidInput):
        payment(created_at=NAIVE)
    with pytest.raises(InvalidInput):
        payment(currency="gbp")


def test_events_are_checked() -> None:
    event = ProviderEvent(
        "evt_FAKE1", "payment_intent.succeeded", ProviderObjectKind.PAYMENT, "pi_FAKE1", False, NOW
    )
    assert event.account_ref is None
    for bad in (
        {"event_id": ""},
        {"object_ref": ""},
        {"created_at": NAIVE},
    ):
        fields = {
            "event_id": "evt_FAKE1",
            "type": "x",
            "object_kind": ProviderObjectKind.PAYMENT,
            "object_ref": "pi_FAKE1",
            "livemode": False,
            "created_at": NOW,
            **bad,
        }
        with pytest.raises(InvalidInput):
            ProviderEvent(**fields)  # type: ignore[arg-type]


def test_a_provider_object_carries_exactly_the_payload_of_its_kind() -> None:
    refund = RefundState("re_FAKE1", "pi_FAKE1", Cents(100), RefundStatus.SUCCEEDED, NOW)
    assert ProviderObject(ProviderObjectKind.REFUND, "re_FAKE1", refund=refund).refund is refund
    assert ProviderObject(ProviderObjectKind.OTHER, "x").payment is None
    with pytest.raises(InvalidInput):
        ProviderObject(ProviderObjectKind.PAYMENT, "re_FAKE1", refund=refund)
    with pytest.raises(InvalidInput):
        ProviderObject(ProviderObjectKind.OTHER, "x", refund=refund)
    with pytest.raises(InvalidInput):
        ProviderObject(ProviderObjectKind.PAYMENT, "pi_FAKE1")


def test_a_payout_line_nets_gross_minus_fee() -> None:
    def line(net: int) -> PayoutLine:
        return PayoutLine(
            line_ref="txn_FAKE1",
            payout_ref="po_FAKE1",
            category=PayoutLineCategory.CHARGE,
            gross_cents=SignedCents(5000),
            fee_cents=SignedCents(175),
            net_cents=SignedCents(net),
            payment_ref="pi_FAKE1",
            source_ref="ch_FAKE1",
            fee_billed_separately=False,
            created_at=NOW,
        )

    assert line(4825).net_cents == 4825
    with pytest.raises(InvalidInput):
        line(4826)


def test_outcome_unknown_keeps_the_idempotency_key_and_is_a_provider_error() -> None:
    error = OutcomeUnknown("gift-1-attempt-1", "timed out after sending")
    assert isinstance(error, ProviderError)
    assert error.idempotency_key == "gift-1-attempt-1"
    assert "timed out" in str(error)
    assert error.detail == "timed out after sending"
