# SPDX-License-Identifier: AGPL-3.0-or-later
"""The zero-dollar rule (I2 item 9; ENGINEERING-STANDARDS M10, S5): the program never sends
money anywhere but the church's own processor account. No transfer, no payout, no refund, no
application fee, no destination or on-behalf-of parameter, no connected account header.

1. Every request the program makes to the processor during whole journeys (one-time and
   repeating gifts by card and bank, the fee covered, a declined charge retried, a change of
   payment method, a stop, an abandoned page, payouts pulled, every job) is recorded at the
   ``FakeProvider`` and replayed through ``StripeProvider``'s own request builder onto a
   recording ``StripeApi``: every path written to is one of the few that take a gift or
   remove a saved method, and no parameter, however deep, names a destination.
2. The capability probe, the one place that touches money routes, sends only requests that
   cannot move money (no parameters, or a made-up object id).
3. Nothing offers another way: no method of the provider interface, no route of the web app,
   no setting and no command can name a transfer, a payout, a refund or another account.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Callable, Mapping
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from giving.contracts.fake_provider import ChargeScript, Scenario
from giving.contracts.provider import FailureCode, KeyKind, MethodKind, PaymentProvider
from giving.core.config import KNOWN_VARIABLES
from giving.providers.fake import FakeProvider
from giving.providers.probe import PROBE_REF, probe_stripe_key
from giving.providers.stripe_api import ApiFailure, FailureKind
from giving.providers.stripe_provider import _WRITABLE, StripeProvider
from giving.web.app import route_table
from tests.e2e.support import World
from tests.e2e.test_repeating_and_manage import change

pytestmark = pytest.mark.db

GIVING = Path(__file__).resolve().parents[2]
FORBIDDEN_KEYS = frozenset(
    {
        "transfer_data", "application_fee_amount", "application_fee_percent", "on_behalf_of",
        "destination", "transfer_group", "stripe_account",
        "reverse_transfer", "refund_application_fee", "connected_account",
    }
)  # fmt: skip
FORBIDDEN_WORDS = ("transfer", "payout", "refund", "application_fee", "destination",
                   "on_behalf_of", "topup", "external_account", "balance_transfer")  # fmt: skip
RECORDED = ("create_checkout", "charge_saved", "create_customer", "cancel_payment",
            "detach_payment_method")  # fmt: skip


class RecordingApi:
    """A ``StripeApi`` that writes down each request and refuses it (nothing is sent)."""

    def __init__(self, *, permission_missing: bool = False) -> None:
        self.requests: list[tuple[str, str, dict[str, Any]]] = []
        self.permission_missing = permission_missing

    def request(
        self,
        method: str,
        path: str,
        params: Mapping[str, object] | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> Any:
        self.requests.append((method, path, dict(params or {})))
        if path == "/v1/account" and method == "get":
            return {"id": "acct_FAKE0001", "object": "account"}
        if self.permission_missing:
            raise ApiFailure(FailureKind.PERMISSION, status=403, permission_missing=True)
        raise ApiFailure(FailureKind.INVALID_REQUEST, status=400)


def keys_in(value: object) -> set[str]:
    """Every key at every depth of a parameter tree."""
    if isinstance(value, Mapping):
        found = {str(k) for k in value}
        for item in value.values():
            found |= keys_in(item)
        return found
    if isinstance(value, list | tuple):
        return set().union(*(keys_in(v) for v in value)) if value else set()
    return set()


@pytest.fixture
def recorded(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, tuple[Any, ...], dict[str, Any]]]:
    calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
    for name in RECORDED:
        original = getattr(FakeProvider, name)

        def wrapper(self: FakeProvider, *args: Any, __n: str = name,
                    __f: Callable[..., Any] = original, **kwargs: Any) -> Any:  # fmt: skip
            calls.append((__n, args, kwargs))
            return __f(self, *args, **kwargs)

        monkeypatch.setattr(FakeProvider, name, wrapper)
    return calls


def journeys(world: World) -> None:
    for kind, cover in ((MethodKind.CARD, "yes"), (MethodKind.BANK, ""), (MethodKind.CARD, "")):
        ref = world.start(1, method=kind.value, cover_fee=cover)
        world.pay(ref, kind)
        world.come_back(world.gift_of(ref), ref)
        world.deliver()
    abandoned = world.start(2)
    world.pay(abandoned, script=ChargeScript(scenario=Scenario.REQUIRES_ACTION))
    card = world.start(3, frequency="monthly")
    world.pay(card)
    world.come_back(world.gift_of(card), card)
    bank = world.start(3, frequency="monthly", method="bank")
    world.pay(bank, MethodKind.BANK)
    world.come_back(world.gift_of(bank), bank)
    world.deliver()
    world.confirm_from_receipt(schedule_id=world.schedule_of(card))  # R3 F6: theirs
    world.confirm_from_receipt(schedule_id=world.schedule_of(bank))
    world.site.sign_in_giver(3)
    ((bank_method,),) = world.rows(
        "select payment_method_id::text from schedules where id = %s", world.schedule_of(bank)
    )
    change(world, world.schedule_of(card), amount="40.00", method=bank_method)
    world.fake().script_charges(
        ChargeScript(scenario=Scenario.DECLINE, failure_code=FailureCode.INSUFFICIENT_FUNDS)
    )
    for _ in range(36):
        world.advance(timedelta(days=1))
        world.hourly()
        world.deliver()
    world.site.post(f"{world.base}/manage/schedules/{world.schedule_of(card)}/cancel")
    world.site.payout()
    world.daily()


def test_every_request_to_the_processor_moves_money_only_into_the_church(
    world: World, recorded: list[tuple[str, tuple[Any, ...], dict[str, Any]]]
) -> None:
    journeys(world)
    names = {name for name, _, _ in recorded}
    assert {"create_checkout", "charge_saved", "create_customer"} <= names, names
    every_call = set(world.fake().calls)
    allowed = {"probe_capabilities", "create_customer", "create_checkout", "fetch_checkout",
               "charge_saved", "fetch_payment", "cancel_payment", "find_payment_for_attempt",
               "verify_webhook", "fetch_payment_method", "fetch_event_object",
               "list_events_since", "list_payouts", "list_payout_lines",
               "detach_payment_method"}  # fmt: skip
    assert every_call <= allowed, every_call - allowed
    api = RecordingApi()
    stripe = StripeProvider(api_key="rk_test_FAKE001", webhook_secret=None,
                            clock=world.stack.clock, api=api)  # fmt: skip
    for name, args, kwargs in recorded:
        try:
            getattr(stripe, name)(*args, **kwargs)
        except Exception:  # noqa: BLE001, S112 - refused on purpose: only the request matters
            continue
    assert len(api.requests) >= len(recorded)
    for method, path, params in api.requests:
        if method != "get":
            assert _WRITABLE.fullmatch(path), path
            assert not any(word in path for word in FORBIDDEN_WORDS), path
            assert not (keys_in(params) & {"payout", "refund"}), path
        assert not (keys_in(params) & FORBIDDEN_KEYS), (path, keys_in(params) & FORBIDDEN_KEYS)
        assert "Stripe-Account" not in params
    charges = [p for m, path, p in api.requests if path == "/v1/payment_intents"]
    assert charges
    for params in charges:
        assert params["currency"] == "usd"
        assert params["confirm"] is True
        assert isinstance(params["amount"], int)
        assert params["amount"] > 0
    world.assert_money_agrees()


def test_the_key_probe_sends_nothing_that_could_move_money() -> None:
    api = RecordingApi(permission_missing=True)
    result = probe_stripe_key(api, key_kind=KeyKind.RESTRICTED, livemode=False)
    assert result.capabilities.can_refund is False
    posts = [(path, params) for method, path, params in api.requests if method == "post"]
    assert len(posts) > 15
    for path, params in posts:
        if path in {"/v1/payment_intents", "/v1/checkout/sessions"}:
            assert params == {}, path
            continue
        made_up_only = all(PROBE_REF in str(v) for v in params.values())
        assert params == {} or made_up_only, (path, params)
        assert not (keys_in(params) & {"amount", "destination", "currency"}), (path, params)
        assert PROBE_REF in path or params == {} or made_up_only, path


def test_nothing_offers_a_way_to_send_money_elsewhere(world: World) -> None:
    # The provider interface and both implementations have no method that moves money out.
    members = {
        name
        for cls in (PaymentProvider, StripeProvider, FakeProvider)
        for name in dir(cls)
        if not name.startswith("_")
    }
    money_out = {m for m in members if any(w in m for w in ("transfer", "refund", "topup"))}
    assert money_out == set(), money_out
    assert {m for m in members if "payout" in m} <= {"list_payouts", "list_payout_lines",
                                                      "add_payout", "fail_payout"}  # fmt: skip
    # No route of the app names one, and no setting can name another account.
    for method, path in route_table(world.site.app):
        words = re.sub(r"\{\w+\}", "", path)  # the names of the address's ids are not words
        if method == "POST":
            assert not any(w in words for w in ("transfer", "refund", "payout")), path
    for name in KNOWN_VARIABLES:
        assert not any(w in name.lower() for w in ("destination", "transfer", "connect",
                                                   "platform", "fee_account")), name  # fmt: skip
    # The only Stripe request builder writes no forbidden parameter anywhere in its source.
    for source in (GIVING / "src" / "giving" / "providers").glob("stripe_*.py"):
        tree = ast.parse(source.read_text())
        strings = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant)
                   and isinstance(n.value, str)}  # fmt: skip
        assert not (strings & FORBIDDEN_KEYS), (source.name, strings & FORBIDDEN_KEYS)
