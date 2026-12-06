# SPDX-License-Identifier: AGPL-3.0-or-later
"""The route-enumerated cross-church test (I2 item 4; ENGINEERING-STANDARDS S3).

The routes are read from **the app's own route table** (``giving.web.app.route_table``). For
every route and method, a signed-in officer, steward and giver of church B try church A in
three ways:

1. **A's address, B's browser**: every private page of A is the same "not found" as a church
   that does not exist: same status, same body, same headers (the request id aside);
2. **A's address, B's session cookie forced onto it** (a cookie copied by hand ignores its
   path): the same;
3. **B's own address naming A's record ids** (and A's ids in form fields: a fund, a giver, a
   payment method, a sign-in token): exactly what B gets for an id that exists nowhere, so
   the answer tells nothing about whether A's record exists.

And church A's data is unchanged afterwards: every church-owned table, fingerprinted in A's
own transaction (its audit log included).

**A new route fails this test** until it is described in ``ROUTES`` below (how to fill its
address and what form to post): ``test_every_route_is_described`` compares the table with
the app's routes in both directions. There is no allow-list that lets an unknown route pass.
"""

from __future__ import annotations

import itertools
import re
import uuid
from dataclasses import dataclass, field
from typing import Any

import pytest

from giving.web.app import plain_page, route_table
from tests.fixtures.factories import giver_email
from tests.fixtures.real_stack import RealStack
from tests.separation.support import ChurchA, ChurchB, comparable, snapshot, two_churches
from tests.web.support import Site, csrf_of

pytestmark = pytest.mark.db

NOT_FOUND = plain_page(404).decode()
NOWHERE = "00000000-0000-4000-8000-00000000abcd"


@dataclass(frozen=True)
class RouteSpec:
    """How to call one route: whether anyone may use it (``public``), the values its
    address's choice words take, and the form to post (``{name}`` filled with A's ids)."""

    public: bool = False
    words: dict[str, tuple[str, ...]] = field(default_factory=dict)
    form: dict[str, str] = field(default_factory=dict)


GIFT_FORM = {
    "amount": "10.00", "fund": "{fund}", "frequency": "once", "start": "", "method": "card",
    "cover_fee": "", "name": "Test Giver 099", "email": "giver099@example.test",
}  # fmt: skip
REASON = {"reason": "giver_asked", "note": "checking"}

ROUTES: dict[tuple[str, str], RouteSpec] = {
    ("GET", "/health"): RouteSpec(public=True),
    ("GET", "/ready"): RouteSpec(public=True),
    ("GET", "/static/site.css"): RouteSpec(public=True),
    ("POST", "/hooks/{tenant_id}/{account_id}"): RouteSpec(public=True),
    # Practice mode's pretend payment page (ops.trial): "not found" outside practice mode.
    ("GET", "/practice/pay/{tenant_id}/{account_id}/{checkout_ref}"): RouteSpec(
        public=True, words={"checkout_ref": ("cs_none",)}
    ),
    ("POST", "/practice/pay/{tenant_id}/{account_id}/{checkout_ref}"): RouteSpec(
        public=True, words={"checkout_ref": ("cs_none",)}, form={"choice": "card"}
    ),
    ("GET", "/c/{slug}/give"): RouteSpec(public=True),
    ("POST", "/c/{slug}/give/review"): RouteSpec(public=True, form=GIFT_FORM),
    ("POST", "/c/{slug}/give/edit"): RouteSpec(public=True, form=GIFT_FORM),
    ("POST", "/c/{slug}/give/start"): RouteSpec(public=True, form=GIFT_FORM),
    ("GET", "/c/{slug}/give/return/{reference}"): RouteSpec(public=True),
    ("GET", "/c/{slug}/give/cancelled/{reference}"): RouteSpec(public=True),
    ("GET", "/c/{slug}/manage"): RouteSpec(public=True),
    ("POST", "/c/{slug}/manage/schedules/{schedule}/{what}"): RouteSpec(
        words={"what": ("pause", "resume", "cancel")}
    ),
    ("GET", "/c/{slug}/manage/schedules/{schedule}/change"): RouteSpec(),
    ("POST", "/c/{slug}/manage/schedules/{schedule}/change/review"): RouteSpec(
        form={"amount": "1.00", "method": "{method}", "cover_fee": "", "day": "15"}
    ),
    ("POST", "/c/{slug}/manage/schedules/{schedule}/change/confirm"): RouteSpec(
        form={
            "amount": "1.00",
            "method": "{method}",
            "cover_fee": "",
            "day": "15",
            "shown": "00" * 32,
        }
    ),
    ("GET", "/c/{slug}/manage/statements/{statement}"): RouteSpec(),
    ("POST", "/c/{slug}/manage/statements/{statement}/resend"): RouteSpec(),
    ("GET", "/c/{slug}/sign-in"): RouteSpec(public=True),
    ("GET", "/c/{slug}/church/sign-in"): RouteSpec(public=True),
    ("POST", "/c/{slug}/sign-in"): RouteSpec(public=True, form={"email": giver_email(1)}),
    ("POST", "/c/{slug}/church/sign-in"): RouteSpec(public=True, form={"email": giver_email(1)}),
    ("GET", "/c/{slug}/sign-in/{kind}/{token}"): RouteSpec(
        public=True, words={"kind": ("giver", "user")}
    ),
    ("POST", "/c/{slug}/sign-in/{kind}"): RouteSpec(
        public=True, words={"kind": ("giver", "user")}, form={"token": "{token}"}
    ),
    ("GET", "/c/{slug}/church/code"): RouteSpec(public=True),
    ("POST", "/c/{slug}/church/enrol"): RouteSpec(public=True),
    ("POST", "/c/{slug}/church/code"): RouteSpec(public=True, form={"code": "123456"}),
    ("GET", "/c/{slug}/church/step-up"): RouteSpec(public=True),
    ("POST", "/c/{slug}/church/step-up"): RouteSpec(public=True, form={"code": "123456"}),
    ("POST", "/c/{slug}/sign-out"): RouteSpec(public=True),
    ("GET", "/c/{slug}/church"): RouteSpec(),
    ("GET", "/c/{slug}/church/settings"): RouteSpec(),
    ("POST", "/c/{slug}/church/settings/proposals/{seq}/{what}"): RouteSpec(
        words={"what": ("approve", "withdraw")}
    ),
    ("POST", "/c/{slug}/church/settings/{part}"): RouteSpec(
        words={"part": ("profile", "limits", "policy")},
        form={
            "legal_name": "Changed",
            "min": "1.00",
            "max": "2.00",
            "ceiling": "3.00",
            "threshold": "1",
            "signoffs": "1",
        },
    ),
    ("GET", "/c/{slug}/church/switches"): RouteSpec(),
    ("POST", "/c/{slug}/church/switches"): RouteSpec(form={"giving": "off", "mail": "paused"}),
    ("POST", "/c/{slug}/church/status"): RouteSpec(form={"status": "pending"}),
    ("POST", "/c/{slug}/church/processor"): RouteSpec(
        form={"processor": "fake", "mode": "test", "key": "rk_test_FAKE0000000000000099"}
    ),
    ("POST", "/c/{slug}/church/processor/{account}/secret"): RouteSpec(
        form={"secret": "whsec_test_short"}
    ),
    ("POST", "/c/{slug}/church/processor/{account}/activate"): RouteSpec(),
    ("POST", "/c/{slug}/church/funds"): RouteSpec(form={"name": "Another Fund"}),
    ("POST", "/c/{slug}/church/funds/{fund}/archive"): RouteSpec(),
    ("GET", "/c/{slug}/church/totals"): RouteSpec(),
    ("GET", "/c/{slug}/church/deposits"): RouteSpec(),
    ("GET", "/c/{slug}/church/unmatched"): RouteSpec(),  # hardening fix A item 4
    ("POST", "/c/{slug}/church/changes/{change}/{what}"): RouteSpec(  # fix A item 1, 2
        words={"what": ("approve", "cancel")}
    ),
    ("GET", "/c/{slug}/church/invite/{person}/{proof}"): RouteSpec(public=True),  # fix A 3
    ("POST", "/c/{slug}/church/invite/{person}/{proof}"): RouteSpec(public=True),
    # R3 F6 (join of fixes A and B): answering for a gift given under one's address.
    ("POST", "/c/{slug}/manage/claims/{claim}/{answer}"): RouteSpec(
        words={"answer": ("confirm", "not-mine")}
    ),
    ("GET", "/c/{slug}/claim/{claim}/{answer}/{mac}"): RouteSpec(
        public=True, words={"answer": ("confirm", "not-mine")}
    ),
    ("POST", "/c/{slug}/claim/{claim}/{answer}/{mac}"): RouteSpec(
        public=True, words={"answer": ("confirm", "not-mine")}
    ),
    # Migration 0012 (CONFIRM N1, N2): the stop link, no session; one church's token stops
    # nothing at another, and the answer is the same whatever the token.
    ("GET", "/c/{slug}/stop/{token}"): RouteSpec(public=True),
    ("POST", "/c/{slug}/stop/{token}"): RouteSpec(public=True),
    ("GET", "/c/{slug}/church/deposits/{payout}"): RouteSpec(),
    ("POST", "/c/{slug}/church/deposits/{payout}/lines"): RouteSpec(form=REASON),
    ("POST", "/c/{slug}/church/deposits/{payout}/lines/{line}/explain"): RouteSpec(
        form={**REASON, "resolution": "not_a_gift"}
    ),
    ("GET", "/c/{slug}/church/explain"): RouteSpec(),
    ("POST", "/c/{slug}/church/explain/{what}/{item}"): RouteSpec(
        words={"what": ("line", "change")}, form={"code": "other", "note": "a note"}
    ),
    ("GET", "/c/{slug}/church/sign-off"): RouteSpec(),
    ("POST", "/c/{slug}/church/sign-off"): RouteSpec(form={"month": "2026-12"}),
    ("GET", "/c/{slug}/church/rate"): RouteSpec(),
    ("POST", "/c/{slug}/church/rate/{step}"): RouteSpec(
        words={"step": ("applied", "approved")},
        form={"on": "2027-01-01", "pct": "2.2", "fixed": "0.30"},
    ),
    ("GET", "/c/{slug}/church/stuck"): RouteSpec(),
    ("GET", "/c/{slug}/church/people"): RouteSpec(),
    ("POST", "/c/{slug}/church/people"): RouteSpec(
        form={"name": "Test User 099", "email": "user099@example.test", "role": "officer"}
    ),
    ("POST", "/c/{slug}/church/people/{person}/{what}"): RouteSpec(
        words={"what": ("grant", "remove", "reset", "disable")}, form={"role": "steward"}
    ),
    ("GET", "/c/{slug}/church/look-up"): RouteSpec(),
    ("POST", "/c/{slug}/church/look-up"): RouteSpec(form={"giver": "{giver}", **REASON}),
    ("POST", "/c/{slug}/church/look-up/{giver}/statements/{statement}/resend"): RouteSpec(
        form=REASON
    ),
    ("GET", "/c/{slug}/church/audit"): RouteSpec(),
    ("POST", "/c/{slug}/church/audit/export"): RouteSpec(form=REASON),
    ("GET", "/c/{slug}/church/settle"): RouteSpec(),
    ("POST", "/c/{slug}/church/settle/{attempt}"): RouteSpec(),
    ("GET", "/c/{slug}/church/alerts"): RouteSpec(),
    ("GET", "/c/{slug}/church/export"): RouteSpec(),
    ("POST", "/c/{slug}/church/export"): RouteSpec(form=REASON),
}
"""Every route of the app (the test below fails on any difference in either direction)."""

PARAM = re.compile(r"\{(\w+)\}")


def test_every_route_is_described(real_stack: RealStack) -> None:
    from tests.web.support import make_site

    found = set(route_table(make_site(real_stack).app))
    assert len(found) > 40
    missing = found - set(ROUTES)
    gone = set(ROUTES) - found
    assert not missing, f"new routes not covered by the cross-church test: {sorted(missing)}"
    assert not gone, f"routes described here that the app no longer has: {sorted(gone)}"


def calls(spec: RouteSpec, path: str) -> list[dict[str, str]]:
    """One set of address values per combination of the route's choice words."""
    names = list(spec.words)
    combos = itertools.product(*(spec.words[n] for n in names)) if names else [()]
    return [dict(zip(names, combo, strict=True)) for combo in combos]


def fill(path: str, ids: dict[str, str], words: dict[str, str]) -> str:
    return PARAM.sub(lambda m: words.get(m.group(1)) or ids[m.group(1)], path)


def form_for(spec: RouteSpec, ids: dict[str, str]) -> dict[str, str]:
    return {k: v.format(**ids) if "{" in v else v for k, v in spec.form.items()}


def send(site: Site, method: str, url: str, form: dict[str, str], cookie: str | None = None) -> Any:
    headers = {}
    if cookie is not None:
        csrf = site.client.cookies.get("giving_csrf") or ""
        headers["cookie"] = f"giving_session={cookie}; giving_csrf={csrf}"
    if method == "GET":
        return site.client.get(url, headers=headers)
    if url.startswith("/hooks/"):
        return site.client.post(url, content=b"{}", headers=headers)
    return site.client.post(url, data={"csrf": site.csrf(), **form}, headers=headers)


@pytest.fixture
def churches(real_stack: RealStack) -> tuple[ChurchA, ChurchB]:
    return two_churches(real_stack)


def nowhere_ids(ids: dict[str, str], slug: str) -> dict[str, str]:
    """The same names with ids that exist in no church (and ``slug`` as given)."""
    made = dict.fromkeys(ids, NOWHERE)
    made.update(slug=slug, token="A" * 43, tenant_id=NOWHERE, seq="999999999")
    return made


def session_of(site: Site) -> str:
    jar = [c for c in site.client.cookies.jar if c.name == "giving_session"]
    assert jar, "not signed in"
    return str(jar[0].value)


def test_church_b_reaches_nothing_of_church_a_on_any_route(
    churches: tuple[ChurchA, ChurchB],
) -> None:
    a, b = churches
    before = snapshot(a.site)
    checked = 0
    for who in (b.officer, b.steward, b.giver):
        cookie = session_of(who)
        missing = nowhere_ids(a.ids, "no-such-church")
        for (method, path), spec in ROUTES.items():
            if spec.public:
                continue
            for words in calls(spec, path):
                form = form_for(spec, a.ids)
                baseline = comparable(send(who, method, fill(path, missing, words), form))
                assert baseline[0] == 404, (method, path)
                assert baseline[1] == NOT_FOUND
                url = fill(path, a.ids, words)
                # 1. A's address in B's browser; 2. with B's session cookie forced onto it.
                for forced in (None, cookie):
                    got = comparable(send(who, method, url, form, forced))
                    assert got == baseline, (who.church.slug, method, url, forced, got[:2])
                    checked += 1
    assert checked > 150
    assert snapshot(a.site) == before
    still_signed_in(b)


def test_church_b_naming_church_a_ids_learns_nothing_and_changes_nothing(
    churches: tuple[ChurchA, ChurchB],
) -> None:
    """B's own address with A's record ids (in the address and in form fields) answers
    exactly as for ids that exist nowhere, for every route B's people can use."""
    a, b = churches
    skip = frozenset({"rate_buckets"})  # counted per church: B's limits live in B anyway
    before = snapshot(a.site, skip=skip)
    differences = []
    seen: dict[int, int] = {}
    for who in (b.officer, b.steward, b.giver):
        own = {**a.ids, "slug": who.church.slug}
        made_up = nowhere_ids(a.ids, who.church.slug)
        for (method, path), spec in ROUTES.items():
            if not names_an_id(path, spec):
                continue
            for words in calls(spec, path):
                with_a = comparable(send(who, method, fill(path, own, words), form_for(spec, own)))
                with_none = comparable(
                    send(who, method, fill(path, made_up, words), form_for(spec, made_up))
                )
                seen[with_a[0]] = seen.get(with_a[0], 0) + 1
                if _normalised(with_a) != _normalised(with_none):
                    differences.append((who.church.slug, method, path, words, with_a[0],
                                        with_none[0]))  # fmt: skip
    assert seen.get(200, 0) > 5  # pages B may use really answered (not a walk of 404s)
    assert seen.get(404, 0) > 5
    assert differences == []
    assert snapshot(a.site, skip=skip) == before
    still_signed_in(b)


ID_PARAMS = frozenset(PARAM.findall(" ".join(p for _, p in ROUTES))) - {
    "slug", "kind", "what", "part", "step",
}  # fmt: skip


def names_an_id(path: str, spec: RouteSpec) -> bool:
    """Whether a route names a record: in its address, or in a form field. Routes that name
    none (signing out, codes) are left out here: they cannot name another church's record,
    and would sign the person out or count wrong codes against them."""
    in_path = bool(set(PARAM.findall(path)) & ID_PARAMS)
    in_form = any("{" in value for value in spec.form.values())
    return "{slug}" in path and (in_path or in_form)


def still_signed_in(b: ChurchB) -> None:
    """The walk was not vacuous: B's people are still signed in and can use their pages."""
    assert b.officer.client.get(f"{b.officer.base}/church/settings").status_code == 200
    assert b.steward.client.get(f"{b.steward.base}/church/look-up").status_code == 200
    assert "Your gifts" in b.giver.client.get(f"{b.giver.base}/manage").text


def _normalised(answer: tuple[int, str, dict[str, str]]) -> tuple[int, str, dict[str, str]]:
    """Ids echoed back from the request itself are not a leak: the made-up id and A's id
    are both replaced, as are per-request values (the anti-forgery field)."""
    status, body, headers = answer
    body = re.sub(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", "<id>", body)
    body = re.sub(r'name="csrf" value="[^"]+"', 'name="csrf" value=""', body)
    body = re.sub(r'name="token" value="[^"]+"', 'name="token" value=""', body)
    body = re.sub(r"/stop/[^\"]+\"", '/stop/<token>"', body)  # the stop page echoes its address
    headers = {k: v for k, v in headers.items() if k not in {"content-length", "location"}}
    return status, body, headers


def test_the_webhook_of_church_a_answers_church_b_as_nowhere(
    churches: tuple[ChurchA, ChurchB],
) -> None:
    """A correctly signed event of A posted to B's address (or to A's church with B's
    account) is refused exactly as one for a church that does not exist."""
    a, b = churches
    fake = a.site.fake()
    fake.emit_objectless_event()
    (event,) = fake.take_events()[-1:]
    before = snapshot(a.site, skip=frozenset({"rate_buckets"}))
    targets = [
        f"/hooks/{b.officer.church.tenant_id}/{a.ids['account_id']}",
        f"/hooks/{a.ids['tenant_id']}/{b.officer.church.account_id}",
    ]
    nowhere = b.officer.client.post(f"/hooks/{uuid.UUID(NOWHERE)}/{a.ids['account_id']}",
                                    content=event.body, headers=event.headers)  # fmt: skip
    for target in targets:
        answer = b.officer.client.post(target, content=event.body, headers=event.headers)
        assert answer.status_code in {400, 404}
        assert answer.text == nowhere.text
    assert snapshot(a.site, skip=frozenset({"rate_buckets"})) == before


def test_a_used_session_of_church_b_is_no_session_at_church_a_even_by_value(
    churches: tuple[ChurchA, ChurchB],
) -> None:
    a, b = churches
    cookie = session_of(b.officer)
    page = a.site.client.get(
        f"{a.site.base}/church", headers={"cookie": f"giving_session={cookie}"}
    )
    assert page.status_code == 404
    assert page.text == NOT_FOUND
    form = csrf_of(a.site.client.get(f"{a.site.base}/sign-in"))
    assert form
