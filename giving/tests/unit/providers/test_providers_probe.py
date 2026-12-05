# SPDX-License-Identifier: AGPL-3.0-or-later
"""The capability probe proves a key cannot move money, and fails closed (D12, S5)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from giving.contracts.provider import KeyKind, MoneyRoute, ProviderError, ProviderUnavailable
from giving.core.clock import FakeClock
from giving.providers.probe import PROBE_REF
from tests.unit.providers.stub_http import LIVE_KEY, Disconnect, StubHttp, error, make_provider

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
ACCOUNT = "acct_FAKE001"

REFUND = "post /v1/refunds"
PAYOUT = f"post /v1/payouts/po_{PROBE_REF}/cancel"
TRANSFER = f"post /v1/transfers/tr_{PROBE_REF}"
ACCOUNT_READ = "get /v1/account"
BANK = f"post /v1/accounts/{ACCOUNT}/external_accounts/ba_{PROBE_REF}"
INTENTS = "post /v1/payment_intents"
SESSIONS = "post /v1/checkout/sessions"

DENIED = (
    error(
        403, "invalid_request_error", message=f"... on account '{ACCOUNT}'. Having the 'rak_x' ..."
    ),
    403,
)
MISSING = (error(404, "invalid_request_error", "resource_missing"), 404)
INCOMPLETE = (error(400, "invalid_request_error", "parameter_missing"), 400)


# The routes the Phase 1 probe tries (contract-gaps 29: not yet every MoneyRoute).
PROBED_TODAY = {MoneyRoute.REFUND, MoneyRoute.PAYOUT, MoneyRoute.TRANSFER, MoneyRoute.BANK_ACCOUNT}


def script(http: StubHttp, answers: dict[str, tuple[Any, int]]) -> None:
    for route, (body, status) in answers.items():
        http.on(route, body, status)


def safe_answers() -> dict[str, tuple[Any, int]]:
    """What a correctly made restricted key gets."""
    return {
        REFUND: DENIED,
        PAYOUT: DENIED,
        TRANSFER: DENIED,
        ACCOUNT_READ: DENIED,
        BANK: DENIED,
        INTENTS: INCOMPLETE,
        SESSIONS: INCOMPLETE,
    }


def probe(answers: dict[str, tuple[Any, int]], key: str = "rk_test_FAKE001") -> Any:
    provider, http = make_provider(FakeClock(NOW), key=key)
    script(http, answers)
    return provider.probe_capabilities(), http


def test_a_safe_key_is_proved_safe_by_harmless_requests() -> None:
    caps, http = probe(safe_answers())
    # FIX-PHASE(providers): probe every MoneyRoute (decision 29); then this key is usable.
    assert caps.refused_routes == {
        MoneyRoute.REFUND,
        MoneyRoute.PAYOUT,
        MoneyRoute.TRANSFER,
        MoneyRoute.BANK_ACCOUNT,
    }
    assert not caps.is_usable()
    assert (caps.key_kind, caps.livemode) == (KeyKind.RESTRICTED, False)
    refund = http.last(REFUND)
    assert refund.params == {"payment_intent": f"pi_{PROBE_REF}"}
    assert http.last(INTENTS).params == {}  # nothing a charge could be made from
    assert http.last(SESSIONS).params == {}
    # Nothing that could touch money was asked of a real object.
    assert all(PROBE_REF in s.path or s.params in ({}, refund.params) for s in http.sent)


def test_a_live_key_reports_live() -> None:
    caps, _ = probe(safe_answers(), key=LIVE_KEY)
    assert caps.livemode
    # FIX-PHASE(providers): probe every MoneyRoute (decision 29); then this key is usable.
    assert caps.refused_routes == {
        MoneyRoute.REFUND,
        MoneyRoute.PAYOUT,
        MoneyRoute.TRANSFER,
        MoneyRoute.BANK_ACCOUNT,
    }
    assert not caps.is_usable()


@pytest.mark.parametrize(
    ("route", "power"),
    [
        (REFUND, "can_refund"),
        (PAYOUT, "can_payout"),
        (TRANSFER, "can_transfer"),
        (BANK, "can_edit_bank"),
    ],
)
@pytest.mark.parametrize("answer", [MISSING, INCOMPLETE, ({"id": "x"}, 200)])
def test_getting_past_the_permission_check_proves_the_power(
    route: str, power: str, answer: tuple[Any, int]
) -> None:
    caps, _ = probe({**safe_answers(), route: answer})
    assert getattr(caps, power)
    assert not caps.is_safe()


def test_a_key_that_cannot_take_payments_is_safe_but_not_usable() -> None:
    caps, _ = probe({**safe_answers(), SESSIONS: DENIED})
    assert caps.refused_routes == {
        MoneyRoute.REFUND,
        MoneyRoute.PAYOUT,
        MoneyRoute.TRANSFER,
        MoneyRoute.BANK_ACCOUNT,
    }  # FIX-PHASE(providers): every route
    assert not caps.can_create_payments


def test_the_account_is_read_when_the_key_may() -> None:
    caps, http = probe(
        {**safe_answers(), ACCOUNT_READ: ({"id": ACCOUNT, "object": "account"}, 200)}
    )
    assert not caps.can_edit_bank
    assert http.last(BANK)


@pytest.mark.parametrize(
    "account_answer",
    [
        (error(403, "invalid_request_error", message="no account named"), 403),
        (error(403, "invalid_request_error", message="acct_FAKE1 and acct_FAKE2"), 403),
        ({"object": "account"}, 200),
    ],
)
def test_without_the_account_the_bank_power_cannot_be_disproved(
    account_answer: tuple[Any, int],
) -> None:
    caps, http = probe({**safe_answers(), ACCOUNT_READ: account_answer})
    assert caps.can_edit_bank  # fail closed: the account stays pending
    assert not caps.is_safe()
    assert not [s for s in http.sent if "external_accounts" in s.path]


@pytest.mark.parametrize(
    ("route", "answer", "raised"),
    [
        (REFUND, (Disconnect, 200), ProviderUnavailable),
        (REFUND, (error(429, "rate_limit_error"), 429), ProviderUnavailable),
        (REFUND, (error(500, "api_error"), 500), ProviderError),
        (REFUND, (error(401, "invalid_request_error"), 401), ProviderError),
        (REFUND, (error(409, "idempotency_error"), 409), ProviderError),
        (ACCOUNT_READ, (Disconnect, 200), ProviderUnavailable),
        (ACCOUNT_READ, (error(500, "api_error"), 500), ProviderError),
        (SESSIONS, (error(500, "api_error"), 500), ProviderError),
    ],
)
def test_an_answer_that_proves_nothing_stops_the_probe(
    route: str, answer: tuple[Any, int], raised: type[Exception]
) -> None:
    provider, http = make_provider(FakeClock(NOW))
    script(http, {**safe_answers(), route: answer})
    with pytest.raises(raised):
        provider.probe_capabilities()
