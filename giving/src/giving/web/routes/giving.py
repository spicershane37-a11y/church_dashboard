# SPDX-License-Identifier: AGPL-3.0-or-later
"""Giving: the give page, the review step, starting the processor's hosted page, and the
pages the processor sends the giver back to (PLAN 4.1 to 4.3).

* ``GET /c/<slug>/give``: amount, fund (from the church's list, no free text), once or
  repeating, bank (shown first) or card, the optional and unticked "cover the fee" box, name
  and email.
* ``POST .../give/review``: everything checked on the server; the exact extra for covering
  the fee, and for a repeating gift the exact permission wording
  (``CheckoutService.authorization_text``), shown before anything is written. The page posts
  back the SHA-256 of that wording, and ``start`` refuses if its own differs (review F5).
* ``POST .../give/edit``: the give page again, filled in, to change something.
* ``POST .../give/start``: the rate limits (``CHECKOUT_PER_ADDRESS`` for the church and
  ``CHECKOUT_PER_ADDRESS_ALL_CHURCHES``), then ``CheckoutApi.start``, which opens its own
  transactions; the redirect to the processor's page is sent only after it returns. Card and
  bank details are typed on the processor's page, never ours.
* ``GET .../give/return/<reference>``: ``RETURN_PAGE_PER_ADDRESS`` first, then
  ``complete_from_return`` (its own transactions, no transaction open while the processor is
  asked: R5). Thanks only for ``COMPLETED``. The page shows no amount: anyone holding the
  address may open it.
* ``GET .../give/cancelled/<reference>``: nothing was taken; the hourly sweep closes the gift.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

from giving.checkout.service import REVIEW_AGAIN
from giving.contracts.authz import PrincipalKind
from giving.contracts.checkout import GiftRequest, ReturnOutcome
from giving.contracts.ledger import Cadence, FundStatus
from giving.contracts.provider import MethodKind, ProviderError
from giving.contracts.ratelimit import LimitPurpose
from giving.core.errors import Conflict, InvalidInput
from giving.core.ids import FundId, parse_id
from giving.web import wording
from giving.web.context import (
    Church,
    church_by_slug,
    church_tx,
    client_address,
    page,
    see_other,
    text_sha256,
    web_of,
    within_limits,
)
from giving.web.forms import Form, checked_form
from giving.web.money import parse_amount

router = APIRouter()
CheckedForm = Annotated[Form, Depends(checked_form)]
FIELDS = ("fund", "amount", "frequency", "start", "method", "cover_fee", "name", "email")


@dataclass(frozen=True, slots=True)
class Review:
    """What the review page shows and posts back."""

    request: GiftRequest
    fund_name: str
    fee_cents: int
    text: str | None


def _give_page(
    request: Request, church: Church, values: dict[str, str], problem: str | None = None
) -> Response:
    services = web_of(request).services
    settings = services.tenancy.require_giving_enabled(church.conn)
    funds = [f for f in services.ledger.list_funds(church.conn) if f.status is FundStatus.ACTIVE]
    frequencies = (["once"] if settings.features.one_time else []) + (
        [c.value for c in Cadence if c in settings.features.cadences]
        if settings.features.recurring
        else []
    )
    return page(
        request,
        "give.html",
        title="Give",
        church_name=church.tenant.display_name,
        base=church.base,
        funds=funds,
        frequencies=[(f, wording.GIFT_FREQUENCY[f]) for f in frequencies],
        methods=[(m.value, wording.METHOD_KIND[m.value]) for m in settings.features.method_kinds()],
        cover_fee=settings.features.cover_fee,
        limits=settings.limits,
        today=church.today(settings.time_zone).isoformat(),
        values=values,
        problem=problem,
        status_code=200 if problem is None else 400,
    )


@router.get("/c/{slug}/give")
def give(request: Request, slug: str) -> Response:
    with church_tx(request, slug) as church:
        return _give_page(request, church, {})


def _values(form: Form) -> dict[str, str]:
    return {name: form.get(name) for name in FIELDS}


def gift_request(values: dict[str, str], today: date, shown: bytes | None = None) -> GiftRequest:
    """The ``GiftRequest`` a filled-in give page asks for, or ``InvalidInput``."""
    try:
        fund_id = FundId(parse_id(values["fund"]))
        method = MethodKind(values["method"])
    except (ValueError, InvalidInput) as exc:
        raise InvalidInput("Please choose a fund and a way to pay.") from exc
    frequency = values["frequency"]
    cadence: Cadence | None = None
    start: date | None = None
    if frequency != "once":
        try:
            cadence = Cadence(frequency)
            start = date.fromisoformat(values["start"]) if values["start"] else today
        except ValueError as exc:
            raise InvalidInput("Please choose how often and a first date.") from exc
    return GiftRequest(
        fund_id=fund_id,
        amount_cents=parse_amount(values["amount"]),
        email=values["email"],
        name=values["name"],
        cover_fee=values["cover_fee"] == "yes",
        method_kind=method,
        cadence=cadence,
        start_date=start,
        shown_text_sha256=shown,
    )


def _review(request: Request, church: Church, values: dict[str, str]) -> Review:
    services = web_of(request).services
    settings = services.tenancy.require_giving_enabled(church.conn)
    asked = gift_request(values, church.today(settings.time_zone))
    fund = next((f for f in services.ledger.list_funds(church.conn) if f.id == asked.fund_id), None)
    if fund is None or fund.status is not FundStatus.ACTIVE:
        raise InvalidInput("Please choose a fund from the list.")
    if not settings.limits.allows(asked.amount_cents):
        raise InvalidInput(
            "Please give an amount between the smallest and largest the church allows."
        )
    fee = 0
    if asked.cover_fee and asked.method_kind is not None:
        fee = services.checkout.cover_fee_offer(church.conn, asked.amount_cents, asked.method_kind)
    text = services.checkout.authorization_text(church.conn, asked, at=church.at)
    return Review(request=asked, fund_name=fund.name, fee_cents=fee, text=text)


def _review_page(
    request: Request, church: Church, values: dict[str, str], problem: str | None = None
) -> Response:
    try:
        review = _review(request, church, values)
    except InvalidInput as exc:
        return _give_page(request, church, values, str(exc))
    shown = "" if review.text is None else text_sha256(review.text)
    return page(
        request,
        "give_review.html",
        title="Check your gift",
        church_name=church.tenant.display_name,
        base=church.base,
        review=review,
        total=review.request.amount_cents + review.fee_cents,
        frequency=wording.GIFT_FREQUENCY[values["frequency"]],
        method=wording.METHOD_KIND[values["method"]],
        values=values,
        shown=shown,
        problem=problem,
    )


@router.post("/c/{slug}/give/review")
def review(request: Request, slug: str, form: CheckedForm) -> Response:
    with church_tx(request, slug) as church:
        return _review_page(request, church, _values(form))


@router.post("/c/{slug}/give/edit")
def edit(request: Request, slug: str, form: CheckedForm) -> Response:
    with church_tx(request, slug) as church:
        return _give_page(request, church, _values(form))


@router.post("/c/{slug}/give/start")
def start(request: Request, slug: str, form: CheckedForm) -> Response:
    web = web_of(request)
    tenant = church_by_slug(web, slug)
    values = _values(form)
    address = client_address(request)
    within_limits(
        web,
        tenant,
        (LimitPurpose.CHECKOUT_PER_ADDRESS, address),
        (LimitPurpose.CHECKOUT_PER_ADDRESS_ALL_CHURCHES, address),
    )
    try:
        shown = bytes.fromhex(form.get("shown")) if form.get("shown") else None
    except ValueError:
        shown = None
    try:
        with church_tx(request, slug) as church:
            settings = web.services.tenancy.get_settings(church.conn)
            asked = gift_request(values, church.today(settings.time_zone), shown)
            # R3 F6: a gift is confirmed as the giver's at once only when they gave signed
            # in, under their own address; otherwise the address's owner is asked.
            signed_in = church.principal
            if signed_in is not None and signed_in.kind is PrincipalKind.GIVER:
                asked = replace(asked, signed_in_giver=signed_in.giver_id)
        if asked.signed_in_giver is None:
            # CONFIRM N5: a gift nobody signed in for sends its receipt to the address it was
            # given under; a few a day per address, so receipts cannot flood someone's inbox.
            within_limits(
                web, tenant, (LimitPurpose.UNCONFIRMED_GIFT_PER_EMAIL, asked.email.lower())
            )
        redirect = web.services.checkout.start(tenant.id, asked, at=web.now())
    except Conflict:
        with church_tx(request, slug) as church:
            return _review_page(request, church, values, REVIEW_AGAIN)
    except InvalidInput as exc:
        with church_tx(request, slug) as church:
            return _give_page(request, church, values, str(exc))
    except ProviderError:
        with church_tx(request, slug) as church:
            return _review_page(request, church, values, wording.PROCESSOR_UNREACHABLE)
    return see_other(redirect.url)


@router.get("/c/{slug}/give/return/{reference}")
def returned(request: Request, slug: str, reference: str) -> Response:
    web = web_of(request)
    tenant = church_by_slug(web, slug)
    within_limits(web, tenant, (LimitPurpose.RETURN_PAGE_PER_ADDRESS, client_address(request)))
    outcome = web.services.checkout.complete_from_return(
        tenant.id,
        reference=reference,
        checkout_ref=request.query_params.get("session_id"),
        at=web.now(),
    )
    titles = {
        ReturnOutcome.COMPLETED: "Thank you",
        ReturnOutcome.NOT_FINISHED: "Not finished yet",
        ReturnOutcome.NOTHING_TO_DO: "Nothing to show",
    }
    return page(
        request,
        "give_returned.html",
        title=titles[outcome],
        church_name=tenant.display_name,
        base=f"/c/{tenant.slug}",
        outcome=outcome.value,
    )


@router.get("/c/{slug}/give/cancelled/{reference}")
def cancelled(request: Request, slug: str, reference: str) -> Response:
    del reference  # nothing is done here: the hourly sweep asks the processor and closes it
    tenant = church_by_slug(web_of(request), slug)
    return page(
        request,
        "give_cancelled.html",
        title="Your gift was not made",
        church_name=tenant.display_name,
        base=f"/c/{tenant.slug}",
    )
