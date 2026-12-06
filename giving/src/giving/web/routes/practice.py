# SPDX-License-Identifier: AGPL-3.0-or-later
"""The pretend processor's payment page, in practice mode only (``ops.trial``; fix B item 3).

``GET /practice/pay/<church>/<account>/<page>`` shows what the program asked the pretend
processor for (the amount and the line it shows, never a name) and three buttons: pay with a
pretend card, pay with a pretend bank account (each only if the page offers it), or leave.
``POST`` the same address does it: the pretend processor completes the page as Stripe's would,
its signed events go to the real webhook handling (``ops.trial.deliver_events``), and the
giver is sent to the program's own return page, exactly as from a real processor.

Outside practice mode, and for a page the pretend processor never made, every address here
answers "not found". No card or bank details are ever typed: there are none.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

from giving.checkout.service import CHECKOUT_SESSION_PLACEHOLDER
from giving.contracts.provider import MethodKind
from giving.core.errors import Conflict, InvalidInput, NotFound
from giving.core.ids import ProviderAccountId, TenantId, parse_id
from giving.ops.trial import PracticeProvider, deliver_events
from giving.web.context import page, see_other, web_of
from giving.web.forms import Form, checked_form

router = APIRouter()
CheckedForm = Annotated[Form, Depends(checked_form)]
PATH = "/practice/pay/{tenant_id}/{account_id}/{checkout_ref}"

_CHOICES = {"card": MethodKind.CARD, "bank": MethodKind.BANK}


def _provider(request: Request, tenant_id: str, account_id: str) -> PracticeProvider:
    registry = web_of(request).services.practice
    if registry is None:
        raise NotFound("practice mode is off")
    try:
        found = registry.find(
            TenantId(parse_id(tenant_id)), ProviderAccountId(parse_id(account_id))
        )
    except InvalidInput:
        raise NotFound("no such page") from None
    if found is None:
        raise NotFound("no such page")
    return found


@router.get(PATH)
def pay_page(request: Request, tenant_id: str, account_id: str, checkout_ref: str) -> Response:
    provider = _provider(request, tenant_id, account_id)
    asked = provider.checkout_request(checkout_ref)
    if asked is None:
        raise NotFound("no such page")
    return page(
        request,
        "practice_pay.html",
        title="Pretend payment page",
        action=request.url.path,
        amount=asked.amount_cents,
        description=asked.description,
        card=MethodKind.CARD in asked.method_kinds,
        bank=MethodKind.BANK in asked.method_kinds,
    )


@router.post(PATH)
def pay(
    request: Request, tenant_id: str, account_id: str, checkout_ref: str, form: CheckedForm
) -> Response:
    provider = _provider(request, tenant_id, account_id)
    asked = provider.checkout_request(checkout_ref)
    if asked is None:
        raise NotFound("no such page")
    choice = form.get("choice")
    if choice == "leave":
        return see_other(asked.cancel_url)
    kind = _CHOICES.get(choice)
    if kind is None or kind not in asked.method_kinds:
        raise InvalidInput("choose one of the buttons on the page")
    try:
        provider.complete_checkout(checkout_ref, method_kind=kind)
    except (Conflict, InvalidInput):
        raise Conflict("this pretend page was already used or has expired") from None
    deliver_events(web_of(request).services, provider)
    return see_other(asked.success_url.replace(CHECKOUT_SESSION_PLACEHOLDER, checkout_ref))
