# SPDX-License-Identifier: AGPL-3.0-or-later
"""Signing in (decision D16, S11 to S13; decisions 20 to 22, 25).

**Asking for a link** (``POST /c/<slug>/sign-in``, givers; ``POST .../church/sign-in``,
church users): first ``AuthService.link_allowed_across_churches`` in a ``service_tx`` that
commits (review auth L5), then ``request_link`` in the church's transaction, which counts its
own limits and queues the request the same way whether or not the address is known. The page
says the same words either way.

**Using a link.** The email's link opens ``GET .../sign-in/<giver|user>/<token>``, which shows
a button and **uses nothing** (a mail scanner opening it changes nothing; review auth L8). The
button posts the token in the form body (``POST .../sign-in/<kind>``), after
``SIGN_IN_ATTEMPT_PER_ADDRESS`` is counted in its own transaction (contract-gaps 42). The
token is in the address only on the first GET; the log names the route's pattern, never the
address, and ``Referrer-Policy: no-referrer`` keeps it from leaving (review auth L6).

**Church users** then confirm an authenticator code on ``.../church/code`` (and set one up
first with ``.../church/enrol``). Every accepted code replaces the session token, so the
cookie is always set from what ``confirm_totp`` returns; a wrong code is committed so that it
counts toward the five-code lock (decision 21). **Step-up** (``.../church/step-up``) is the
same with ``step_up=True`` and returns to the page that asked for it.
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Final
from urllib.parse import parse_qs, urlsplit

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

from giving.contracts.ratelimit import LimitPurpose
from giving.contracts.states import SubjectKind
from giving.core.errors import Conflict, InvalidInput, NotFound
from giving.db import service_tx
from giving.web import qr, wording
from giving.web.context import (
    Church,
    church_by_slug,
    church_tx,
    clear_session,
    client_address,
    page,
    see_other,
    session_token,
    set_session,
    web_of,
    within_limits,
)
from giving.web.forms import Form, checked_form

router = APIRouter()
CheckedForm = Annotated[Form, Depends(checked_form)]
KINDS: Final = {"giver": SubjectKind.GIVER, "user": SubjectKind.USER}


def _kind(raw: str) -> SubjectKind:
    found = KINDS.get(raw)
    if found is None:
        raise NotFound("no such sign-in")
    return found


def _ask_page(request: Request, church: Church, kind: SubjectKind, **extra: Any) -> Response:
    action = "/church/sign-in" if kind is SubjectKind.USER else "/sign-in"
    return page(
        request,
        "sign_in.html",
        title="Church sign-in" if kind is SubjectKind.USER else "Sign in to Manage My Giving",
        church_name=church.tenant.display_name,
        action=church.base + action,
        **extra,
    )


@router.get("/c/{slug}/sign-in")
def ask_giver(request: Request, slug: str) -> Response:
    with church_tx(request, slug) as church:
        return _ask_page(request, church, SubjectKind.GIVER)


@router.get("/c/{slug}/church/sign-in")
def ask_user(request: Request, slug: str) -> Response:
    with church_tx(request, slug) as church:
        return _ask_page(request, church, SubjectKind.USER)


def _send_link(request: Request, slug: str, form: Form, kind: SubjectKind) -> Response:
    web = web_of(request)
    services = web.services
    church_by_slug(web, slug)  # an unknown church is "not found" before anything is counted
    email = form.get("email")
    try:
        with service_tx(services.pool) as conn:
            allowed = services.auth.link_allowed_across_churches(
                conn, email=email, vault=services.vault, at=web.now()
            )
    except InvalidInput:
        with church_tx(request, slug) as church:
            return _ask_page(
                request, church, kind, problem="Please type your email address.", status_code=400
            )
    with church_tx(request, slug) as church:
        if allowed:
            services.auth.request_link(
                church.conn,
                email=email,
                kind=kind,
                client_address=client_address(request),
                vault=services.vault,
                at=church.at,
            )
        return _ask_page(request, church, kind, notice=wording.LINK_SENT)


@router.post("/c/{slug}/sign-in")
def send_giver_link(request: Request, slug: str, form: CheckedForm) -> Response:
    return _send_link(request, slug, form, SubjectKind.GIVER)


@router.post("/c/{slug}/church/sign-in")
def send_user_link(request: Request, slug: str, form: CheckedForm) -> Response:
    return _send_link(request, slug, form, SubjectKind.USER)


@router.get("/c/{slug}/sign-in/{kind}/{token}")
def open_link(request: Request, slug: str, kind: str, token: str) -> Response:
    """Shows a button; uses nothing (module docstring)."""
    found = _kind(kind)
    with church_tx(request, slug) as church:
        return page(
            request,
            "sign_in_link.html",
            title="Sign in",
            church_name=church.tenant.display_name,
            action=f"{church.base}/sign-in/{found.value}",
            token=token,
        )


@router.post("/c/{slug}/sign-in/{kind}")
def use_link(request: Request, slug: str, kind: str, form: CheckedForm) -> Response:
    found = _kind(kind)
    web = web_of(request)
    tenant = church_by_slug(web, slug)
    within_limits(web, tenant, (LimitPurpose.SIGN_IN_ATTEMPT_PER_ADDRESS, client_address(request)))
    with church_tx(request, slug) as church:
        try:
            session = web.services.auth.redeem_link(
                church.conn,
                token=form.get("token"),
                expect=found,
                at=church.at,
                previous_token=session_token(request),
            )
        except NotFound as refused:
            # Raised after the transaction commits: a link row that failed its check is
            # still recorded and alerted (fix-integrity item 2); nothing else was written.
            problem: NotFound | None = refused
        else:
            problem = None
            target = "/manage" if found is SubjectKind.GIVER else "/church/code"
            response = see_other(church.base + target)
            set_session(response, church.tenant, session, church.at)
    if problem is not None:
        raise problem
    return response


# --- Authenticator codes ---------------------------------------------------------------------


def _code_page(
    request: Request, church: Church, *, step_up: bool, after: str = "", **extra: Any
) -> Response:
    return page(
        request,
        "code.html",
        title="Confirm it is you" if step_up else "Your authenticator code",
        church_name=church.tenant.display_name,
        base=church.base,
        action=church.base + ("/church/step-up" if step_up else "/church/code"),
        after=after,
        step_up=step_up,
        **extra,
    )


@router.get("/c/{slug}/church/code")
def code(request: Request, slug: str) -> Response:
    with church_tx(request, slug) as church:
        return _code_page(request, church, step_up=False)


@router.post("/c/{slug}/church/enrol")
def enrol(request: Request, slug: str, form: CheckedForm) -> Response:
    del form
    web = web_of(request)
    token = session_token(request) or ""
    with church_tx(request, slug) as church:
        try:
            uri = web.services.auth.enrol_totp(
                church.conn, token, vault=web.services.vault, at=church.at
            )
        except Conflict:
            return _code_page(
                request, church, step_up=False, notice="Your authenticator is already set up."
            )
        return _code_page(
            request,
            church,
            step_up=False,
            enrol_uri=uri,
            enrol_key=_key_of(uri),
            enrol_qr=qr.drawing(uri),
        )


def _key_of(uri: str) -> str:
    """The key inside the ``otpauth://`` address, in groups of four, for typing by hand."""
    secret = parse_qs(urlsplit(uri).query).get("secret", [""])[0]
    return " ".join(secret[i : i + 4] for i in range(0, len(secret), 4))


def _confirm(request: Request, slug: str, form: Form, *, step_up: bool) -> Response:
    web = web_of(request)
    token = session_token(request) or ""
    with church_tx(request, slug) as church:
        after = _safe_next(church, form.get("next"))
        made = web.services.auth.confirm_totp(
            church.conn, token, form.get("code"), vault=web.services.vault, at=church.at,
            step_up=step_up,
        )  # fmt: skip
        if made is None:  # committed: the wrong code counts (decision 21)
            return _code_page(
                request,
                church,
                step_up=step_up,
                after=after,
                problem=wording.CODE_REFUSED,
                status_code=400,
            )
        response = see_other(after)
        set_session(response, church.tenant, made, church.at)
        return response


_NEXT_TAIL = re.compile(r"(?:/[A-Za-z0-9_-]+)+")
"""What may follow the church's home in a ``next``: plain path segments only. No dot (so no
``.`` or ``..`` segment), no percent sign (so no encoded variant of either, or of a slash or
backslash), no backslash, no empty segment, no query, no control character (I2-D6)."""


def _safe_next(church: Church, asked: str) -> str:
    """Only a page of this church's own screens; anything else goes to its home. The tail is
    matched whole against plain segments (``_NEXT_TAIL``), so a ``..`` that would climb to
    another church's address, in any spelling, is refused rather than normalised."""
    home = church.base + "/church"
    if asked.startswith(home + "/") and _NEXT_TAIL.fullmatch(asked[len(home) :]):
        return asked
    return home


@router.post("/c/{slug}/church/code")
def confirm_code(request: Request, slug: str, form: CheckedForm) -> Response:
    return _confirm(request, slug, form, step_up=False)


@router.get("/c/{slug}/church/step-up")
def step_up_page(request: Request, slug: str) -> Response:
    with church_tx(request, slug) as church:
        after = _safe_next(church, request.query_params.get("next", ""))
        return _code_page(request, church, step_up=True, after=after, notice=wording.STEP_UP_NEEDED)


@router.post("/c/{slug}/church/step-up")
def confirm_step_up(request: Request, slug: str, form: CheckedForm) -> Response:
    return _confirm(request, slug, form, step_up=True)


@router.post("/c/{slug}/sign-out")
def sign_out(request: Request, slug: str, form: CheckedForm) -> Response:
    del form
    web = web_of(request)
    with church_tx(request, slug) as church:
        token = session_token(request)
        if token is not None:
            web.services.auth.sign_out(church.conn, token, at=church.at)
        response = see_other(church.base + "/give")
        clear_session(response, church.tenant)
        return response
