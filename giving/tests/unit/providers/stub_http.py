# SPDX-License-Identifier: AGPL-3.0-or-later
"""A stub of the stripe library's HTTP layer: the library's real request building, encoding
and error parsing run; only the network is replaced by scripted answers.

Each answer is matched to a request by method and path (``"post /v1/payment_intents"``); a
request with no scripted answer fails the test. Every request is recorded with its decoded
form or query parameters, so tests can check exactly what would have been sent.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import stripe

from giving.core.clock import FakeClock
from giving.providers.stripe_api import LibraryStripeApi
from giving.providers.stripe_provider import StripeProvider

TEST_KEY = "rk_test_FAKE001"
LIVE_KEY = "rk_live_FAKE001"
SECRET = "whsec_FAKE001"


@dataclass(frozen=True)
class Sent:
    method: str
    path: str
    params: dict[str, str]
    headers: dict[str, str]


class Disconnect(Exception):  # noqa: N818
    """Script this to make the stub raise the library's connection error."""


class StubHttp(stripe.HTTPClient):
    name = "giving-test-stub"

    def __init__(self) -> None:
        super().__init__()
        self.answers: dict[str, list[tuple[Any, int]]] = {}
        self.sent: list[Sent] = []

    def on(self, route: str, body: Any, status: int = 200) -> StubHttp:
        """Queue an answer for ``route`` (``"get /v1/..."``). ``body`` ``Disconnect`` makes
        the library raise ``APIConnectionError``; a ``str`` body is sent as is."""
        self.answers.setdefault(route, []).append((body, status))
        return self

    def request(
        self,
        method: str,
        url: str,
        headers: Mapping[str, str] | None,
        post_data: Any = None,
        *,
        _usage: list[str] | None = None,
    ) -> tuple[str, int, Mapping[str, str]]:
        parts = urlsplit(url)
        raw = parts.query if method == "get" else (post_data or "")
        self.sent.append(
            Sent(
                method,
                parts.path,
                dict(parse_qsl(raw, keep_blank_values=True)),
                dict(headers or {}),
            )
        )
        route = f"{method} {parts.path}"
        queue = self.answers.get(route)
        assert queue, f"no scripted answer for {route}"
        body, status = queue.pop(0)
        if body is Disconnect:
            raise stripe.APIConnectionError("stub: connection dropped", should_retry=False)
        text = body if isinstance(body, str) else json.dumps(body)
        return text, status, {"request-id": "req_FAKE"}

    def close(self) -> None:  # pragma: no cover - never closed in tests
        pass

    def last(self, route: str) -> Sent:
        method, path = route.split(" ", 1)
        matching = [s for s in self.sent if s.method == method and s.path == path]
        assert matching, f"nothing was sent to {route}"
        return matching[-1]


def make_provider(
    clock: FakeClock, *, key: str = TEST_KEY, secret: str | None = SECRET
) -> tuple[StripeProvider, StubHttp]:
    http = StubHttp()
    provider = StripeProvider(
        api_key=key,
        webhook_secret=secret,
        clock=clock,
        api=LibraryStripeApi.for_key(key, http_client=http),
    )
    return provider, http


def error(status: int, error_type: str, code: str | None = None, **more: Any) -> dict[str, Any]:
    """A Stripe error body."""
    body: dict[str, Any] = {"type": error_type, "message": "FAKE error message"}
    if code is not None:
        body["code"] = code
    body.update(more)
    return {"error": body}
