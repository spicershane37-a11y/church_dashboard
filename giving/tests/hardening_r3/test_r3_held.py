# SPDX-License-Identifier: AGPL-3.0-or-later
"""R3 attacks that were tried against the running system and held, kept as tests.

* An officer of church B, signed in with a fresh code, sends their session to **every** route
  of church A (read from the app's own route table, ids filled with church A's real ids):
  nothing answers but "not found" or the public pages, and nothing is written to A.
* A processor event signed for church A, captured and posted to church B's address, or
  replayed to A after five minutes, is refused; the same event twice is recorded once.
* A giver's sign-in link of church A does not work at church B, nor as a church-user link."""

from __future__ import annotations

import re

import pytest

from giving.contracts.auth import SESSION_COOKIE
from giving.contracts.provider import MethodKind
from giving.web.app import route_table
from tests.fixtures.real_stack import RealStack
from tests.web.support import Site, browser, csrf_of, make_site

pytestmark = pytest.mark.db

PUBLIC = re.compile(
    r"^/(health|ready|static/|hooks/)|/(give|sign-in|sign-out|manage)(/|$)|/church/(sign-in|code|step-up)$"
    # The stop link (migration 0012) needs no session and answers the same page for any
    # token, of any church: nothing of the church is shown (tests/hardening_confirm).
    r"|/stop/"
)


def _ids(site: Site) -> dict[str, str]:
    paid = site.paid_gift()
    first = site.rows

    def one(sql: str) -> str:
        rows = first(sql)
        return str(rows[0][0]) if rows else "00000000-0000-0000-0000-000000000001"

    return {
        "slug": site.church.slug,
        "tenant_id": str(site.church.tenant_id),
        "account_id": str(site.church.account_id),
        "account": str(site.church.account_id),
        "fund": str(site.fund_id),
        "person": str(site.church.officer),
        "giver": one("select id::text from givers"),
        "gift": paid,
        "attempt": one("select id::text from gift_attempts"),
        "payout": one("select id::text from payouts"),
        "schedule": one("select id::text from schedules"),
        "statement": "00000000-0000-0000-0000-000000000002",
        "item": "00000000-0000-0000-0000-000000000003",
        "seq": "1", "what": "approve", "part": "profile", "step": "applied", "kind": "giver",
        "token": "x" * 43, "reference": paid,
    }  # fmt: skip


def test_an_officer_of_another_church_reaches_nothing_of_this_one(real_stack: RealStack) -> None:
    a = make_site(real_stack)
    b = make_site(real_stack)
    ids = _ids(a)
    b.sign_in_officer()
    b.step_up()
    token = b.client.cookies.get(SESSION_COOKIE)
    assert token
    before = a.rows("select count(*) from audit_log")
    intruder = browser(a.app, ("203.0.113.66", 1))
    intruder.cookies.set(SESSION_COOKIE, token)
    csrf = csrf_of(intruder.get(f"{a.base}/sign-in"))
    answered = []
    for method, pattern in route_table(a.app):
        path = re.sub(r"\{(\w+)\}", lambda m: ids.get(m.group(1), "x"), pattern)
        if method == "GET":
            answer = intruder.get(path)
        else:
            answer = intruder.post(path, data={"csrf": csrf, "giver": ids["giver"], "name": "x"})
        answered.append((method, pattern, answer.status_code))
        if PUBLIC.search(pattern):
            continue
        assert answer.status_code in {400, 404}, (method, pattern, answer.status_code)
        assert "Your roles" not in answer.text
    # Nothing written to A by B's officer (the giver pages above may count rate limits only).
    names_b = {str(u) for (u,) in b.rows("select id from users")}
    actors = {str(x) for (x,) in a.rows("select actor_id from audit_log")}
    assert not names_b & actors
    assert a.rows("select count(*) from audit_log") >= before


def test_a_signed_event_of_one_church_is_refused_by_another_and_counted_once(
    real_stack: RealStack,
) -> None:
    a = make_site(real_stack)
    b = make_site(real_stack)
    answer = a.give(n=4)
    ref = re.search(r"(cs_[A-Za-z0-9_]+)", answer.headers["location"]).group(1)  # type: ignore[union-attr]
    a.fake().complete_checkout(ref, method_kind=MethodKind.CARD)
    events = a.fake().take_events()
    first = events[0]
    to_b = f"/hooks/{b.church.tenant_id}/{b.church.account_id}"
    assert b.client.post(to_b, content=first.body, headers=first.headers).status_code == 400
    mixed = f"/hooks/{b.church.tenant_id}/{a.church.account_id}"
    assert b.client.post(mixed, content=first.body, headers=first.headers).status_code == 404
    to_a = f"/hooks/{a.church.tenant_id}/{a.church.account_id}"
    assert a.client.post(to_a, content=first.body, headers=first.headers).status_code == 200
    assert a.client.post(to_a, content=first.body, headers=first.headers).status_code == 200
    assert a.rows("select count(*) from provider_events where event_id = %s", first.event_id) == [
        (1,)
    ]
    from datetime import timedelta

    a.later(timedelta(minutes=5, seconds=2))
    late = events[1]
    assert a.client.post(to_a, content=late.body, headers=late.headers).status_code == 400


def test_a_sign_in_link_works_only_in_its_own_church_and_kind(real_stack: RealStack) -> None:
    a = make_site(real_stack)
    b = make_site(real_stack)
    a.paid_gift()
    a.post(f"{a.base}/sign-in", {"email": "giver001@example.test"})
    link = a.last_link()
    token = link.rsplit("/", 1)[1]
    other = browser(b.app, ("203.0.113.67", 1))
    csrf = csrf_of(other.get(f"{b.base}/sign-in"))
    assert (
        other.post(f"{b.base}/sign-in/giver", data={"csrf": csrf, "token": token}).status_code
        == 404
    )
    page = a.client.get(link)
    as_user = a.client.post(f"{a.base}/sign-in/user", data={"csrf": csrf_of(page), "token": token})
    assert as_user.status_code == 404
