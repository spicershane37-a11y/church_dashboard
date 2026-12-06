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
  cannot exhaust another's) limit **unsigned** posts only. Each is looked at first, counting
  nothing (``RateLimiter.allows``): a full one answers 429 before anything is opened or
  verified, so a flood costs no key opening. Then the post is verified; only a post that was
  not correctly signed (400, or 404 for an account that is not the church's) is counted, in
  transactions of its own that commit. A correctly signed post never counts, so the
  processor's own retries cannot fill the limit; while a flood keeps a limit full, its signed
  posts are answered 429 too, and the processor retries them and the hourly catch-up fetches
  anything missed (join note item 8).
"""

from __future__ import annotations

from contextlib import suppress
from typing import Final

from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse
from starlette.concurrency import run_in_threadpool

from giving.contracts.ratelimit import LimitPurpose
from giving.core.errors import InvalidInput
from giving.core.ids import ProviderAccountId, TenantId, parse_id
from giving.db import service_tx
from giving.web.context import Web, client_address, limits_allow, web_of, within_limits
from giving.web.errors import TooMany

router = APIRouter()

REFUSED: Final = "refused"
_BODIES: Final = {200: "ok", 503: "try later", 429: "too many"}
SIGNATURE_HEADERS: Final = frozenset({"stripe-signature"})
"""Header names that carry a processor signature: a post with one of them twice is refused
before it is read (review R2 F11: the copies used to be merged, the last one winning)."""
_NOT_SIGNED: Final = frozenset({400, 404})
"""Answers of ``WebhookApi.receive`` to a post that was not correctly signed for that church
and account: only these count against the limits."""


def _answer(status: int) -> PlainTextResponse:
    return PlainTextResponse(_BODIES.get(status, REFUSED), status_code=status)


def _receive(
    web: Web,
    raw_tenant: str,
    raw_account: str,
    body: bytes,
    headers: dict[str, str] | None,
    address: str,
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
    limits = (
        (LimitPurpose.WEBHOOK_PER_ADDRESS, address),
        (LimitPurpose.WEBHOOK_PER_CHURCH, str(account_id)),
    )
    if not limits_allow(web, tenant, *limits):
        return 429
    if headers is None:  # a signature header sent twice: not a signed post (fix A item 9)
        status = 400
    else:
        status = web.services.webhooks.receive(tenant_id, account_id, body, headers).status_code
    if status in _NOT_SIGNED:
        # This post is answered already; once full, the next one is refused by the look.
        with suppress(TooMany):
            within_limits(web, tenant, *limits)
    return status


@router.post("/hooks/{tenant_id}/{account_id}")
async def webhook(request: Request, tenant_id: str, account_id: str) -> PlainTextResponse:
    body = await request.body()
    lines = [(name.lower(), value) for name, value in request.headers.items()]
    headers: dict[str, str] | None = dict(lines)
    signed = [name for name, _ in lines if name in SIGNATURE_HEADERS]
    if len(signed) != len(set(signed)):
        headers = None  # which copy is meant is ambiguous: refused, and counted as unsigned
    status = await run_in_threadpool(
        _receive, web_of(request), tenant_id, account_id, body, headers, client_address(request)
    )
    return _answer(status)
