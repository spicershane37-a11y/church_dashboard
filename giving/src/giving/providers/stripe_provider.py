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
400 / 404 / 401 / 403   ``ProviderError``            ``ProviderError``; a ``fetch_*`` of
                                                     an object Stripe does not have (404)
                                                     or cannot be read: ``ObjectGone``
429 rate limited        ``ProviderUnavailable``      ``ProviderUnavailable``
no answer (timeout,     ``OutcomeUnknown``           ``ProviderUnavailable``
connection lost)
409 / idempotency       ``OutcomeUnknown``           ``ProviderError``
5xx or unreadable       ``OutcomeUnknown``           ``ProviderError``
200 for another amount  ``OutcomeUnknown``
or attempt
=====================  ===========================  =====================================

The events list with a cursor Stripe no longer keeps raises ``CursorExpired``.

Every payment carries ``metadata[giving_reference]`` (the gift) and
``metadata[giving_attempt]`` (the attempt), so it can be found after the idempotency window
(``find_payment_for_attempt``). No name or email is ever sent to Stripe or read back.
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from datetime import UTC, date, datetime, time
from typing import Final

from giving.contracts.provider import (
    Capabilities,
    ChargeResult,
    ChargeStatus,
    CheckoutMode,
    CheckoutRedirect,
    CheckoutRequest,
    CheckoutResult,
    CursorExpired,
    FailureCode,
    KeyKind,
    LookupResult,
    MethodKind,
    ObjectGone,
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
from giving.providers.events import event_from_listed_json, parse_event_body
from giving.providers.keys import refuse_live
from giving.providers.probe import probe_stripe_key
from giving.providers.stripe_api import ApiFailure, FailureKind, Method, StripeApi

PAGE_SIZE: Final = 100
MAX_PAGES: Final = 1000
"""A list that has not ended after this many pages is treated as an error (a loop guard)."""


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


_WRITABLE: Final = re.compile(
    r"/v1/(checkout/sessions|payment_intents|customers|payment_methods/[A-Za-z0-9_]+/detach"
    r"|payment_intents/[A-Za-z0-9_]+/cancel)"
)
"""Every path ``StripeProvider`` may send anything but a GET to (``_send``)."""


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

    __slots__ = ("_api", "_clock", "_key_kind", "_livemode", "_probed_account", "_webhook_secret")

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
        # Defence in depth (decision D12; fix B item 2): the accounts API and the factory
        # refuse these too. No live key in this version (ADR 0041), so every account is test.
        refuse_live(live=key_is_live(api_key))
        self._key_kind = classify_key(api_key)
        if self._key_kind is not KeyKind.RESTRICTED:
            raise InvalidInput("StripeProvider takes only a restricted key (rk_)")
        self._webhook_secret = webhook_secret
        self._clock = clock
        self._livemode = False
        self._api = api
        self._probed_account: str | None = None

    def __repr__(self) -> str:
        return "StripeProvider(mode=test, key=<hidden>, webhook_secret=<hidden>)"

    # --- helpers ---------------------------------------------------------------------------

    def _send(
        self,
        method: Method,
        path: str,
        params: Mapping[str, object] | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> j.Json:
        """The one door to Stripe: anything but a read may go only to the few paths that
        start a gift or remove a saved method (review P04-19). A refund, payout, transfer or
        bank-account path is refused here before it is sent, whatever the key could do."""
        if method != "get" and not _WRITABLE.fullmatch(path):
            raise ProviderError("this provider never changes anything at that path")
        return self._api.request(method, path, params, idempotency_key=idempotency_key)

    def _call(
        self,
        method: Method,
        path: str,
        params: Mapping[str, object] | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> j.Json:
        try:
            return self._send(method, path, params, idempotency_key=idempotency_key)
        except ApiFailure as failure:
            raise _plain(failure) from None

    def _fetch[T](
        self, path: str, read: Callable[[j.Json], T], params: Mapping[str, object] | None = None
    ) -> T:
        """Read one object: one Stripe does not have (404), or one we can never read, is
        ``ObjectGone`` (asking again gives the same); anything else as ``_call``."""
        try:
            data = self._send("get", path, params)
        except ApiFailure as failure:
            if failure.kind is FailureKind.INVALID_REQUEST and failure.status == 404:
                raise ObjectGone("stripe has no such object") from None
            raise _plain(failure) from None
        try:
            return read(data)
        except (j.BadShape, InvalidInput):
            raise ObjectGone("stripe's object does not have a shape we can read") from None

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
        result = probe_stripe_key(self._api, key_kind=self._key_kind, livemode=self._livemode)
        self._probed_account = result.account_ref
        return result.capabilities

    def create_customer(self, *, reference: str, idempotency_key: str) -> str:
        """A customer carrying our reference only (no name, no email); the same key and
        reference within Stripe's idempotency window return the same customer."""
        # VERIFY-WITH-STRIPE: 14 - a customer made first, before any page, keyed by the giver.
        made = self._call(
            "post",
            "/v1/customers",
            {"metadata": {shapes.REFERENCE_KEY: reference}},
            idempotency_key=idempotency_key,
        )
        return self._read(lambda: j.text(made, "id"))

    def create_checkout(self, req: CheckoutRequest, *, idempotency_key: str) -> CheckoutRedirect:
        """Every parameter comes from ``req`` alone, so the identical call within the
        idempotency window is the identical request and gets the same page (review P04-13):
        with no ``expires_at``, none is sent and Stripe's default applies. The success URL is
        passed as given (P05's ``HttpsReturnUrls`` adds ``{CHECKOUT_SESSION_ID}``). A bank
        account may be linked by instant verification only (decision 33)."""
        # VERIFY-WITH-STRIPE: 15 - these payment-mode parameters; the same key returns the
        # same session; {CHECKOUT_SESSION_ID} in the success URL is filled in by Stripe.
        params: dict[str, object] = {
            "mode": req.mode.value,
            "payment_method_types": [shapes.STRIPE_METHOD_TYPES[k] for k in req.method_kinds],
            "client_reference_id": req.reference,
            "metadata": _metadata(req.reference, req.attempt_reference),
            "success_url": req.success_url,
            "cancel_url": req.cancel_url,
        }
        if req.expires_at is not None:
            params["expires_at"] = int(req.expires_at.timestamp())
        if MethodKind.BANK in req.method_kinds:
            # VERIFY-WITH-STRIPE: 16 - "instant" leaves no account awaiting micro-deposits.
            params["payment_method_options"] = {
                "us_bank_account": {"verification_method": "instant"}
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
            # VERIFY-WITH-STRIPE: 14 - set-up mode needs the customer first and no currency.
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
        return self._fetch(
            f"/v1/checkout/sessions/{_ref(ref)}",
            shapes.checkout_result,
            {"expand": list(_CHECKOUT_EXPAND)},
        )

    def charge_saved(self, req: SavedChargeRequest, *, idempotency_key: str) -> ChargeResult:
        """A 200 is checked against the request: another amount, attempt or gift means we
        cannot tell what happened (``OutcomeUnknown``, review P04-12)."""
        # VERIFY-WITH-STRIPE: 9 - confirm=true, off_session=true and the mandate answer 200
        # succeeded/processing or 402 naming the payment; the 200 carries amount and metadata.
        # VERIFY-WITH-STRIPE: 5 - our key replaces the library's; a replay with the same key
        # and parameters returns the first answer (a 402 too); other parameters give 400
        # idempotency_error; a concurrent one 409.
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
            intent = self._send(
                "post", "/v1/payment_intents", params, idempotency_key=idempotency_key
            )
        except ApiFailure as failure:
            return _charge_failure(failure, idempotency_key)
        try:
            state = shapes.payment_state(intent)
            result = _charge_result(intent, state)
        except (j.BadShape, InvalidInput):
            # Stripe answered 200 but we cannot read it: the charge may well exist.
            raise OutcomeUnknown(idempotency_key, "unreadable answer") from None
        if (state.amount_cents, state.reference, state.attempt_reference) != (
            req.amount_cents,
            req.reference,
            req.attempt_reference,
        ):
            raise OutcomeUnknown(idempotency_key, "the answer is not for the charge we asked")
        return result

    def fetch_payment(self, ref: str) -> PaymentState:
        return self._fetch(
            f"/v1/payment_intents/{_ref(ref)}",
            shapes.payment_state,
            {"expand": list(_PAYMENT_EXPAND)},
        )

    def cancel_payment(self, ref: str) -> PaymentState:
        """``POST /v1/payment_intents/{id}/cancel``. Stripe refuses (400) to cancel a
        PaymentIntent that succeeded, is processing or is already canceled: the intent is then
        read back and returned as it is (the contract). Anything else is ``ProviderError``:
        whether it was canceled is not known."""
        # VERIFY-WITH-STRIPE: 26 - the restricted key's PaymentIntents write permission allows
        # cancel; a failed (requires_payment_method) or requires_action intent can be
        # canceled and then never succeeds; a succeeded, processing or canceled one answers
        # 400 payment_intent_unexpected_state.
        # VERIFY-WITH-STRIPE: 27 - the same holds for the PaymentIntent of a completed
        # Checkout Session; if Stripe refuses it (another 400), the intent is read back as it
        # is and its attempt stays held.
        path = f"/v1/payment_intents/{_ref(ref)}/cancel"
        try:
            intent = self._send(
                "post", path, {"expand": list(_PAYMENT_EXPAND)}, idempotency_key=f"cancel-{ref}"
            )
        except ApiFailure as failure:
            if failure.kind is not FailureKind.INVALID_REQUEST or failure.status == 404:
                raise _plain(failure) from None
            return self.fetch_payment(ref)
        return self._read(lambda: shapes.payment_state(intent))

    def find_payment_for_attempt(
        self, attempt_reference: str, *, customer_ref: str | None, created_after: datetime
    ) -> PaymentLookup:
        """With the customer known, the complete (strongly consistent) list of the
        customer's payments since ``created_after`` is read and filtered. Without it,
        Stripe's search is used, which can lag new objects by about a minute (the caller's
        replay window covers that, decision D32). ``created_after`` is used exactly: the
        caller already took ``LOOKUP_SLACK`` off it, and no tighter bound is applied (review
        P04-10). Any error (a malformed id included, P04-14), more than one match, a match
        that reads back for another attempt, or a malformed answer is ``cannot_tell``."""
        # VERIFY-WITH-STRIPE: 4 - the customer's list is complete and consistent; search by
        # metadata works for our ids and may lag new objects (longer in an outage).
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
            payment = self.fetch_payment(j.text(found[0], "id"))
            if payment.attempt_reference != attempt_reference:
                return PaymentLookup(LookupResult.CANNOT_TELL)
            return PaymentLookup(LookupResult.FOUND, payment)
        except (ProviderError, InvalidInput):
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
        """``ObjectGone`` when Stripe has no such method; ``verified`` and ``usable`` from the
        method's own state (``stripe_shapes.payment_method_state``)."""
        return self._fetch(
            f"{_OBJECT_PATHS[ProviderObjectKind.PAYMENT_METHOD]}{_ref(ref)}",
            shapes.payment_method_state,
        )

    def fetch_event_object(self, event: ProviderEvent) -> ProviderObject:
        kind, ref = event.object_kind, event.object_ref
        if kind is ProviderObjectKind.CHECKOUT:
            return ProviderObject(kind, ref, checkout=self.fetch_checkout(ref))
        if kind is ProviderObjectKind.PAYMENT:
            return ProviderObject(kind, ref, payment=self.fetch_payment(ref))
        if kind is ProviderObjectKind.PAYMENT_METHOD:
            return ProviderObject(kind, ref, payment_method=self.fetch_payment_method(ref))
        if kind is ProviderObjectKind.OTHER:
            return ProviderObject(kind, ref)
        path = f"{_OBJECT_PATHS[kind]}{_ref(ref)}"
        if kind is ProviderObjectKind.REFUND:
            return ProviderObject(kind, ref, refund=self._fetch(path, shapes.refund_state))
        if kind is ProviderObjectKind.DISPUTE:
            return ProviderObject(kind, ref, dispute=self._fetch(path, shapes.dispute_state))
        return ProviderObject(kind, ref, payout=self._fetch(path, shapes.payout_summary))

    def list_events_since(self, cursor: str | None) -> Iterable[ProviderEvent]:
        """Stripe lists newest first. With a cursor, pages are read backwards from it with
        ``ending_before`` (each page is the run just newer than the last) and each page is
        reversed, so events come oldest first. With none, every retained event is read and
        reversed. The first page is read at once, so a cursor Stripe no longer keeps raises
        ``CursorExpired`` from this call (review P04-11). An event we cannot read is
        ``other`` and never fails its page (decision 31)."""
        # VERIFY-WITH-STRIPE: 3 - newest first; ending_before gives the page just newer;
        # events kept 30 days; an unknown or expired cursor is a 400/404 invalid request.
        if cursor is None:
            newest_first = list(self._pages("/v1/events", {}))
            return _oldest_first(newest_first)
        before = _ref(cursor)
        try:
            page = self._send("get", "/v1/events", {"limit": PAGE_SIZE, "ending_before": before})
        except ApiFailure as failure:
            if failure.kind is FailureKind.INVALID_REQUEST:
                raise CursorExpired("stripe no longer keeps the catch-up cursor") from None
            raise _plain(failure) from None
        data = self._read(lambda: j.items(page, "data"))
        first = _oldest_first(data)
        if not self._read(lambda: j.boolean(page, "has_more")) or not data:
            return first
        return itertools.chain(first, self._events_after(self._read(lambda: j.text(data[0], "id"))))

    def _events_after(self, before: str) -> Iterator[ProviderEvent]:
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
        # VERIFY-WITH-STRIPE: 19 - detaching a method with no customer is a 400 and the
        # method then reads customer null; an unknown method is a 404 (ProviderError here).
        path = f"/v1/payment_methods/{_ref(ref)}"
        try:
            self._send("post", f"{path}/detach")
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


def probed_account_ref(provider: StripeProvider) -> str | None:
    """The account id the last ``probe_capabilities`` found, for
    ``provider_accounts.account_ref`` (contract-gaps 72); ``None`` if none."""
    return provider._probed_account


def _oldest_first(newest_first: list[j.Json]) -> list[ProviderEvent]:
    """Stripe lists events newest first; we hand them over oldest first. An event we
    cannot read is ``other`` (``event_from_listed_json``)."""
    return StripeProvider._read(lambda: [event_from_listed_json(e) for e in reversed(newest_first)])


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


def _charge_result(intent: j.Json, state: PaymentState) -> ChargeResult:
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
    # VERIFY-WITH-STRIPE: 8 - a 5xx, a 409 and a dropped connection may each have charged;
    # 429, 400, 401, 403 and 404 never did.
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
