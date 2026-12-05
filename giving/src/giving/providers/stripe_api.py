# SPDX-License-Identifier: AGPL-3.0-or-later
"""The one place that calls the ``stripe`` library (pinned in ``requirements.txt``).

``StripeApi`` is the narrow surface ``StripeProvider`` and the capability probe use: one
request, JSON in, JSON out, and every library error turned into an ``ApiFailure`` whose
``kind`` says what is known about the outcome. Nothing of the library's error message
travels on (it can quote a masked key or a giver's details): ``ApiFailure`` keeps only the
HTTP status, Stripe's codes, and the PaymentIntent a card error names.

``LibraryStripeApi`` is the real one: a ``stripe.StripeClient`` per church key, with the
library's own retries **off** (``max_network_retries=0``), because a retried charge with no
answer is decided by our resolver (decision D32), not by a library loop that sleeps, and with
the API version **pinned** (``API_VERSION``, review P04-18), so a library upgrade cannot
silently change the shapes we read. Tests build it with a stub ``stripe.HTTPClient`` so the
library's real request encoding and error parsing run, without a network.

**The library's own logs (decision 30, review P04-5).** The library writes whole response
bodies (which can hold a giver's name and email) to the ``stripe`` logger at DEBUG and INFO,
whatever our settings. ``quiet_stripe_logs`` fixes that logger at WARNING with
``propagate=False`` and refuses to start if ``STRIPE_LOG`` asks the library to print bodies
to the console; it runs whenever a client is made and when the factory is built.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Mapping
from enum import StrEnum
from typing import Any, Final, Literal, Protocol, cast

import stripe

from giving.core.errors import ConfigError
from giving.providers import _json as j

type Method = Literal["get", "post", "delete"]

DEFAULT_TIMEOUT_SECONDS: Final = 30

# VERIFY-WITH-STRIPE: 10 - every shape we read is that of this version (library 17.1.0).
API_VERSION: Final = "2026-11-18.endive"
"""The Stripe API version every request names (``Stripe-Version``), review P04-18."""

STRIPE_LOGGER: Final = "stripe"


def quiet_stripe_logs() -> None:
    """Fix the library's logger at WARNING, not passed on to ours, and refuse the library's
    console logging (module docstring). Safe to call any number of times."""
    # VERIFY-WITH-STRIPE: 22 - the library logs bodies only at DEBUG/INFO on this logger,
    # or prints them when STRIPE_LOG (read at import) or stripe.log is "debug"/"info".
    if os.environ.get("STRIPE_LOG") or stripe.log is not None:
        raise ConfigError("STRIPE_LOG must not be set: the library would print giver details")
    logger = logging.getLogger(STRIPE_LOGGER)
    logger.setLevel(logging.WARNING)
    logger.propagate = False


class FailureKind(StrEnum):
    CONNECTION = "connection"  # no answer: the request may or may not have arrived
    RATE_LIMITED = "rate_limited"  # 429: refused before it ran
    CARD = "card"  # 402: the card (or bank) was declined; a PaymentIntent may exist
    INVALID_REQUEST = "invalid_request"  # 400 / 404: refused before anything happened
    IDEMPOTENCY = "idempotency"  # 409 or idempotency_error: same key, in flight or different
    AUTHENTICATION = "authentication"  # 401: the key is wrong or revoked
    PERMISSION = "permission"  # 403: the key may not do this
    SERVER = "server"  # 5xx or an unreadable answer: the outcome is not known
    OTHER = "other"


class ApiFailure(Exception):  # noqa: N818 - "raise ApiFailure" reads plainly
    """A Stripe call failed. Carries codes only, never the library's message."""

    def __init__(
        self,
        kind: FailureKind,
        *,
        status: int | None = None,
        code: str | None = None,
        decline_code: str | None = None,
        error_type: str | None = None,
        payment_intent: j.Json | None = None,
        account_in_message: str | None = None,
        permission_missing: bool = False,
    ) -> None:
        super().__init__(f"stripe call failed: {kind.value} (status {status}, code {code})")
        self.kind = kind
        self.status = status
        self.code = code
        self.decline_code = decline_code
        self.error_type = error_type
        self.payment_intent = payment_intent
        self.account_in_message = account_in_message
        self.permission_missing = permission_missing


_ACCOUNT_IN_MESSAGE: Final = re.compile(r"\bacct_[0-9A-Za-z]{1,64}\b")
# VERIFY-WITH-STRIPE: 2 - a restricted key's refusal says "does not have the required
# permissions" and names the permission ("Having the 'rak_...' permission would allow ...").
_PERMISSION_MISSING: Final = re.compile(
    r"does not have the required permissions|having the 'rak_[a-z_]+' permission", re.IGNORECASE
)


def permission_missing(message: object) -> bool:
    """Whether a Stripe error message states that the key lacks a permission (decision 29).
    Only this yes or no is kept from the message."""
    return isinstance(message, str) and _PERMISSION_MISSING.search(message) is not None


def account_in_message(message: object) -> str | None:
    """The account id a Stripe error message names, if it names exactly one. Only this id
    is kept from a message (the capability probe needs it); the rest is dropped."""
    if not isinstance(message, str):
        return None
    found = set(_ACCOUNT_IN_MESSAGE.findall(message))
    return found.pop() if len(found) == 1 else None


class StripeApi(Protocol):
    def request(
        self,
        method: Method,
        path: str,
        params: Mapping[str, object] | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> j.Json:
        """One API call. Returns the decoded JSON object or raises ``ApiFailure``."""
        ...


def _error_fields(exc: stripe.StripeError) -> dict[str, Any]:
    body = exc.json_body if isinstance(exc.json_body, Mapping) else {}
    error = body.get("error")
    if not isinstance(error, Mapping):
        return {}
    intent = error.get("payment_intent")

    def text(key: str) -> str | None:
        value = error.get(key)
        return value if isinstance(value, str) else None

    return {
        "code": text("code"),
        "decline_code": text("decline_code"),
        "error_type": text("type"),
        "payment_intent": intent if isinstance(intent, Mapping) else None,
        "account_in_message": account_in_message(error.get("message")),
        "permission_missing": permission_missing(error.get("message")),
    }


def failure_from(exc: stripe.StripeError) -> ApiFailure:
    """Classify a library error (``LibraryStripeApi`` and the tests use it)."""
    fields = _error_fields(exc)
    status = exc.http_status if isinstance(exc.http_status, int) else None
    kind: FailureKind
    if isinstance(exc, stripe.APIConnectionError):
        kind = FailureKind.CONNECTION
    elif isinstance(exc, stripe.RateLimitError):
        kind = FailureKind.RATE_LIMITED
    elif isinstance(exc, stripe.CardError):
        kind = FailureKind.CARD
    elif isinstance(exc, stripe.IdempotencyError) or status == 409:
        kind = FailureKind.IDEMPOTENCY
    elif isinstance(exc, stripe.InvalidRequestError):
        kind = FailureKind.INVALID_REQUEST
    elif isinstance(exc, stripe.AuthenticationError):
        kind = FailureKind.AUTHENTICATION
    elif isinstance(exc, stripe.PermissionError):
        kind = FailureKind.PERMISSION
    elif isinstance(exc, stripe.APIError):
        kind = FailureKind.SERVER
    else:
        kind = FailureKind.OTHER
    return ApiFailure(kind, status=status, **fields)


class LibraryStripeApi:
    """``StripeApi`` over the pinned ``stripe`` library."""

    __slots__ = ("_client",)

    def __init__(self, client: stripe.StripeClient) -> None:
        self._client = client

    @classmethod
    def for_key(
        cls, api_key: str, *, http_client: stripe.HTTPClient | None = None
    ) -> LibraryStripeApi:
        """The production client for one church's key. ``http_client`` is the library's
        requests-based client with a timeout unless a test passes its stub."""
        quiet_stripe_logs()
        transport = http_client or stripe.RequestsClient(timeout=DEFAULT_TIMEOUT_SECONDS)
        return cls(
            stripe.StripeClient(
                api_key,
                http_client=transport,
                max_network_retries=0,
                stripe_version=API_VERSION,
            )
        )

    def __repr__(self) -> str:
        return "LibraryStripeApi(<key hidden>)"

    def request(
        self,
        method: Method,
        path: str,
        params: Mapping[str, object] | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> j.Json:
        options: dict[str, object] = dict(params or {})
        if idempotency_key is not None:
            options["idempotency_key"] = idempotency_key
        try:
            response = self._client.raw_request(method, path, **options)
        except stripe.StripeError as exc:
            # ``from None``: the library's message (which can quote a masked key or a
            # giver's details) does not travel on in the traceback.
            raise failure_from(exc) from None
        data = cast("object", getattr(response, "data", None))
        try:
            return j.obj(data, "response")
        except j.BadShape:
            raise ApiFailure(FailureKind.SERVER, status=200, code="unreadable_answer") from None
