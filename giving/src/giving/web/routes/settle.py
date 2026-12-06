# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settling a gift whose outcome was never confirmed (``.../church/settle``;
build-notes/screens.md item 2; ``scheduler.settle``).

The list shows each waiting item's kind, the day it started, how many checks were made and
whether a person was asked for: never the giver, the amount or the fund. Behind
``SETTLE_UNKNOWN`` (officers, fresh code), decided by ``Guard.check`` (a refusal is logged).

"Ask the processor now" is the only action: there is no field for an outcome. It is counted
first (``SETTLE_CHECK_PER_USER``, committed), then ``Scheduler.settle`` reads the item in a
short transaction, asks the processor with none open (R5), and records exactly what it said
in a new one, written to the record with the outcome. The page then says, in plain words,
what happened.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import APIRouter, Request
from fastapi.responses import Response

from giving.contracts.authz import Action, ResourceKind
from giving.contracts.ratelimit import LimitPurpose
from giving.core.errors import InvalidInput, NotFound
from giving.core.ids import AttemptId, GiftId, parse_id
from giving.web import wording
from giving.web.context import Church, church_tx, page, web_of, within_limits
from giving.web.routes.officer import CheckedForm, user

if TYPE_CHECKING:
    from giving.contracts.authz import Principal
    from giving.db.pool import Conn

router = APIRouter()


def _check(request: Request, church: Church, ref: str | None = None) -> None:
    services = web_of(request).services
    services.guard.check(
        church.conn, user(church), Action.SETTLE_UNKNOWN, ResourceKind.GIFT,
        services.tenancy.get_policy(church.conn), at=church.at, ref=ref,
    )  # fmt: skip


def _list(request: Request, church: Church, *, notice: str | None = None) -> Response:
    services = web_of(request).services
    items = services.scheduler.settle_items(church.conn)
    return page(
        request, "church_settle.html", title="Gifts waiting on a person",
        church_name=church.tenant.display_name, base=church.base,
        items=[
            {
                "attempt_id": str(item.attempt_id),
                "kind": wording.SETTLE_KIND[item.kind.value],
                "started": item.started_at.date(),
                "checks": item.check_count,
                "needs_person": item.needs_person,
            }
            for item in items
        ],
        notice=notice,
    )  # fmt: skip


@router.get("/c/{slug}/church/settle")
def settle_list(request: Request, slug: str) -> Response:
    with church_tx(request, slug) as church:
        _check(request, church)
        return _list(request, church)


@router.post("/c/{slug}/church/settle/{attempt}")
def settle_one(request: Request, slug: str, attempt: str, form: CheckedForm) -> Response:
    del form
    web = web_of(request)
    services = web.services
    try:
        attempt_id = AttemptId(parse_id(attempt))
    except InvalidInput:
        raise NotFound("no such item") from None
    with church_tx(request, slug) as church:
        actor: Principal = user(church)
        _check(request, church)
        tenant = church.tenant
    within_limits(web, tenant, (LimitPurpose.SETTLE_CHECK_PER_USER, str(actor.user_id)))

    def check(conn: Conn, gift_id: GiftId) -> None:
        services.guard.check(
            conn, actor, Action.SETTLE_UNKNOWN, ResourceKind.GIFT,
            services.tenancy.get_policy(conn), at=web.now(), ref=str(gift_id),
        )  # fmt: skip

    outcome = services.scheduler.settle(
        tenant.id, attempt_id, actor=actor, check=check, audit=services.audit
    )
    with church_tx(request, slug) as church:
        return _list(request, church, notice=wording.SETTLE_OUTCOME[outcome.value])
