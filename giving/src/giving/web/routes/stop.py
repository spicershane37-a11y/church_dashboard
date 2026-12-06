# SPDX-License-Identifier: AGPL-3.0-or-later
"""The "Stop this change" link (CONFIRM N1, N2; migration 0012 ``stop_tokens``).

Every alert that announces a change to where the church's gifts go, to its contact address,
or to its officers (``contracts.email.STOP_LINK_ALERTS``) carries, for each recipient (every
officer, an officer removed in the last 30 days, and the church's contact address), a link
with a random token of its own, stored only as its keyed MAC:

* ``GET /c/<slug>/stop/<token>``: a page with one button, the same page for any token (a mail
  scanner that fetches the address stops nothing, and the page says nothing about the
  change or whether the token is good);
* ``POST`` the same address: counted against the limits per network address and per church
  (committed first); then ``ChurchAdmin.stop_by_link`` cancels the change if the token is
  this church's, unused, and its change still open, and tells everyone. The answer is the
  same page whether the token was good, used, wrong or too late.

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
    within_limits(
        web,
        tenant,
        (LimitPurpose.STOP_LINK_PER_ADDRESS, client_address(request)),
        (LimitPurpose.STOP_LINK_PER_CHURCH, str(tenant.id)),
    )
    with church_tx(request, slug) as church:
        web.services.church_admin.stop_by_link(church.conn, token, at=church.at)
    return page(
        request, "stop.html", title=wording.STOP_TITLE, church_name=tenant.display_name,
        words=wording.STOP_DONE, action=None,
    )  # fmt: skip
