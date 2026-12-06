# SPDX-License-Identifier: AGPL-3.0-or-later
"""The capability probe tries every money route and fails closed (D12, decision 29, S5)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from giving.contracts.provider import (
    ALL_MONEY_ROUTES,
    KeyKind,
    MoneyRoute,
    ProviderError,
    ProviderUnavailable,
)
from giving.core.clock import FakeClock
from giving.providers.keys import LiveKeyRefused
from giving.providers.probe import PAYMENT_PROBES, PROBE_REF, ROUTE_PROBES
from giving.providers.stripe_api import permission_missing
from giving.providers.stripe_provider import probed_account_ref
from tests.unit.providers.stub_http import LIVE_KEY, Disconnect, StubHttp, error, make_provider

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
ACCOUNT = "acct_FAKE001"
ACCOUNT_READ = "get /v1/account"
INTENTS = "post /v1/payment_intents"
SESSIONS = "post /v1/checkout/sessions"

PERMISSION_MESSAGE = (
    "The provided key 'rk_test_***FAKE' does not have the required permissions for this"
    f" endpoint on account '{ACCOUNT}'. Having the 'rak_refund_write' permission would allow"
    " this request to continue."
)
DENIED = (error(403, "invalid_request_error", message=PERMISSION_MESSAGE), 403)
FORBIDDEN_OTHERWISE = (error(403, "invalid_request_error", message="Forbidden"), 403)
MISSING = (error(404, "invalid_request_error", "resource_missing"), 404)
INCOMPLETE = (error(400, "invalid_request_error", "parameter_missing"), 400)
OK = ({"id": "x"}, 200)


def route_paths(route: MoneyRoute, account: str = ACCOUNT) -> list[str]:
    return [f"post {path.replace('{own}', account)}" for path, _ in ROUTE_PROBES[route]]


EVERY_REQUEST = [(route, path) for route in MoneyRoute for path in route_paths(route)]


def script(http: StubHttp, answers: dict[str, tuple[Any, int]]) -> None:
    for route, (body, status) in answers.items():
        http.on(route, body, status)


def safe_answers() -> dict[str, tuple[Any, int]]:
    """What a correctly made restricted key gets."""
    answers = {path: DENIED for _route, path in EVERY_REQUEST}
    return {**answers, ACCOUNT_READ: DENIED, INTENTS: INCOMPLETE, SESSIONS: INCOMPLETE}


def probe(answers: dict[str, tuple[Any, int]], key: str = "rk_test_FAKE001") -> Any:
    provider, http = make_provider(FakeClock(NOW), key=key)
    script(http, answers)
    return provider.probe_capabilities(), http


def test_every_money_route_has_harmless_probes() -> None:
    assert set(ROUTE_PROBES) == ALL_MONEY_ROUTES
    for requests in ROUTE_PROBES.values():
        assert requests
        for path, params in requests:
            assert path.startswith("/v1/")
            # A made-up object, or nothing a request could act on.
            assert PROBE_REF in path or not params or path == "/v1/refunds"


def test_a_safe_key_is_proved_safe_on_every_route_by_harmless_requests() -> None:
    caps, http = probe(safe_answers())
    assert caps.refused_routes == ALL_MONEY_ROUTES
    assert caps.is_safe()
    assert caps.is_usable()
    assert (caps.key_kind, caps.livemode) == (KeyKind.RESTRICTED, False)
    sent = [f"{s.method} {s.path}" for s in http.sent]
    assert sorted(sent) == sorted(
        [ACCOUNT_READ, *(p for _r, p in EVERY_REQUEST), INTENTS, SESSIONS]
    )  # every route tried, each request once
    refund = http.last("post /v1/refunds")
    assert refund.params == {"payment_intent": f"pi_{PROBE_REF}"}
    assert http.last(INTENTS).params == {}  # nothing a charge could be made from
    assert http.last(SESSIONS).params == {}
    # Nothing that could touch money was asked of a real object.
    assert all(PROBE_REF in s.path or s.params in ({}, refund.params) for s in http.sent)


def test_the_payment_probes_are_the_two_ways_we_take_gifts() -> None:
    assert PAYMENT_PROBES == ("/v1/payment_intents", "/v1/checkout/sessions")


def test_a_live_key_is_never_probed() -> None:
    """Fix B item 2: the provider refuses a live key before any request is made."""
    with pytest.raises(LiveKeyRefused):
        probe(safe_answers(), key=LIVE_KEY)


def test_a_test_key_reports_test_mode() -> None:
    caps, _ = probe(safe_answers())
    assert not caps.livemode
    assert caps.is_usable()


@pytest.mark.parametrize(("route", "path"), EVERY_REQUEST)
@pytest.mark.parametrize("answer", [MISSING, INCOMPLETE, OK, FORBIDDEN_OTHERWISE])
def test_a_route_is_refused_only_by_a_refusal_that_states_the_permission_is_missing(
    route: MoneyRoute, path: str, answer: tuple[Any, int]
) -> None:
    caps, _ = probe({**safe_answers(), path: answer})
    assert caps.refused_routes == ALL_MONEY_ROUTES - {route}
    assert not caps.is_safe()
    assert not caps.is_usable()


@pytest.mark.parametrize(
    ("route", "power"),
    [
        (MoneyRoute.REFUND, "can_refund"),
        (MoneyRoute.CHARGE_REFUND, "can_refund"),
        (MoneyRoute.PAYOUT, "can_payout"),
        (MoneyRoute.TRANSFER, "can_transfer"),
        (MoneyRoute.BALANCE_TRANSFER, "can_transfer"),
        (MoneyRoute.BANK_ACCOUNT, "can_edit_bank"),
    ],
)
def test_the_summary_flags_follow_their_routes(route: MoneyRoute, power: str) -> None:
    path = route_paths(route)[-1]
    caps, _ = probe({**safe_answers(), path: MISSING})
    flags = {"can_refund", "can_payout", "can_transfer", "can_edit_bank"}
    assert {flag for flag in flags if getattr(caps, flag)} == {power}


def test_a_key_that_cannot_take_payments_is_safe_but_not_usable() -> None:
    caps, _ = probe({**safe_answers(), SESSIONS: DENIED})
    assert caps.refused_routes == ALL_MONEY_ROUTES
    assert caps.is_safe()
    assert not caps.can_create_payments
    assert not caps.is_usable()


def test_both_payment_probes_are_tried_even_when_the_first_is_refused() -> None:
    caps, http = probe({**safe_answers(), INTENTS: DENIED})
    assert not caps.can_create_payments
    assert http.last(SESSIONS)


def test_the_account_is_read_when_the_key_may_and_kept() -> None:
    provider, http = make_provider(FakeClock(NOW))
    other = "acct_FAKE002"
    answers = {path: DENIED for _r, path in EVERY_REQUEST if ACCOUNT not in path}
    answers.update({p: DENIED for route in MoneyRoute for p in route_paths(route, other)})
    script(http, {**answers, ACCOUNT_READ: ({"id": other, "object": "account"}, 200)})
    http.on(INTENTS, *INCOMPLETE).on(SESSIONS, *INCOMPLETE)
    assert probed_account_ref(provider) is None
    caps = provider.probe_capabilities()
    assert caps.is_usable()
    assert http.last(f"post /v1/accounts/{other}")
    assert probed_account_ref(provider) == other


def test_the_account_named_in_the_refusal_is_kept() -> None:
    provider, http = make_provider(FakeClock(NOW))
    script(http, safe_answers())
    provider.probe_capabilities()
    assert probed_account_ref(provider) == ACCOUNT


@pytest.mark.parametrize(
    "account_answer",
    [
        (error(403, "invalid_request_error", message="no account named"), 403),
        (error(403, "invalid_request_error", message="acct_FAKE1 and acct_FAKE2"), 403),
        ({"object": "account"}, 200),
    ],
)
def test_without_the_account_its_routes_cannot_be_refused(
    account_answer: tuple[Any, int],
) -> None:
    caps, http = probe({**safe_answers(), ACCOUNT_READ: account_answer})
    assert caps.refused_routes == ALL_MONEY_ROUTES - {
        MoneyRoute.BANK_ACCOUNT,
        MoneyRoute.ACCOUNT_UPDATE,
    }
    assert caps.can_edit_bank  # fail closed: the account stays pending
    assert not caps.is_safe()
    assert not [s for s in http.sent if s.path.startswith("/v1/accounts/")]


@pytest.mark.parametrize(
    ("route", "answer", "raised"),
    [
        ("post /v1/refunds", (Disconnect, 200), ProviderUnavailable),
        ("post /v1/refunds", (error(429, "rate_limit_error"), 429), ProviderUnavailable),
        ("post /v1/refunds", (error(500, "api_error"), 500), ProviderError),
        ("post /v1/refunds", (error(401, "invalid_request_error"), 401), ProviderError),
        ("post /v1/refunds", (error(409, "idempotency_error"), 409), ProviderError),
        ("post /v1/topups", (error(500, "api_error"), 500), ProviderError),
        (ACCOUNT_READ, (Disconnect, 200), ProviderUnavailable),
        (ACCOUNT_READ, (error(500, "api_error"), 500), ProviderError),
        (SESSIONS, (error(500, "api_error"), 500), ProviderError),
        (SESSIONS, (Disconnect, 200), ProviderUnavailable),
    ],
)
def test_an_answer_that_proves_nothing_stops_the_probe(
    route: str, answer: tuple[Any, int], raised: type[Exception]
) -> None:
    provider, http = make_provider(FakeClock(NOW))
    script(http, {**safe_answers(), route: answer})
    with pytest.raises(raised):
        provider.probe_capabilities()


@pytest.mark.parametrize(
    ("message", "missing"),
    [
        (PERMISSION_MESSAGE, True),
        ("This key does not have the required permissions for this endpoint", True),
        ("Having the 'rak_payout_write' permission would allow this request to continue.", True),
        ("Forbidden", False),
        ("Your account cannot currently make live charges.", False),
        (None, False),
        (403, False),
    ],
)
def test_only_a_message_stating_the_missing_permission_counts(
    message: object, missing: bool
) -> None:
    assert permission_missing(message) is missing


@pytest.mark.parametrize("answer", [OK, MISSING, INCOMPLETE])
def test_getting_past_the_permission_check_proves_a_key_takes_gifts(
    answer: tuple[Any, int],
) -> None:
    caps, _ = probe({**safe_answers(), INTENTS: answer, SESSIONS: answer})
    assert caps.can_create_payments


def test_only_a_stripe_or_fake_provider_can_name_its_account() -> None:
    from giving.providers.accounts import account_ref_of
    from giving.providers.fake import FakeProvider

    provider, http = make_provider(FakeClock(NOW))
    assert account_ref_of(provider) is None  # not probed yet
    script(http, safe_answers())
    provider.probe_capabilities()
    assert account_ref_of(provider) == ACCOUNT
    the_fake = FakeProvider(FakeClock(NOW), account_ref="acct_FAKE7", webhook_secret=None)
    assert account_ref_of(the_fake) == "acct_FAKE7"
    assert account_ref_of(object()) is None  # type: ignore[arg-type]
