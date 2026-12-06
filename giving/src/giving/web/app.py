# SPDX-License-Identifier: AGPL-3.0-or-later
"""The FastAPI app factory.

``create_app(services, settings)`` builds the app on services wired by
``ops.compose.build_services`` (the program's one composition root, shared with the command
line and the job runner). ``create_app_from_env(env)`` is the web process's entry point: it
reads the settings (``ops.settings.load_settings``, the one settings module), opens the
services with ``ops.compose.open_services`` (a pool sized for the read log,
``pool_size_for``: two connections per request handled at once, decision 15) and returns the
app (``python -m giving serve``, ``web.serve``, which runs it with no access log).

**Every error is one plain page** (``ERROR_PAGES``), the same words whoever asks, never the
error's message and never a stack trace:

* ``NotFound`` and every unknown address: 404 "not found". A church that does not exist, a
  record of another church or another giver, and a private page without a session of this
  church all give the same page (S3; contract "never reveal existence").
* ``PermissionDenied``: 403, except ``step_up_required``, which sends a church user to
  confirm a fresh authenticator code (S13).
* ``FormRefused`` 403, ``TooMany`` 429, ``SwitchedOff`` 503, ``Conflict`` 409,
  ``InvalidInput`` 400; anything else 500 (``web.middleware``).
"""

from __future__ import annotations

import io
import os
from collections.abc import AsyncIterator, Callable, Coroutine, Mapping
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any, Final, TextIO

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, Response
from starlette.exceptions import HTTPException
from starlette.routing import Route

from giving.core.clock import SystemClock
from giving.core.errors import (
    Conflict,
    InvalidInput,
    NotFound,
    PermissionDenied,
    SwitchedOff,
)
from giving.ops.compose import open_services
from giving.ops.settings import load_settings, open_mail_file
from giving.ops.trial import PracticeJobs
from giving.web import wording
from giving.web.context import TEMPLATES, Web, see_other
from giving.web.errors import FormRefused, TooMany
from giving.web.middleware import SafeEdges
from giving.web.routes import (
    alerts,
    church,
    claims,
    export,
    giving,
    hooks,
    manage,
    money,
    people,
    practice,
    settle,
    signin,
    site,
    stop,
)
from giving.web.serve import require_no_access_log, silence_access_log

if TYPE_CHECKING:
    from giving.ops.compose import Services
    from giving.ops.settings import Settings

STEP_UP: Final = "step_up_required"

ERROR_PAGES: Final[dict[int, tuple[str, str]]] = {
    400: (wording.BAD_REQUEST_TITLE, wording.BAD_REQUEST),
    403: (wording.NOT_ALLOWED_TITLE, wording.NOT_ALLOWED),
    404: (wording.NOT_FOUND_TITLE, wording.NOT_FOUND),
    405: (wording.NOT_FOUND_TITLE, wording.NOT_FOUND),
    409: (wording.CONFLICT_TITLE, wording.CONFLICT),
    413: (wording.BAD_REQUEST_TITLE, wording.BAD_REQUEST),
    429: (wording.TOO_MANY_TITLE, wording.TOO_MANY),
    500: (wording.BROKEN_TITLE, wording.BROKEN),
    503: (wording.SWITCHED_OFF_TITLE, wording.SWITCHED_OFF),
}
_FORM_REFUSED: Final = (wording.FORM_REFUSED_TITLE, wording.FORM_REFUSED)


def plain_page(status: int, words: tuple[str, str] | None = None) -> bytes:
    """A complete page that needs nothing from the request (no form, no cookie)."""
    title, text = words or ERROR_PAGES.get(status, ERROR_PAGES[500])
    styles = '<link rel="stylesheet" href="/static/site.css">'
    return (
        '<!doctype html>\n<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f'<title>{title}</title>{styles}</head><body><main id="main">'
        f"<h1>{title}</h1><p>{text}</p></main></body></html>\n"
    ).encode()


def _plain(status: int, words: tuple[str, str] | None = None) -> HTMLResponse:
    return HTMLResponse(plain_page(status, words), status_code=status)


def _step_up_target(request: Request) -> str | None:
    """Where a church user confirms a fresh code: the church's step-up page, coming back to
    the page asked for (a GET) or to the church's home (after a form)."""
    slug = request.path_params.get("slug")
    if not isinstance(slug, str):
        return None
    base = f"/c/{slug}/church"
    back = request.url.path if request.method == "GET" else base
    return f"{base}/step-up?next={back}"


Handler = Callable[[Request, Exception], Coroutine[Any, Any, Response]]


def _handlers() -> dict[int | type[Exception], Handler]:
    async def denied(request: Request, exc: Exception) -> Response:
        target = _step_up_target(request)
        if str(exc) == STEP_UP and target is not None:
            return see_other(target)
        return _plain(403)

    def by_status(status: int, words: tuple[str, str] | None = None) -> Handler:
        async def handle(request: Request, exc: Exception) -> Response:
            del request, exc
            return _plain(status, words)

        return handle

    async def http(request: Request, exc: Exception) -> Response:
        del request
        status = exc.status_code if isinstance(exc, HTTPException) else 500
        return _plain(status if status in ERROR_PAGES else 400)

    return {
        NotFound: by_status(404),
        PermissionDenied: denied,
        FormRefused: by_status(403, _FORM_REFUSED),
        TooMany: by_status(429),
        SwitchedOff: by_status(503),
        Conflict: by_status(409),
        InvalidInput: by_status(400),
        HTTPException: http,
        RequestValidationError: by_status(400),
    }


@asynccontextmanager
async def _start_up(app: FastAPI) -> AsyncIterator[None]:
    """Before the first connection: uvicorn's access log off, and refuse to run if any
    access logger would still write a request's address (``web.serve``, I2-D4). In practice
    mode the job runner and the pretend processor run in this process (``ops.trial``)."""
    silence_access_log()
    require_no_access_log()
    web: Web = app.state.web
    jobs = None
    if web.services.practice is not None:
        jobs = PracticeJobs(web.services, web.services.practice)
        jobs.start()
    try:
        yield
    finally:
        if jobs is not None:
            jobs.stop()


def create_app(services: Services, settings: Settings) -> FastAPI:
    """The app on ``services`` (module docstring). No documentation pages, no OpenAPI."""
    app = FastAPI(
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        exception_handlers=_handlers(),
        lifespan=_start_up,
    )
    app.state.web = Web.build(services, settings)
    for router in (site.router, hooks.router, giving.router, manage.router, signin.router,
                   church.router, money.router, people.router, alerts.router,
                   settle.router, export.router, practice.router, claims.router,
                   stop.router):  # fmt: skip
        app.include_router(router)
    app.add_middleware(SafeEdges, fallback=plain_page)
    return app


def route_table(app: FastAPI) -> list[tuple[str, str]]:
    """Every ``(method, path pattern)`` the app answers, read from its own routes (FastAPI
    keeps an included router as one entry: its routes are walked too). The route-enumerated
    tests (S3) read this, so a new route cannot be forgotten. ``HEAD`` is left out."""
    found: list[tuple[str, str]] = []
    pending: list[object] = list(app.routes)
    while pending:
        route = pending.pop(0)
        inner = getattr(route, "original_router", None)
        if inner is not None:
            pending.extend(inner.routes)
            continue
        if isinstance(route, Route):
            found.extend((m, route.path) for m in sorted(route.methods or ()) if m != "HEAD")
    return found


def create_app_from_env(env: Mapping[str, str]) -> FastAPI:
    """Settings from ``env``, the services (``open_services``), the app."""
    settings = load_settings(env)
    # The web process sends no email, except in practice mode, where the job runner runs in
    # it (ops.trial) and writes to the mail file like the command line's does.
    mail: TextIO = open_mail_file(settings.mail_file) if settings.trial else _Nowhere()
    services = open_services(
        settings,
        clock=SystemClock(),
        mail_stream=mail,
        web_workers=settings.web_threads,
        job_workers=settings.job_workers,
    )
    app = create_app(services, settings)
    app.state.mail = mail  # open for the life of the process
    return app


class _Nowhere(io.StringIO):
    """The web process sends no email (the job runner's delivery does, with its own console
    stream); its outbox only queues. Anything written here is dropped, never logged."""

    def write(self, text: str) -> int:
        return len(text)


def main() -> FastAPI:  # pragma: no cover - kept for a bare uvicorn; use ``giving serve``
    return create_app_from_env(os.environ)


__all__ = ["TEMPLATES", "create_app", "create_app_from_env", "plain_page", "route_table"]
