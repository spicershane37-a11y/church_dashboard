# SPDX-License-Identifier: AGPL-3.0-or-later
"""``StripeProvider``: one church's Stripe account, reached with its restricted key.

Hosted Checkout by redirect (payment and set-up modes), saved payment methods charged
off-session with our idempotency key, events verified on the raw body, objects fetched
afresh, payouts and their lines with the source expanded, and the capability probe. **No
Stripe Billing, no Connect, and nothing that moves money out**: the interface has no such
method, and this class adds none (a test lists its public methods).

What each Stripe failure means (decisions D19, D32):

=====================  ===========================  =====================================
Stripe answered         ``charge_saved``             every other method
=====================  ===========================  =====================================
402 card error          ``ChargeResult`` failed or   ``ProviderError``
                        requires action
400 / 404 / 401 / 403   ``ProviderError``            ``ProviderError``
429 rate limited        ``ProviderUnavailable``      ``ProviderUnavailable``
no answer (timeout,     ``OutcomeUnknown``           ``ProviderUnavailable``
connection lost)
409 / idempotency       ``OutcomeUnknown``           ``ProviderError``
5xx or unreadable       ``OutcomeUnknown``           ``ProviderError``
=====================  ===========================  =====================================

Every payment carries ``metadata[giving_reference]`` (the gift) and
``metadata[giving_attempt]`` (the attempt), so it can be found after the idempotency window
(``find_payment_for_attempt``). No name or email is ever sent to Stripe or read back.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from datetime import UTC, date, datetime, time, timedelta
from typing import Final

from giving.contracts.provider import (
    Capabilities,
    ChargeResult,
    ChargeStatus,
    CheckoutMode,
    CheckoutRedirect,
    CheckoutRequest,
    CheckoutResult,
    FailureCode,
    KeyKind,
    LookupResult,
    OutcomeUnknown,
    PaymentLookup,
    PaymentMethodState,
    PaymentState,
    PayoutLine,
    PayoutSummary,
    ProviderError,
    ProviderEvent,
    ProviderObject,
    ProviderObjectKind,
    ProviderUnavailable,
    SavedChargeRequest,
    classify_key,
    key_is_live,
)
from giving.core.clock import Clock
from giving.core.errors import InvalidInput
from giving.providers import _json as j
from giving.providers import signature
from giving.providers import stripe_shapes as shapes
from giving.providers.events import event_from_json, parse_event_body
from giving.providers.probe import probe_stripe_key
from giving.providers.stripe_api import ApiFailure, FailureKind, Method, StripeApi

PAGE_SIZE: Final = 100
MAX_PAGES: Final = 1000
"""A list that has not ended after this many pages is treated as an error (a loop guard)."""

CHECKOUT_LIFETIME: Final = timedelta(hours=24)
"""Stripe's default and longest Checkout Session lifetime."""

_PAYMENT_EXPAND: Final = ("latest_charge.balance_transaction",)
_CHECKOUT_EXPAND: Final = (
    "payment_intent.payment_method",
    "payment_intent.latest_charge",
    "setup_intent.payment_method",
)
_OBJECT_PATHS: Final = {
    ProviderObjectKind.PAYMENT_METHOD: "/v1/payment_methods/",
    ProviderObjectKind.REFUND: "/v1/refunds/",
    ProviderObjectKind.DISPUTE: "/v1/disputes/",
    ProviderObjectKind.PAYOUT: "/v1/payouts/",
}


def _plain(failure: ApiFailure) -> ProviderError:
    """A failure of anything but ``charge_saved``: known to have done nothing, or a read."""
    if failure.kind in {FailureKind.CONNECTION, FailureKind.RATE_LIMITED}:
        return ProviderUnavailable(f"stripe could not be reached ({failure.kind.value})")
    return ProviderError(f"stripe refused the request ({failure.kind.value})")


def _metadata(reference: str, attempt_reference: str | None) -> dict[str, str]:
    data = {shapes.REFERENCE_KEY: reference}
    if attempt_reference is not None:
        data[shapes.ATTEMPT_KEY] = attempt_reference
    return data


class StripeProvider:
    """``PaymentProvider`` for Stripe. Holds one church's key (inside ``api``) and its
    webhook signing secret; neither appears in ``repr`` or in any error."""

    __slots__ = ("_api", "_clock", "_key_kind", "_livemode", "_webhook_secret")

    def __init__(
        self,
        *,
        api_key: str,
        webhook_secret: str | None,
        clock: Clock,
        api: StripeApi,
    ) -> None:
        """``api_key`` is the key ``api`` was built with; only its prefix is read here and
        the key itself is not kept on this object."""
        # Defence in depth (decision D12): the accounts API and the factory refuse it too.
        self._key_kind = classify_key(api_key)
        if self._key_kind is not KeyKind.RESTRICTED:
            raise InvalidInput("StripeProvider takes only a restricted key (rk_)")
        self._webhook_secret = webhook_secret
        self._clock = clock
        self._livemode = key_is_live(api_key)
        self._api = api

    def __repr__(self) -> str:
        mode = "live" if self._livemode else "test"
        return f"StripeProvider(mode={mode}, key=<hidden>, webhook_secret=<hidden>)"

    # --- helpers ---------------------------------------------------------------------------

    def _call(
        self,
        method: Method,
        path: str,
        params: Mapping[str, object] | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> j.Json:
        try:
            return self._api.request(method, path, params, idempotency_key=idempotency_key)
        except ApiFailure as failure:
            raise _plain(failure) from None

    def _pages(self, path: str, params: Mapping[str, object]) -> Iterator[j.Json]:
        """Every item of a Stripe list, in Stripe's order (newest first), page by page."""
        after: str | None = None
        for _ in range(MAX_PAGES):
            query = {**params, "limit": PAGE_SIZE}
            if after is not None:
                query["starting_after"] = after
            page = self._call("get", path, query)
            data = j.items(page, "data")
            yield from data
            if not j.boolean(page, "has_more") or not data:
                return
            after = j.text(data[-1], "id")
        raise ProviderError("a list from stripe did not end")

    # --- PaymentProvider -------------------------------------------------------------------

    def probe_capabilities(self) -> Capabilities:
        return probe_stripe_key(self._api, key_kind=self._key_kind, livemode=self._livemode)

    def create_checkout(self, req: CheckoutRequest, *, idempotency_key: str) -> CheckoutRedirect:
        params: dict[str, object] = {
            "mode": req.mode.value,
            "payment_method_types": [shapes.STRIPE_METHOD_TYPES[k] for k in req.method_kinds],
            "client_reference_id": req.reference,
            "metadata": _metadata(req.reference, req.attempt_reference),
            "success_url": req.success_url,
            "cancel_url": req.cancel_url,
            "expires_at": int(
                (req.expires_at or self._clock.now() + CHECKOUT_LIFETIME).timestamp()
            ),
        }
        customer = req.customer_ref
        if req.mode is CheckoutMode.PAYMENT:
            params["line_items"] = [
                {
                    "price_data": {
                        "currency": req.currency,
                        "unit_amount": req.amount_cents,
                        "product_data": {"name": req.description},
                    },
                    "quantity": 1,
                }
            ]
            intent_data: dict[str, object] = {
                "metadata": _metadata(req.reference, req.attempt_reference),
                "description": req.description,
            }
            if req.save_method:
                intent_data["setup_future_usage"] = "off_session"
            params["payment_intent_data"] = intent_data
            if customer is None:
                params["customer_creation"] = "always"
        else:
            # Set-up mode cannot create a customer itself: make one first, with the same
            # idempotency key family, carrying our reference only (no name, no email).
            if customer is None:
                made = self._call(
                    "post",
                    "/v1/customers",
                    {"metadata": {shapes.REFERENCE_KEY: req.reference}},
                    idempotency_key=f"{idempotency_key}-customer",
                )
                customer = self._read(lambda: j.text(made, "id"))
            params["setup_intent_data"] = {
                "metadata": _metadata(req.reference, None),
                "description": req.description,
            }
        if customer is not None:
            params["customer"] = customer
        session = self._call(
            "post", "/v1/checkout/sessions", params, idempotency_key=idempotency_key
        )
        return self._read(
            lambda: CheckoutRedirect(
                checkout_ref=j.text(session, "id"),
                url=_https(j.text(session, "url")),
                expires_at=j.instant(session, "expires_at"),
            )
        )

    def fetch_checkout(self, ref: str) -> CheckoutResult:
        session = self._call(
            "get", f"/v1/checkout/sessions/{_ref(ref)}", {"expand": list(_CHECKOUT_EXPAND)}
        )
        return self._read(lambda: shapes.checkout_result(session))

    def charge_saved(self, req: SavedChargeRequest, *, idempotency_key: str) -> ChargeResult:
        params: dict[str, object] = {
            "amount": req.amount_cents,
            "currency": req.currency,
            "customer": req.customer_ref,
            "payment_method": req.payment_method_ref,
            "payment_method_types": [shapes.STRIPE_METHOD_TYPES[req.method_kind]],
            "off_session": True,
            "confirm": True,
            "description": req.description,
            "metadata": _metadata(req.reference, req.attempt_reference),
        }
        if req.mandate_ref is not None:
            params["mandate"] = req.mandate_ref
        try:
            intent = self._api.request(
                "post", "/v1/payment_intents", params, idempotency_key=idempotency_key
            )
        except ApiFailure as failure:
            return _charge_failure(failure, idempotency_key)
        try:
            return _charge_result(intent)
        except (j.BadShape, InvalidInput):
            # Stripe answered 200 but we cannot read it: the charge may well exist.
            raise OutcomeUnknown(idempotency_key, "unreadable answer") from None

    def fetch_payment(self, ref: str) -> PaymentState:
        intent = self._call(
            "get", f"/v1/payment_intents/{_ref(ref)}", {"expand": list(_PAYMENT_EXPAND)}
        )
        return self._read(lambda: shapes.payment_state(intent))

    def find_payment_for_attempt(
        self, attempt_reference: str, *, customer_ref: str | None, created_after: datetime
    ) -> PaymentLookup:
        """With the customer known, the complete (strongly consistent) list of the
        customer's payments since ``created_after`` is read and filtered. Without it,
        Stripe's search is used, which can lag new objects by about a minute (the caller's
        replay window covers that, decision D32). Any error, more than one match, or a
        malformed answer is ``cannot_tell``."""
        since = int(created_after.timestamp())
        try:
            if customer_ref is not None:
                found = [
                    intent
                    for intent in self._pages(
                        "/v1/payment_intents",
                        {"customer": customer_ref, "created": {"gte": since}},
                    )
                    if j.metadata(intent).get(shapes.ATTEMPT_KEY) == attempt_reference
                ]
            else:
                found = list(self._search(attempt_reference, since))
            if len(found) > 1:
                return PaymentLookup(LookupResult.CANNOT_TELL)
            if not found:
                return PaymentLookup(LookupResult.NOT_FOUND)
            # Read again by id, so the answer has the charge and fee like fetch_payment.
            return PaymentLookup(LookupResult.FOUND, self.fetch_payment(j.text(found[0], "id")))
        except ProviderError:
            return PaymentLookup(LookupResult.CANNOT_TELL)

    def _search(self, attempt_reference: str, since: int) -> Iterator[j.Json]:
        if not attempt_reference.replace("-", "").isalnum():
            raise ProviderError("an attempt reference is an id")
        query = f"metadata['{shapes.ATTEMPT_KEY}']:'{attempt_reference}' AND created>={since}"
        page_token: str | None = None
        for _ in range(MAX_PAGES):
            params: dict[str, object] = {"query": query, "limit": PAGE_SIZE}
            if page_token is not None:
                params["page"] = page_token
            page = self._call("get", "/v1/payment_intents/search", params)
            yield from j.items(page, "data")
            if not j.boolean(page, "has_more"):
                return
            page_token = j.text(page, "next_page")
        raise ProviderError("a search from stripe did not end")

    def verify_webhook(self, raw_body: bytes, headers: Mapping[str, str]) -> ProviderEvent:
        signature.verify(raw_body, headers, self._webhook_secret, now=self._clock.now())
        return parse_event_body(raw_body, livemode=self._livemode)

    def fetch_payment_method(self, ref: str) -> PaymentMethodState:
        """``PaymentProvider.fetch_payment_method``. FIX-PHASE(providers): ``ObjectGone`` on
        Stripe's "no such payment method" and ``verified`` from the account's real state."""
        data = self._call("get", f"{_OBJECT_PATHS[ProviderObjectKind.PAYMENT_METHOD]}{_ref(ref)}")
        return self._read(lambda: shapes.payment_method_state(data))

    def fetch_event_object(self, event: ProviderEvent) -> ProviderObject:
        kind, ref = event.object_kind, event.object_ref
        if kind is ProviderObjectKind.CHECKOUT:
            return ProviderObject(kind, ref, checkout=self.fetch_checkout(ref))
        if kind is ProviderObjectKind.PAYMENT:
            return ProviderObject(kind, ref, payment=self.fetch_payment(ref))
        if kind is ProviderObjectKind.OTHER:
            return ProviderObject(kind, ref)
        data = self._call("get", f"{_OBJECT_PATHS[kind]}{_ref(ref)}")
        if kind is ProviderObjectKind.PAYMENT_METHOD:
            return ProviderObject(
                kind, ref, payment_method=self._read(lambda: shapes.payment_method_state(data))
            )
        if kind is ProviderObjectKind.REFUND:
            return ProviderObject(kind, ref, refund=self._read(lambda: shapes.refund_state(data)))
        if kind is ProviderObjectKind.DISPUTE:
            return ProviderObject(kind, ref, dispute=self._read(lambda: shapes.dispute_state(data)))
        return ProviderObject(kind, ref, payout=self._read(lambda: shapes.payout_summary(data)))

    def list_events_since(self, cursor: str | None) -> Iterable[ProviderEvent]:
        """Stripe lists newest first. With a cursor, pages are read backwards from it with
        ``ending_before`` (each page is the run just newer than the last) and each page is
        reversed, so events come oldest first. With none, every retained event is read and
        reversed."""
        if cursor is None:
            newest_first = list(self._pages("/v1/events", {}))
            return _oldest_first(newest_first)
        return self._events_after(_ref(cursor))

    def _events_after(self, cursor: str) -> Iterator[ProviderEvent]:
        before = cursor
        for _ in range(MAX_PAGES):
            page = self._call("get", "/v1/events", {"limit": PAGE_SIZE, "ending_before": before})
            data = j.items(page, "data")
            yield from _oldest_first(data)
            if not j.boolean(page, "has_more") or not data:
                return
            before = j.text(data[0], "id")
        raise ProviderError("a list from stripe did not end")

    def list_payouts(self, since: date) -> Iterable[PayoutSummary]:
        start = int(datetime.combine(since, time(0), UTC).timestamp())
        newest_first = list(self._pages("/v1/payouts", {"arrival_date": {"gte": start}}))
        return self._read(lambda: [shapes.payout_summary(p) for p in reversed(newest_first)])

    def list_payout_lines(self, payout_ref: str) -> Iterable[PayoutLine]:
        ref = _ref(payout_ref)
        rows = list(
            self._pages("/v1/balance_transactions", {"payout": ref, "expand": ["data.source"]})
        )
        return self._read(lambda: [shapes.payout_line(r, ref) for r in rows])

    def detach_payment_method(self, ref: str) -> None:
        path = f"/v1/payment_methods/{_ref(ref)}"
        try:
            self._api.request("post", f"{path}/detach")
        except ApiFailure as failure:
            if failure.kind is not FailureKind.INVALID_REQUEST:
                raise _plain(failure) from None
            # Already detached is not an error (the contract): Stripe refuses to detach a
            # method that has no customer, so look before deciding.
            method = self._call("get", path)
            if method.get("customer") is not None:
                raise ProviderError("stripe refused to detach the payment method") from None

    # --- reading answers -------------------------------------------------------------------

    @staticmethod
    def _read[T](build: Callable[[], T]) -> T:
        """Build a contract value from Stripe's JSON; a shape we did not expect, or a value
        the contract refuses (another currency, a negative amount), is ``ProviderError``."""
        try:
            return build()
        except (j.BadShape, InvalidInput):
            raise ProviderError("stripe's answer did not have the expected shape") from None


def _oldest_first(newest_first: list[j.Json]) -> list[ProviderEvent]:
    """Stripe lists events newest first; we hand them over oldest first."""
    return StripeProvider._read(lambda: [event_from_json(e) for e in reversed(newest_first)])


def _ref(ref: str) -> str:
    """A processor id placed in a path: letters, digits and underscores only, so it can
    never change the path or add a query."""
    if not ref or not ref.replace("_", "").isalnum() or not ref.isascii():
        raise InvalidInput("not a processor reference")
    return ref


def _https(url: str) -> str:
    if not url.startswith("https://"):
        raise j.BadShape("a checkout address that is not https")
    return url


def _charge_result(intent: j.Json) -> ChargeResult:
    state = shapes.payment_state(intent)
    status = j.text(intent, "status")
    if status == "succeeded":
        return ChargeResult(ChargeStatus.SUCCEEDED, state.payment_ref)
    if status == "processing":
        return ChargeResult(ChargeStatus.PROCESSING, state.payment_ref)
    if status in {"requires_action", "requires_confirmation"}:
        return ChargeResult(
            ChargeStatus.REQUIRES_ACTION,
            state.payment_ref,
            FailureCode.AUTHENTICATION_REQUIRED,
            state.processor_code,
        )
    return ChargeResult(
        ChargeStatus.FAILED,
        state.payment_ref,
        state.failure_code or FailureCode.OTHER,
        state.processor_code,
    )


def _charge_failure(failure: ApiFailure, idempotency_key: str) -> ChargeResult:
    """What a failed ``POST /v1/payment_intents`` means (module docstring)."""
    if failure.kind is FailureKind.CARD:
        intent = failure.payment_intent
        payment_ref = None if intent is None else j.opt_text(intent, "id")
        kinds = [] if intent is None else intent.get("payment_method_types") or []
        if kinds == ["us_bank_account"]:
            code = shapes.bank_failure(failure.decline_code or failure.code)
        else:
            code = shapes.card_failure(failure.code, failure.decline_code)
        raw = shapes.processor_code(failure.code, failure.decline_code)
        if code is FailureCode.AUTHENTICATION_REQUIRED:
            return ChargeResult(ChargeStatus.REQUIRES_ACTION, payment_ref, code, raw)
        return ChargeResult(ChargeStatus.FAILED, payment_ref, code, raw)
    if failure.kind in {
        FailureKind.CONNECTION,
        FailureKind.SERVER,
        FailureKind.IDEMPOTENCY,
        FailureKind.OTHER,
    }:
        raise OutcomeUnknown(idempotency_key, failure.kind.value) from None
    raise _plain(failure) from None
