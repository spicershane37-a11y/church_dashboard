# SPDX-License-Identifier: AGPL-3.0-or-later
"""Neither provider can move money: each has exactly the contract's methods and no other
way in (decision D12; BUILD.md 4.4: "a test fails if one is ever added")."""

from __future__ import annotations

import ast
import inspect
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest

from giving.contracts.fake_provider import FakeProviderControl, Fault
from giving.contracts.provider import (
    PaymentProvider,
    ProviderAccountsApi,
    ProviderError,
    ProviderFactory,
)
from giving.core.clock import FakeClock
from giving.providers import accounts, factory, fake, stripe_api, stripe_provider
from tests.unit.providers.stub_http import make_provider

HERE = Path(__file__).parent

INTERFACE = {name for name, _ in inspect.getmembers(PaymentProvider) if not name.startswith("_")}
CONTROL = {name for name, _ in inspect.getmembers(FakeProviderControl) if not name.startswith("_")}
MONEY_WORDS = ("refund", "payout", "transfer", "bank", "capture", "reverse", "credit")
READERS = {"list_payouts", "list_payout_lines"}
# FakeProviderControl: the test plays Stripe paying the church, or the bank refusing a payout
SIMULATED = {"add_payout", "fail_payout"}


def public(cls: type) -> set[str]:
    return {name for name, _ in inspect.getmembers(cls) if not name.startswith("_")}


def test_stripe_provider_has_exactly_the_interface() -> None:
    assert public(stripe_provider.StripeProvider) == INTERFACE


def test_fake_provider_has_exactly_the_interface_and_the_test_controls() -> None:
    assert public(fake.FakeProvider) == INTERFACE | CONTROL


@pytest.mark.parametrize(
    "cls",
    [
        stripe_provider.StripeProvider,
        fake.FakeProvider,
        stripe_api.LibraryStripeApi,
        factory.DefaultProviderFactory,
        accounts.ProviderAccounts,
    ],
)
def test_no_method_is_named_for_moving_money(cls: type) -> None:
    offenders = {
        name
        for name in public(cls)
        if any(word in name.lower() for word in MONEY_WORDS) and name not in READERS | SIMULATED
    }
    assert offenders == set()


def test_the_implementations_satisfy_the_contracts_statically() -> None:
    clock = FakeClock(datetime(2026, 12, 1, tzinfo=UTC))
    provider: PaymentProvider = make_provider(clock)[0]
    the_fake = fake.FakeProvider(clock, account_ref="acct_FAKE1", webhook_secret="whsec_FAKE1")
    as_provider: PaymentProvider = the_fake
    as_control: FakeProviderControl = the_fake
    factory_type: type[ProviderFactory] = factory.DefaultProviderFactory
    accounts_type: type[ProviderAccountsApi] = accounts.ProviderAccounts
    assert provider
    assert as_provider
    assert as_control
    assert factory_type
    assert accounts_type


def test_the_stripe_api_layer_has_one_door() -> None:
    assert public(stripe_api.LibraryStripeApi) == {"request", "for_key"}


def test_every_control_added_after_review_is_built_and_exercised() -> None:
    """The stubs that raised ``NotImplementedError`` are gone, and each control is used by
    ``test_providers_fake_like_stripe.py``."""
    source = inspect.getsource(fake)
    assert "NotImplementedError" not in source
    exercised = (HERE / "test_providers_fake_like_stripe.py").read_text()
    for control in ("inject", "emit_objectless_event", "fail_payout", "add_reserve"):
        assert f"fake.{control}(" in exercised
    for fault in Fault:
        assert f"Fault.{fault.name}" in exercised
    for scenario in ("BANK_FAILS_BEFORE_SUCCESS", "SERVER_ERROR", "SUCCEEDS_THEN_INQUIRY"):
        assert f"S.{scenario}" in exercised


# --- No road to moving money (review P04-19) ---------------------------------------------------

PROVIDERS = Path(fake.__file__).parent
MONEY_PATH = re.compile(
    r"/v1/(refunds|payouts|transfers|topups|balance_transfers|issuing|treasury|"
    r"application_fees|accounts|charges)\b"
)


def request_calls(tree: ast.AST) -> list[ast.Call]:
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "request"
    ]


def doors(path: Path) -> set[str]:
    """The functions of a module that call ``<something>.request(...)``."""
    tree = ast.parse(path.read_text())
    found = set()
    for func in ast.walk(tree):
        if isinstance(func, ast.FunctionDef) and request_calls(func):
            found.add(func.name)
    return found


def test_only_the_probe_and_one_door_of_the_stripe_provider_send_requests() -> None:
    callers = {p.name: doors(p) for p in PROVIDERS.glob("*.py") if doors(p)}
    assert callers == {
        "probe.py": {"_refused", "_has_power", "_own_account"},
        "stripe_provider.py": {"_send"},
    }


def test_the_scan_catches_a_planted_request(tmp_path: Path) -> None:
    planted = tmp_path / "planted.py"
    planted.write_text("def sneaky(api):\n    return api.request('post', '/v1/refunds')\n")
    assert doors(planted) == {"sneaky"}


def test_no_module_but_the_probe_names_a_money_moving_path() -> None:
    for path in PROVIDERS.glob("*.py"):
        if path.name == "probe.py":
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            literal = node.value if isinstance(node, ast.Constant) else None
            if isinstance(literal, str) and MONEY_PATH.search(literal):
                # Reads by id of a refund or payout are the only exceptions.
                allowed = {"/v1/refunds/", "/v1/payouts/", "/v1/payouts"}
                assert literal in allowed, (path.name, literal)


@pytest.mark.parametrize(
    "path",
    [
        "/v1/refunds",
        "/v1/payouts",
        "/v1/transfers",
        "/v1/charges/ch_FAKE1/refunds",
        "/v1/accounts/acct_FAKE1/external_accounts",
        "/v1/payment_methods/pm_FAKE1",
        "/v1/payment_intents/pi_FAKE1/capture",
        "/v1/payment_intents/pi_FAKE1/confirm",
        "/v1/checkout/sessions/cs_FAKE1/expire",
    ],
)
def test_the_stripe_provider_refuses_to_change_anything_elsewhere(path: str) -> None:
    provider, http = make_provider(FakeClock(datetime(2026, 12, 1, tzinfo=UTC)))
    with pytest.raises(ProviderError, match="never changes"):
        provider._send("post", path, {})
    assert http.sent == []


# --- Every assumed Stripe behaviour is marked (docs/dev/verify-with-stripe.md) ----------------

DOC = PROVIDERS.parents[2] / "docs" / "dev" / "verify-with-stripe.md"
MARK = re.compile(r"# VERIFY-WITH-STRIPE: (\d+)\b")


def test_every_item_to_verify_with_stripe_is_marked_where_the_code_relies_on_it() -> None:
    items = {int(n) for n in re.findall(r"^\| (\d+) \|", DOC.read_text(), re.MULTILINE)}
    assert items == set(range(1, 29))  # 28: card fingerprints (join of fixes A and B)
    marked = {int(n) for path in PROVIDERS.glob("*.py") for n in MARK.findall(path.read_text())}
    assert marked == items


# --- Every statement names the church (review P04-17) -----------------------------------------


def provider_account_statements(path: Path) -> list[str]:
    return [
        node.value
        for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and "provider_accounts" in node.value
        and re.match(r"\s*(select|update|insert|delete)\b", node.value)
    ]


@pytest.mark.parametrize("module", ["accounts.py", "factory.py"])
def test_every_statement_on_provider_accounts_names_the_church(module: str) -> None:
    """Row security is not the only guard: a statement run without it still touches only the
    church it names."""
    statements = provider_account_statements(PROVIDERS / module)
    assert statements
    for statement in statements:
        assert "tenant_id" in statement, statement


def test_the_church_scan_catches_a_planted_statement(tmp_path: Path) -> None:
    planted = tmp_path / "planted.py"
    planted.write_text('Q = "update provider_accounts set status = %s where id = %s"\n')
    assert provider_account_statements(planted) == [
        "update provider_accounts set status = %s where id = %s"
    ]
