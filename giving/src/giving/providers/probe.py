# SPDX-License-Identifier: AGPL-3.0-or-later
"""The capability probe for a Stripe key (decision D12, decision 29, ENGINEERING-STANDARDS S5).

A restricted key's permissions cannot be read from Stripe, so they are **proved**: every route
by which a key could move money (``contracts.provider.MoneyRoute``) is tried with requests
that cannot do harm even if the key has the power: a made-up object id
(``*_giving_capability_probe``), or no parameters at all, so Stripe refuses them as
incomplete. A route counts as **refused** only when every one of its requests is answered
403 **with a message stating the key lacks the permission**. Anything else (404 "no such
object", 400 "missing parameter", a 403 for any other reason, a 200) leaves the route
unrefused, and an account with an unrefused route stays ``pending`` (decision 29).

=========================  ====================================================================
Route                      Requests (all ``POST``)
=========================  ====================================================================
refund                     ``/v1/refunds`` for a made-up payment
charge_refund              ``/v1/charges/<made-up>/refunds`` and ``/v1/charges/<made-up>/refund``
charge_update              ``/v1/charges/<made-up>``
payout                     ``/v1/payouts`` (no parameters), ``/v1/payouts/<made-up>/cancel``
transfer                   ``/v1/transfers`` (no parameters), ``/v1/transfers/<made-up>``
topup                      ``/v1/topups`` (no parameters)
balance_transfer           ``/v1/balance_transfers`` (no parameters)
bank_account               ``/v1/accounts/<own>/external_accounts`` (no parameters) and
                           ``/v1/accounts/<own>/external_accounts/<made-up>``
account_update             ``/v1/accounts/<own>`` (no parameters: changes nothing)
application_fee_refund     ``/v1/application_fees/<made-up>/refunds``
issuing                    ``/v1/issuing/cards`` (no parameters)
treasury_outbound_payment  ``/v1/treasury/outbound_payments`` (no parameters)
treasury_outbound_transfer ``/v1/treasury/outbound_transfers`` (no parameters)
=========================  ====================================================================

Taking gifts is proved the other way: ``/v1/payment_intents`` and ``/v1/checkout/sessions``
with no parameters must both get past the permission check (400/402/404/200).

**Fail closed.** An answer that proves nothing about permissions (a server error, 401, 409,
a rate limit, no answer) stops the probe with ``ProviderError``/``ProviderUnavailable`` and
nothing is recorded. The four summary flags (``can_refund`` ...) are true unless every route
behind them was refused.

**The account id** is needed for the two account routes. It comes from ``GET /v1/account``
if the key may read it, or else from Stripe's permission error, which names the account. If
neither gives it, those routes cannot be refused: the account stays pending. The probe keeps
the id it found (``ProbeResult.account_ref``) for ``provider_accounts.account_ref``
(contract-gaps 72).
"""

from __future__ import annotations

from dataclasses import dataclass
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

_OWN: Final = "{own}"
"""Stands for the account's own id in a route's path."""

# VERIFY-WITH-STRIPE: 2 - each request is refused with a permission error before Stripe looks
# at the object, and with the permission cannot do harm (made-up ids, no parameters).
# VERIFY-WITH-STRIPE: 24 - the probe's calls work from our servers' addresses when the key is
# restricted to them.
ROUTE_PROBES: Final[dict[MoneyRoute, tuple[tuple[str, dict[str, object]], ...]]] = {
    MoneyRoute.REFUND: (("/v1/refunds", {"payment_intent": f"pi_{PROBE_REF}"}),),
    MoneyRoute.CHARGE_REFUND: (
        (f"/v1/charges/ch_{PROBE_REF}/refunds", {}),
        (f"/v1/charges/ch_{PROBE_REF}/refund", {}),
    ),
    MoneyRoute.CHARGE_UPDATE: ((f"/v1/charges/ch_{PROBE_REF}", {}),),
    MoneyRoute.PAYOUT: (("/v1/payouts", {}), (f"/v1/payouts/po_{PROBE_REF}/cancel", {})),
    MoneyRoute.TRANSFER: (("/v1/transfers", {}), (f"/v1/transfers/tr_{PROBE_REF}", {})),
    MoneyRoute.TOPUP: (("/v1/topups", {}),),
    MoneyRoute.BALANCE_TRANSFER: (("/v1/balance_transfers", {}),),
    MoneyRoute.BANK_ACCOUNT: (
        (f"/v1/accounts/{_OWN}/external_accounts", {}),
        (f"/v1/accounts/{_OWN}/external_accounts/ba_{PROBE_REF}", {}),
    ),
    MoneyRoute.ACCOUNT_UPDATE: ((f"/v1/accounts/{_OWN}", {}),),
    MoneyRoute.APPLICATION_FEE_REFUND: ((f"/v1/application_fees/fee_{PROBE_REF}/refunds", {}),),
    MoneyRoute.ISSUING: (("/v1/issuing/cards", {}),),
    MoneyRoute.TREASURY_OUTBOUND_PAYMENT: (("/v1/treasury/outbound_payments", {}),),
    MoneyRoute.TREASURY_OUTBOUND_TRANSFER: (("/v1/treasury/outbound_transfers", {}),),
}
"""Every ``MoneyRoute`` and the harmless requests that try it (module docstring)."""

PAYMENT_PROBES: Final = ("/v1/payment_intents", "/v1/checkout/sessions")

_PROVES_POWER: Final = frozenset({FailureKind.INVALID_REQUEST, FailureKind.CARD})


@dataclass(frozen=True, slots=True)
class ProbeResult:
    capabilities: Capabilities
    account_ref: str | None


def _proves_nothing(failure: ApiFailure) -> ProviderError:
    if failure.kind in {FailureKind.CONNECTION, FailureKind.RATE_LIMITED}:
        return ProviderUnavailable("the capability probe got no usable answer")
    return ProviderError("the capability probe got an answer that proves nothing")


def _refused(api: StripeApi, path: str, params: dict[str, object]) -> bool:
    """True only if Stripe refused the request saying the key lacks the permission."""
    try:
        api.request("post", path, params)
    except ApiFailure as failure:
        if failure.kind is FailureKind.PERMISSION:
            return failure.permission_missing
        if failure.kind in _PROVES_POWER:
            return False
        raise _proves_nothing(failure) from None
    return False  # it succeeded: certainly not refused (none of these can, in practice)


def _has_power(api: StripeApi, path: str) -> bool:
    """True if a request with no parameters got past Stripe's permission check."""
    try:
        api.request("post", path, {})
    except ApiFailure as failure:
        if failure.kind is FailureKind.PERMISSION:
            return False
        if failure.kind in _PROVES_POWER:
            return True
        raise _proves_nothing(failure) from None
    return True


def _own_account(api: StripeApi) -> str | None:
    try:
        account = api.request("get", "/v1/account")
    except ApiFailure as failure:
        if failure.kind is FailureKind.PERMISSION:
            return failure.account_in_message
        if failure.kind in {FailureKind.CONNECTION, FailureKind.RATE_LIMITED}:
            raise ProviderUnavailable("the capability probe got no usable answer") from None
        raise ProviderError("the capability probe could not read the account") from None
    try:
        return j.text(account, "id")
    except j.BadShape:
        return None


def _route_refused(api: StripeApi, route: MoneyRoute, account: str | None) -> bool:
    refusals = []
    for path, params in ROUTE_PROBES[route]:
        if _OWN in path:
            if account is None:
                return False  # cannot be tried, so cannot be refused: fail closed
            path = path.replace(_OWN, account)
        refusals.append(_refused(api, path, params))
    return all(refusals)


def probe_stripe_key(api: StripeApi, *, key_kind: KeyKind, livemode: bool) -> ProbeResult:
    """Prove what the key behind ``api`` can do. ``key_kind`` and ``livemode`` come from
    the key's prefix (``classify_key``, ``key_is_live``). See the module docstring."""
    account = _own_account(api)
    refused = frozenset(route for route in MoneyRoute if _route_refused(api, route, account))
    powers = [_has_power(api, path) for path in PAYMENT_PROBES]  # each one tried
    can_create_payments = all(powers)
    capabilities = Capabilities(
        refused_routes=refused,
        can_refund=not {MoneyRoute.REFUND, MoneyRoute.CHARGE_REFUND} <= refused,
        can_payout=MoneyRoute.PAYOUT not in refused,
        can_transfer=not {MoneyRoute.TRANSFER, MoneyRoute.BALANCE_TRANSFER} <= refused,
        can_edit_bank=MoneyRoute.BANK_ACCOUNT not in refused,
        can_create_payments=can_create_payments,
        key_kind=key_kind,
        livemode=livemode,
    )
    return ProbeResult(capabilities, account)
