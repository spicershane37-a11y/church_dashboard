# SPDX-License-Identifier: AGPL-3.0-or-later
"""The processor's webhook address: ``POST /hooks/<church id>/<account id>``
(``contracts.webhooks.WEBHOOK_PATH``).

* The body is read **raw** (signatures are checked on the exact bytes) and capped
  (``middleware.MAX_HOOK_BODY_BYTES``). It is never stored or logged.
* There is no session, no cookie and no form token: the processor's signature, checked by the
  webhooks package before anything is opened or audited (decision 32), authenticates it.
* Ids that are not ids, an unknown church and an unknown account answer 404; a refused post
  answers 400; both with the **same body** (``REFUSED``), so neither tells an outsider
  whether a church or account exists.
* **Rate limits** (decision 32): ``WEBHOOK_PER_ADDRESS`` (every church) and
  ``WEBHOOK_PER_CHURCH`` (keyed by the account id in the address, so a flood at one church
  cannot exhaust another's) are counted before the post is verified. ``RateLimiter`` can only
  count, not look, so every post counts, signed or not: stricter than the contract's "unsigned
  posts only". The processor retries a 429, and the hourly catch-up fetches anything missed
  (hand-back note, shared problem).
"""

from __future__ import annotations

from typing import Final

from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse
from starlette.concurrency import run_in_threadpool

from giving.contracts.ratelimit import LimitPurpose
from giving.core.errors import InvalidInput
from giving.core.ids import ProviderAccountId, TenantId, parse_id
from giving.db import service_tx
from giving.web.context import Web, client_address, web_of, within_limits
from giving.web.errors import TooMany

router = APIRouter()

REFUSED: Final = "refused"
_BODIES: Final = {200: "ok", 503: "try later", 429: "too many"}


def _answer(status: int) -> PlainTextResponse:
    return PlainTextResponse(_BODIES.get(status, REFUSED), status_code=status)


def _receive(
    web: Web, raw_tenant: str, raw_account: str, body: bytes, headers: dict[str, str], address: str
) -> int:
    try:
        tenant_id = TenantId(parse_id(raw_tenant))
        account_id = ProviderAccountId(parse_id(raw_account))
    except InvalidInput:
        return 404
    with service_tx(web.services.pool) as conn:
        tenant = web.services.tenancy.tenant_by_id(conn, tenant_id)
    if tenant is None:
        return 404
    try:
        within_limits(
            web,
            tenant,
            (LimitPurpose.WEBHOOK_PER_ADDRESS, address),
            (LimitPurpose.WEBHOOK_PER_CHURCH, str(account_id)),
        )
    except TooMany:
        return 429
    return web.services.webhooks.receive(tenant_id, account_id, body, headers).status_code


@router.post("/hooks/{tenant_id}/{account_id}")
async def webhook(request: Request, tenant_id: str, account_id: str) -> PlainTextResponse:
    body = await request.body()
    headers = {name.lower(): value for name, value in request.headers.items()}
    status = await run_in_threadpool(
        _receive, web_of(request), tenant_id, account_id, body, headers, client_address(request)
    )
    return _answer(status)
