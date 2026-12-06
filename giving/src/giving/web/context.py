# SPDX-License-Identifier: AGPL-3.0-or-later
"""What every route shares: the wired services, the church named by the address, the
request's one church transaction and its principal, cookies, rate limits and pages.

**The church comes from the address only** (``/c/<slug>/...``), resolved in a ``service_tx``
through ``TenancyApi.tenant_by_slug``. An unknown slug is ``NotFound``, the same plain page
as anything else not found. The church id is never read from a form or a query string
(package-contracts I1: "never put a church id from a form into a query"). Every page then
works in that church's ``tenant_tx``, so row security shows it nothing of another church.

**The principal** comes from the session cookie through ``AuthApi.principal_for``, inside
the church's own transaction: a cookie of another church (or none) gives no principal. The
cookie is ``HttpOnly; Secure; SameSite=Lax; Path=/c/<slug>`` (decision 25).

**Rate limits** (``LimitPurpose``) are counted in transactions of their own, committed
before the work they guard, so a refused request still counts.
"""

from __future__ import annotations

import hashlib
import ipaddress
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape

from giving.checkout.wording import AGREE_BUTTON, DRAFT_LINE, format_date
from giving.contracts.auth import SESSION_COOKIE, SESSION_COOKIE_PATH
from giving.contracts.ratelimit import RATE_LIMITS, LimitPurpose, LimitScope, address_key
from giving.core.clock import local_date
from giving.core.errors import NotFound
from giving.db import service_tx, tenant_tx
from giving.ops.trial import PRACTICE_LINE
from giving.web import plain
from giving.web.errors import TooMany
from giving.web.forms import CSRF_COOKIE, csrf_for, new_csrf_cookie
from giving.web.money import money

if TYPE_CHECKING:
    from giving.contracts.auth import NewSession
    from giving.contracts.authz import Principal
    from giving.contracts.tenancy import TenantRecord
    from giving.db.pool import Conn
    from giving.ops.compose import Services
    from giving.ops.settings import Settings

TEMPLATES: Final = Path(__file__).parent / "templates"
UNKNOWN_ADDRESS: Final = "unknown-address"
"""The rate-limit bucket for a client whose address is not an IP address (all such clients
share it, which limits them more, never less)."""


def _environment(*, practice: bool = False) -> Environment:
    env = Environment(
        loader=FileSystemLoader(TEMPLATES),
        autoescape=select_autoescape(["html"], default=True),
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters["money"] = money
    env.filters["day"] = format_date
    # R4 finding 26: every code a person sees goes through the one plain-words table.
    env.filters["plain"] = plain.plain
    env.filters["action"] = plain.action
    env.filters["subject"] = plain.subject
    env.filters["percent"] = plain.percent
    for name, enum in plain.CODE_FILTERS.items():
        env.filters[name] = plain.code_filter(enum)
    env.globals["draft_line"] = DRAFT_LINE
    env.globals["agree_button"] = AGREE_BUTTON  # the permission text names it exactly
    # Practice mode (ops.trial; fix B item 3): on every page, above everything else.
    env.globals["practice_line"] = PRACTICE_LINE if practice else ""
    return env


@dataclass(frozen=True, slots=True)
class Web:
    """The app's state: ``app.state.web``."""

    services: Services
    settings: Settings
    templates: Environment

    @classmethod
    def build(cls, services: Services, settings: Settings) -> Web:
        return cls(
            services=services,
            settings=settings,
            templates=_environment(practice=settings.trial),
        )

    def now(self) -> datetime:
        return self.services.clock.now()


def web_of(request: Request) -> Web:
    web: Web = request.app.state.web
    return web


# --- Pages -----------------------------------------------------------------------------------


def _csrf_cookie(request: Request) -> str:
    """The browser's anti-forgery cookie, or a new one (a request renders one page)."""
    return request.cookies.get(CSRF_COOKIE) or new_csrf_cookie()


def page(
    request: Request,
    template: str,
    *,
    title: str,
    status_code: int = 200,
    **context: Any,
) -> HTMLResponse:
    """Render ``template`` with the anti-forgery field every form carries."""
    web = web_of(request)
    cookie = _csrf_cookie(request)
    body = web.templates.get_template(template).render(
        title=title, csrf=csrf_for(web.services.vault, cookie), **context
    )
    response = HTMLResponse(body, status_code=status_code)
    if request.cookies.get(CSRF_COOKIE) != cookie:
        response.set_cookie(
            CSRF_COOKIE, cookie, path="/", httponly=True, secure=True, samesite="strict"
        )
    return response


def see_other(url: str) -> RedirectResponse:
    """After a form: go to ``url`` with GET (303)."""
    return RedirectResponse(url, status_code=303)


# --- The church and its transaction ----------------------------------------------------------


def church_by_slug(web: Web, slug: str) -> TenantRecord:
    """The church the address names, or ``NotFound``."""
    with service_tx(web.services.pool) as conn:
        tenant = web.services.tenancy.tenant_by_slug(conn, slug)
    if tenant is None:
        raise NotFound("no such church")
    return tenant


@dataclass(frozen=True, slots=True)
class Church:
    """One request's church transaction."""

    tenant: TenantRecord
    conn: Conn
    principal: Principal | None
    at: datetime

    @property
    def base(self) -> str:
        """The church's pages: ``/c/<slug>``."""
        return SESSION_COOKIE_PATH.format(slug=self.tenant.slug)

    def today(self, zone: str) -> date:
        return local_date(self.at, zone)


@contextmanager
def church_tx(request: Request, slug: str) -> Iterator[Church]:
    """The church's ``tenant_tx`` and the principal of the request's session cookie. The
    principal is found in a short transaction of its own, which commits whatever the
    request then does: a session, user or role row that failed its check is recorded and
    alerted even when the request is then refused (fix-integrity item 2)."""
    web = web_of(request)
    tenant = church_by_slug(web, slug)
    at = web.now()
    token = request.cookies.get(SESSION_COOKIE)
    principal = None
    if token:
        with tenant_tx(web.services.pool, tenant.id) as conn:
            principal = web.services.auth.principal_for(conn, tenant.id, token, at=at)
    with tenant_tx(web.services.pool, tenant.id) as conn:
        yield Church(tenant=tenant, conn=conn, principal=principal, at=at)


def session_token(request: Request) -> str | None:
    return request.cookies.get(SESSION_COOKIE) or None


def set_session(
    response: Response, church: TenantRecord, session: NewSession, at: datetime
) -> None:
    """Put a new session in the browser (decision 25: ``Path=/c/<slug>``)."""
    response.set_cookie(
        SESSION_COOKIE,
        session.token,
        max_age=max(0, int((session.expires_at - at).total_seconds())),
        path=SESSION_COOKIE_PATH.format(slug=church.slug),
        httponly=True,
        secure=True,
        samesite="lax",
    )


def clear_session(response: Response, church: TenantRecord) -> None:
    response.delete_cookie(
        SESSION_COOKIE,
        path=SESSION_COOKIE_PATH.format(slug=church.slug),
        httponly=True,
        secure=True,
        samesite="lax",
    )


# --- Rate limits -----------------------------------------------------------------------------


def client_address(request: Request) -> str:
    """The client's address as a per-address limit counts it (IPv6 by its /64)."""
    host = request.client.host if request.client is not None else ""
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return UNKNOWN_ADDRESS
    return address_key(host)


def within_limits(web: Web, tenant: TenantRecord | None, *counts: tuple[LimitPurpose, str]) -> None:
    """Count one hit for each ``(purpose, value)`` (every one, so no count depends on another
    being full), each scope in a transaction of its own that commits, and raise ``TooMany``
    if any is over its limit. ``tenant`` is the church of the church-scope limits."""
    at = web.now()
    allowed = True
    services = web.services
    church = [c for c in counts if RATE_LIMITS[c[0]].scope is LimitScope.CHURCH]
    every = [c for c in counts if RATE_LIMITS[c[0]].scope is LimitScope.GLOBAL]
    if church:
        if tenant is None:
            raise NotFound("no such church")
        with tenant_tx(services.pool, tenant.id) as conn:
            for purpose, value in church:
                allowed &= services.limiter.hit(conn, purpose, value, now=at, vault=services.vault)
    if every:
        with service_tx(services.pool) as conn:
            for purpose, value in every:
                allowed &= services.limiter.hit(conn, purpose, value, now=at, vault=services.vault)
    if not allowed:
        raise TooMany("a rate limit is full")


def limits_allow(web: Web, tenant: TenantRecord, *counts: tuple[LimitPurpose, str]) -> bool:
    """Whether one more hit of each ``(purpose, value)`` would be within its limit, counting
    nothing (``RateLimiter.allows``), each scope in a short transaction of its own. For a
    limit that counts only some requests, known after the work (``routes.hooks``)."""
    at = web.now()
    services = web.services
    allowed = True
    with tenant_tx(services.pool, tenant.id) as conn:
        for purpose, value in counts:
            if RATE_LIMITS[purpose].scope is LimitScope.CHURCH:
                allowed &= services.limiter.allows(
                    conn, purpose, value, now=at, vault=services.vault
                )
    with service_tx(services.pool) as conn:
        for purpose, value in counts:
            if RATE_LIMITS[purpose].scope is LimitScope.GLOBAL:
                allowed &= services.limiter.allows(
                    conn, purpose, value, now=at, vault=services.vault
                )
    return allowed


def text_sha256(text: str) -> str:
    """The hex SHA-256 of exactly the text a page showed (posted back by the next form)."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
