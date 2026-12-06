# SPDX-License-Identifier: AGPL-3.0-or-later
"""The one outer layer every request passes through (plain ASGI, outermost of the app).

1. **Request id.** A random id per request, sent back as ``X-Request-Id`` and written in the
   request's log line, so a person can quote it without anyone needing their details.
2. **Body size.** A body larger than ``MAX_BODY_BYTES`` (``MAX_HOOK_BODY_BYTES`` on the
   processor's webhook address) is refused with 413 before the app reads it all.
3. **Security headers on every response**, error pages included (``SECURITY_HEADERS``): a
   strict Content-Security-Policy (our own stylesheet only, no script at all, no third-party
   source, no framing, forms only to ourselves), HSTS, ``X-Frame-Options: DENY``,
   ``Referrer-Policy: no-referrer`` (a sign-in link's token never leaves in a referrer),
   ``nosniff``, and ``Cache-Control: no-store`` on every answer but the stylesheet itself
   (``GET``/``HEAD`` of ``/static/site.css`` answered 200), so no private page, and no
   error page, is kept by a browser or a proxy (I2-D5: every answer under ``/static/``,
   error pages included, used to be marked shared-cacheable).
4. **Safe failure.** Any error the app did not turn into a page becomes the plain 500 page:
   no stack trace, no error message (a database error can quote a value). The log line names
   only the error's type and the request id.
5. **One log line per request**: method, the route's *pattern* (``/c/{slug}/sign-in/...``,
   never the address itself, which can carry a sign-in token or an id), status, time taken
   and request id. Never a query string, a header, a cookie, a body or a client address.
"""

from __future__ import annotations

import logging
import secrets
import time
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any, Final

from giving.web.errors import TooLarge

log = logging.getLogger("giving.web")

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

MAX_BODY_BYTES: Final = 64 * 1024
MAX_HOOK_BODY_BYTES: Final = 256 * 1024
HOOK_PREFIX: Final = "/hooks/"
CACHED_PATHS: Final = frozenset({"/static/site.css"})
"""The only addresses whose successful answer may be kept (the stylesheet)."""

CONTENT_SECURITY_POLICY: Final = (
    "default-src 'none'; style-src 'self'; img-src 'self'; form-action 'self';"
    " frame-ancestors 'none'; base-uri 'none'"
)
SECURITY_HEADERS: Final[tuple[tuple[str, str], ...]] = (
    ("content-security-policy", CONTENT_SECURITY_POLICY),
    ("strict-transport-security", "max-age=63072000; includeSubDomains"),
    ("x-frame-options", "DENY"),
    ("x-content-type-options", "nosniff"),
    ("referrer-policy", "no-referrer"),
    ("cross-origin-opener-policy", "same-origin"),
    ("cross-origin-resource-policy", "same-origin"),
    ("permissions-policy", "camera=(), microphone=(), geolocation=(), payment=()"),
)
NO_STORE: Final = ("cache-control", "no-store")
STATIC_CACHE: Final = ("cache-control", "public, max-age=3600")
_REPLACED: Final = frozenset({name for name, _ in SECURITY_HEADERS} | {"cache-control"})


def _cacheable(method: str, path: str, status: int) -> bool:
    return status == 200 and method in {"GET", "HEAD"} and path in CACHED_PATHS


def _headers(
    cacheable: bool, given: list[tuple[bytes, bytes]], request_id: str
) -> list[tuple[bytes, bytes]]:
    kept = [(k, v) for k, v in given if k.decode("latin-1").lower() not in _REPLACED]
    cache = STATIC_CACHE if cacheable else NO_STORE
    ours = [*SECURITY_HEADERS, cache, ("x-request-id", request_id)]
    return kept + [(k.encode("latin-1"), v.encode("latin-1")) for k, v in ours]


class SafeEdges:
    """The outer layer (module docstring). ``fallback`` renders the plain 500 page (and the
    413 page) as ``(status, html)`` without touching the request."""

    def __init__(self, app: ASGIApp, fallback: Callable[[int], bytes]) -> None:
        self.app = app
        self.fallback = fallback

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":  # lifespan: nothing to guard
            await self.app(scope, receive, send)
            return
        request_id = secrets.token_hex(8)
        path: str = scope.get("path", "")
        method: str = scope.get("method", "")
        limit = MAX_HOOK_BODY_BYTES if path.startswith(HOOK_PREFIX) else MAX_BODY_BYTES
        started = time.monotonic()
        sent_start = False
        status = 500
        received = 0

        async def counted() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise TooLarge("the request body is too large")
            return message

        async def guarded(message: Message) -> None:
            nonlocal sent_start, status
            if message["type"] == "http.response.start":
                sent_start = True
                status = int(message["status"])
                message["headers"] = _headers(
                    _cacheable(method, path, status), list(message.get("headers", [])), request_id
                )
            await send(message)

        declared = _declared_length(scope)
        try:
            if declared is not None and declared > limit:
                raise TooLarge("the request body is too large")
            await self.app(scope, counted, guarded)
        except TooLarge:
            status = await self._plain(413, send, sent_start, request_id)
        except Exception as exc:  # noqa: BLE001 - the one place every unexpected error ends
            log.error("request %s failed: %s", request_id, type(exc).__name__)
            status = await self._plain(500, send, sent_start, request_id)
        route = scope.get("route")
        pattern = getattr(route, "path", "<unmatched>")
        log.info(
            "%s %s %d %dms id=%s",
            scope.get("method", "?"),
            pattern,
            status,
            int((time.monotonic() - started) * 1000),
            request_id,
        )

    async def _plain(self, status: int, send: Send, sent_start: bool, request_id: str) -> int:
        if sent_start:  # the page had begun: nothing more can be said safely
            return status
        body = self.fallback(status)
        headers = [(b"content-type", b"text/html; charset=utf-8")]
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": _headers(False, headers, request_id),
            }
        )
        await send({"type": "http.response.body", "body": body})
        return status


def _declared_length(scope: Scope) -> int | None:
    for name, value in scope.get("headers", []):
        if name.lower() == b"content-length":
            try:
                return int(value)
            except ValueError:
                return None
    return None
