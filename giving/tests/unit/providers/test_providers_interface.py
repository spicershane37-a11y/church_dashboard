# SPDX-License-Identifier: AGPL-3.0-or-later
"""Neither provider can move money: each has exactly the contract's methods and no other
way in (decision D12; BUILD.md 4.4: "a test fails if one is ever added")."""

from __future__ import annotations

import inspect
from datetime import UTC, datetime

import pytest

from giving.contracts.fake_provider import FakeProviderControl, Fault
from giving.contracts.provider import PaymentProvider, ProviderAccountsApi, ProviderFactory
from giving.core.clock import FakeClock
from giving.providers import accounts, factory, fake, stripe_api, stripe_provider
from tests.unit.providers.stub_http import make_provider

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


def test_the_controls_added_after_review_say_they_are_not_built_yet() -> None:
    """FIX-PHASE(providers) replaces this with tests of the real behaviour of each control."""
    the_fake = fake.FakeProvider(
        FakeClock(datetime(2026, 12, 1, tzinfo=UTC)),
        account_ref="acct_FAKE1",
        webhook_secret="whsec_FAKE1",
    )
    with pytest.raises(NotImplementedError):
        the_fake.inject(Fault.KEY_REVOKED)
    with pytest.raises(NotImplementedError):
        the_fake.emit_objectless_event()
    with pytest.raises(NotImplementedError):
        the_fake.fail_payout("po_FAKE00000001")
    with pytest.raises(NotImplementedError):
        the_fake.add_reserve(-100)
