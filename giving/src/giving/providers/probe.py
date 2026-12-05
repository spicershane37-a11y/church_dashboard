# SPDX-License-Identifier: AGPL-3.0-or-later
"""The capability probe for a Stripe key (decision D12, ENGINEERING-STANDARDS S5).

A restricted key's permissions cannot be read from Stripe, so they are **proved**: each
forbidden power is tried with a request that cannot do harm even if the key has the power.

========================  ==============================================  ===================
Power                     Probe (an object that does not exist)           Proves "can"
========================  ==============================================  ===================
refund                    ``POST /v1/refunds`` for a made-up payment        anything but 403
pay out                   ``POST /v1/payouts/<made-up>/cancel``           anything but 403
transfer                  ``POST /v1/transfers/<made-up>`` (update)        anything but 403
edit a bank account       ``POST /v1/accounts/<own>/external_accounts/   anything but 403
                          <made-up>`` (update)
take payments             ``POST /v1/payment_intents`` and                 both not 403
                          ``POST /v1/checkout/sessions`` with no
                          parameters (refused as incomplete)
========================  ==============================================  ===================

**Fail closed.** Only Stripe's "permission denied" (HTTP 403) proves a power is absent. "No
such object" (404) or "missing parameter" (400) prove the key got past the permission check
and so **has** the power. Any other answer (a server error, a rate limit, no answer) proves
nothing: the probe stops with ``ProviderUnavailable``/``ProviderError`` and nothing is
recorded, so the account cannot become active on a guess. A bad key (401) is
``ProviderError``.

**The account id** is needed for the bank probe. It comes from ``GET /v1/account`` if the
key may read it; otherwise from Stripe's permission error, which names the account
(``... on account 'acct_...'``). If neither gives it, the bank power cannot be disproved
and is reported as present (fail closed): the account stays pending. Both sources are
**assumptions to verify** in Stripe's test mode (``docs/build-notes/providers.md``).
"""

from __future__ import annotations

from typing import Final

from giving.contracts.provider import (
    Capabilities,
    KeyKind,
    MoneyRoute,
    ProviderError,
    ProviderUnavailable,
)
from giving.providers import _json as j
from giving.providers.stripe_api import ApiFailure, FailureKind, StripeApi

PROBE_REF: Final = "giving_capability_probe"
"""The made-up id every probe names. No real Stripe object has it (Stripe's ids are a
prefix and random characters)."""

_PROVES_POWER: Final = frozenset({FailureKind.INVALID_REQUEST, FailureKind.CARD})


def _has_power(api: StripeApi, path: str, params: dict[str, object] | None = None) -> bool:
    """True if the request got past Stripe's permission check, False if it was refused
    for want of permission. Raises if the answer proves neither."""
    try:
        api.request("post", path, params or {})
    except ApiFailure as failure:
        if failure.kind is FailureKind.PERMISSION:
            return False
        if failure.kind in _PROVES_POWER:
            return True
        if failure.kind in {FailureKind.CONNECTION, FailureKind.RATE_LIMITED}:
            raise ProviderUnavailable("the capability probe got no usable answer") from None
        raise ProviderError("the capability probe got an answer that proves nothing") from None
    # It succeeded: certainly a power. (None of these requests can succeed in practice.)
    return True


def _own_account(api: StripeApi) -> str | None:
    try:
        account = api.request("get", "/v1/account")
    except ApiFailure as failure:
        if failure.kind is FailureKind.PERMISSION and failure.account_in_message:
            return failure.account_in_message
        if failure.kind is FailureKind.PERMISSION:
            return None
        if failure.kind in {FailureKind.CONNECTION, FailureKind.RATE_LIMITED}:
            raise ProviderUnavailable("the capability probe got no usable answer") from None
        raise ProviderError("the capability probe could not read the account") from None
    try:
        return j.text(account, "id")
    except j.BadShape:
        return None


def probe_stripe_key(api: StripeApi, *, key_kind: KeyKind, livemode: bool) -> Capabilities:
    """Prove what the key behind ``api`` can do. ``key_kind`` and ``livemode`` come from
    the key's prefix (``classify_key``, ``key_is_live``). See the module docstring."""
    can_refund = _has_power(api, "/v1/refunds", {"payment_intent": f"pi_{PROBE_REF}"})
    can_payout = _has_power(api, f"/v1/payouts/po_{PROBE_REF}/cancel")
    can_transfer = _has_power(
        api, f"/v1/transfers/tr_{PROBE_REF}", {"metadata": {"giving_probe": "1"}}
    )
    account = _own_account(api)
    can_edit_bank = (
        True
        if account is None
        else _has_power(
            api,
            f"/v1/accounts/{account}/external_accounts/ba_{PROBE_REF}",
            {"metadata": {"giving_probe": "1"}},
        )
    )
    can_create_payments = _has_power(api, "/v1/payment_intents") and _has_power(
        api, "/v1/checkout/sessions"
    )
    # FIX-PHASE(providers): probe every MoneyRoute and count only a refusal that states the
    # permission is missing (decision 29, review P04-4). Until then only these four routes
    # are reported refused, so no Stripe key is ever safe.
    refused = {
        route
        for route, power in (
            (MoneyRoute.REFUND, can_refund),
            (MoneyRoute.PAYOUT, can_payout),
            (MoneyRoute.TRANSFER, can_transfer),
            (MoneyRoute.BANK_ACCOUNT, can_edit_bank),
        )
        if not power
    }
    return Capabilities(
        refused_routes=frozenset(refused),
        can_refund=can_refund,
        can_payout=can_payout,
        can_transfer=can_transfer,
        can_edit_bank=can_edit_bank,
        can_create_payments=can_create_payments,
        key_kind=key_kind,
        livemode=livemode,
    )
