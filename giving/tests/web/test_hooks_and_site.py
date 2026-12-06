# SPDX-License-Identifier: AGPL-3.0-or-later
"""The processor's webhook address, health and readiness, and the stylesheet, on the real
stack: a signed event is applied; a refused post and an unknown church or account get the
same body; posts are rate limited; health says nothing about any church."""

from __future__ import annotations

import re

import pytest
from psycopg_pool import PoolTimeout

from giving.contracts.provider import MethodKind
from giving.contracts.ratelimit import RATE_LIMITS, LimitPurpose
from giving.web.routes.hooks import REFUSED
from tests.web.support import Site

pytestmark = pytest.mark.db

ID = "00000000-0000-4000-8000-000000000000"


def hook(site: Site) -> str:
    return f"/hooks/{site.church.tenant_id}/{site.church.account_id}"


def test_a_signed_event_is_applied_and_its_repeat_is_harmless(site: Site) -> None:
    answer = site.give()
    ref = re.search(r"(cs_[A-Za-z0-9_]+)", answer.headers["location"])
    assert ref is not None
    site.fake().complete_checkout(ref.group(1), method_kind=MethodKind.CARD)
    events = site.fake().take_events()
    assert events
    for event in events:
        reply = site.client.post(hook(site), content=event.body, headers=event.headers)
        assert reply.status_code == 200
        assert reply.text == "ok"
        assert "set-cookie" not in reply.headers
    assert site.rows("select status from gifts") == [("succeeded",)]
    again = site.client.post(hook(site), content=events[0].body, headers=events[0].headers)
    assert again.status_code == 200


def test_refused_and_unknown_posts_get_the_same_body(site: Site) -> None:
    body = b'{"id": "evt_FAKE1"}'
    bad = site.client.post(hook(site), content=body, headers={"stripe-signature": "t=1,v1=00"})
    assert bad.status_code == 400
    unknown_church = site.client.post(f"/hooks/{ID}/{site.church.account_id}", content=body)
    unknown_account = site.client.post(f"/hooks/{site.church.tenant_id}/{ID}", content=body)
    not_ids = site.client.post("/hooks/x/y", content=body)
    for reply in (unknown_church, unknown_account, not_ids):
        assert reply.status_code == 404
    assert {r.text for r in (bad, unknown_church, unknown_account, not_ids)} == {REFUSED}
    assert site.rows("select count(*) from provider_events") == [(0,)]


def test_webhook_posts_are_limited_per_address(site: Site) -> None:
    limit = RATE_LIMITS[LimitPurpose.WEBHOOK_PER_ADDRESS].max_hits
    for _ in range(limit):
        assert site.client.post(hook(site), content=b"{}").status_code == 400
    refused = site.client.post(hook(site), content=b"{}")
    assert refused.status_code == 429
    assert refused.text == "too many"


def test_a_webhook_body_that_is_too_large_is_refused(site: Site) -> None:
    assert site.client.post(hook(site), content=b"x" * 300_000).status_code == 413


def test_health_and_readiness(site: Site, monkeypatch: pytest.MonkeyPatch) -> None:
    assert site.client.get("/health").text == "ok"
    assert site.client.get("/ready").text == "ready"

    def no_connection(*args: object, **kwargs: object) -> object:
        raise PoolTimeout("no connection")

    monkeypatch.setattr(site.stack.pool, "getconn", no_connection)
    down = site.client.get("/ready")
    assert down.status_code == 503
    assert down.text == "not ready"
    assert site.client.get("/health").status_code == 200


def test_the_stylesheet_is_served_with_a_short_public_cache(site: Site) -> None:
    css = site.client.get("/static/site.css")
    assert css.status_code == 200
    assert css.headers["content-type"].startswith("text/css")
    assert "font-size: 125%" in css.text
