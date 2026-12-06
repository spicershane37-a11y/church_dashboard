# SPDX-License-Identifier: AGPL-3.0-or-later
"""The "Stop this change" link (CONFIRM N1, N2; migration 0012 ``stop_tokens``).

Every alert that announces a change to where the church's gifts go, to its contact address,
or to its officers (``contracts.email.STOP_LINK_ALERTS``) carries, for each recipient (every
officer, an officer removed in the last 30 days, and the church's contact address), a link
with a random token of its own, stored only as its keyed MAC:

* ``GET /c/<slug>/stop/<token>``: a page with one button, the same page for any token (a mail
  scanner that fetches the address stops nothing, and the page says nothing about the
  change or whether the token is good);
* ``POST`` the same address: ``ChurchAdmin.stop_by_link`` looks at the token **first** (its
  keyed MAC, one indexed look-up, the row's own MAC) and stops the change if the token is
  this church's, unused and its change still open, and tells everyone. A real token is never
  counted against any limit and never refused (CONFIRM-2 X4: before, made-up tokens filled
  the church's limit and every real link answered "too many tries"). Only a post that
  stopped nothing is counted, per network address and across every church (a separate
  budget); once either is full, such posts are answered "Please wait a little". Wrong, used
  and expired tokens get the same page and do the same work.

No sign-in is needed: the address's owner may not be an officer (the contact address), may
have been removed (a former officer), or may be locked out by the very change they stop.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

from giving.contracts.ratelimit import LimitPurpose
from giving.web import wording
from giving.web.context import (
    church_by_slug,
    church_tx,
    client_address,
    page,
    web_of,
    within_limits,
)
from giving.web.forms import Form, checked_form

router = APIRouter()
CheckedForm = Annotated[Form, Depends(checked_form)]


@router.get("/c/{slug}/stop/{token}")
def stop_page(request: Request, slug: str, token: str) -> Response:
    del token
    tenant = church_by_slug(web_of(request), slug)
    return page(
        request, "stop.html", title=wording.STOP_TITLE, church_name=tenant.display_name,
        words=wording.STOP_ASK, action=request.url.path,
    )  # fmt: skip


@router.post("/c/{slug}/stop/{token}")
def stop(request: Request, slug: str, token: str, form: CheckedForm) -> Response:
    del form
    web = web_of(request)
    tenant = church_by_slug(web, slug)
    with church_tx(request, slug) as church:
        stopped = web.services.church_admin.stop_by_link(church.conn, token, at=church.at)
    if not stopped:
        within_limits(
            web,
            tenant,
            (LimitPurpose.STOP_LINK_PER_ADDRESS, client_address(request)),
            (LimitPurpose.STOP_LINK_FAILED_ALL, "all"),
        )
    return page(
        request, "stop.html", title=wording.STOP_TITLE, church_name=tenant.display_name,
        words=wording.STOP_DONE, action=None,
    )  # fmt: skip
