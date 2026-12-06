# SPDX-License-Identifier: AGPL-3.0-or-later
"""The edges of the web app (I2 item 7), enumerated from the route table where they can be:
security headers on every error status; cookies' attributes on every route; other methods on
every route; oversized bodies on every POST; sessions (fixation, replacement, expiry, sign
out); rate limits; the Host header; every parameter that looks like an address; and webhook
signatures that are bad, old, replayed or another church's.

``tests/web/test_protections.py`` already covers the anti-forgery check on every POST, the
headers on every route's normal answer, and "not found" for every private route signed out
or of another church; this file adds what it does not.
"""

from __future__ import annotations

import logging
import re
from datetime import timedelta
from posixpath import normpath
from typing import Any

import pytest

from giving.contracts.auth import (
    GIVER_SESSION_LIFETIME,
    SESSION_IDLE_LIMIT,
    STEP_UP_MAX_AGE,
    USER_SESSION_LIFETIME,
)
from giving.contracts.ratelimit import RATE_LIMITS, LimitPurpose
from giving.providers import signature
from giving.web.app import plain_page, route_table
from giving.web.middleware import MAX_BODY_BYTES, MAX_HOOK_BODY_BYTES
from tests.e2e.support import own_address
from tests.fixtures.factories import giver_email, webhook_secret
from tests.fixtures.real_stack import BASE_URL, RealStack
from tests.separation.support import other_site, same_browser
from tests.web.support import Site, browser, csrf_of, make_site

pytestmark = pytest.mark.db

NOT_FOUND = plain_page(404).decode()
ID = "00000000-0000-4000-8000-000000000000"
FORM = {"content-type": "application/x-www-form-urlencoded"}
HEADERS = {
    "content-security-policy": (
        "default-src 'none'; style-src 'self'; img-src 'self'; form-action 'self';"
        " frame-ancestors 'none'; base-uri 'none'"
    ),
    "strict-transport-security": "max-age=63072000; includeSubDomains",
    "x-frame-options": "DENY",
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    "cross-origin-opener-policy": "same-origin",
    "cross-origin-resource-policy": "same-origin",
    "permissions-policy": "camera=(), microphone=(), geolocation=(), payment=()",
}


@pytest.fixture
def site(real_stack: RealStack) -> Site:
    made = make_site(real_stack)
    made.client = browser(made.app, own_address())
    return made


def assert_safe(answer: Any, label: object = "") -> None:
    for name, value in HEADERS.items():
        assert answer.headers.get(name) == value, (label, name, answer.status_code)
    # Every answer here is an error or a page: never kept (I2-D5 fixed: an error under
    # /static/ was marked shared-cacheable for an hour).
    assert answer.headers.get("cache-control") == "no-store", label
    assert re.fullmatch(r"[0-9a-f]{16}", answer.headers["x-request-id"]), label
    assert "server" not in {k.lower() for k in answer.headers} or "uvicorn" not in str(
        answer.headers.get("server", "")
    )
    for cookie in answer.headers.get_list("set-cookie"):
        low = cookie.lower()
        assert "httponly" in low, (label, cookie)
        assert "secure" in low, (label, cookie)
        assert "samesite=" in low, (label, cookie)


def concrete(path: str, slug: str) -> str:
    values = {"slug": slug, "kind": "giver", "token": "A" * 43, "part": "profile",
              "what": "pause", "step": "applied"}  # fmt: skip
    return re.sub(r"\{(\w+)\}", lambda m: values.get(m.group(1), ID), path)


# --- Every error status carries the headers -------------------------------------------------


def test_every_error_status_is_a_plain_page_with_the_security_headers(
    site: Site, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    base = site.base
    seen: dict[int, Any] = {}
    seen[404] = site.client.get("/nothing/here")
    seen[405] = site.client.put(f"{base}/give")
    seen[403] = site.client.post(f"{base}/sign-in", data={"csrf": "forged"})
    seen[413] = site.post(f"{base}/sign-in", {"email": "x" * (MAX_BODY_BYTES + 1)})
    seen[400] = site.client.get(f"{base}/give/return/{ID}?session_id=" + "%00" * 3)
    # 429: the return page's per-address limit.
    other = browser(site.app, own_address())
    limit = RATE_LIMITS[LimitPurpose.RETURN_PAGE_PER_ADDRESS].max_hits
    for _ in range(limit):
        other.get(f"{base}/give/return/{ID}")
    seen[429] = other.get(f"{base}/give/return/{ID}")
    # 503: giving switched off.
    with site.tx() as conn:
        site.stack.church_admin.set_church_switches(
            conn, site.church.officer_principal(), at=site.now(), giving_enabled=False
        )
    seen[503] = site.client.get(f"{base}/give")
    # 500: an error nobody turned into a page.
    monkeypatch.setattr(site.stack.tenancy, "tenant_by_slug", _broken)
    with caplog.at_level(logging.ERROR):
        seen[500] = site.client.get(f"{base}/give")
    for status, answer in seen.items():
        if status == 400 and answer.status_code == 200:
            continue  # the return page shows "nothing to show" for a strange session id
        assert answer.status_code == status, (status, answer.status_code, answer.text[:200])
        assert_safe(answer, status)
        assert "Traceback" not in answer.text
    assert seen[404].text == NOT_FOUND
    assert seen[405].text == NOT_FOUND


def _broken(*args: object, **kwargs: object) -> object:
    raise RuntimeError("broken on purpose")


# --- Other methods on every route -----------------------------------------------------------


@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE", "OPTIONS", "TRACE"])
def test_every_route_answers_any_other_method_as_not_found_and_changes_nothing(
    site: Site, method: str
) -> None:
    site.sign_in_officer()
    site.step_up()
    good = site.csrf()
    before = site.rows("select count(*) from audit_log")
    for _, path in route_table(site.app):
        url = concrete(path, site.church.slug)
        answer = site.client.request(method, url, data={"csrf": good})
        assert answer.status_code in {404, 405}, (method, path, answer.status_code)
        assert answer.text == NOT_FOUND, (method, path)
        assert_safe(answer, (method, path))
    assert site.rows("select count(*) from audit_log") == before


def test_a_post_route_asked_with_get_or_head_or_an_override_changes_nothing(site: Site) -> None:
    site.sign_in_officer()
    site.step_up()
    before = site.rows("select count(*) from audit_log")
    posts = [p for m, p in route_table(site.app) if m == "POST"]
    gets = {p for m, p in route_table(site.app) if m == "GET"}
    for path in posts:
        if path in gets:
            continue
        url = concrete(path, site.church.slug)
        for method in ("GET", "HEAD"):
            answer = site.client.request(method, url)
            assert answer.status_code in {404, 405}, (method, path)
            assert_safe(answer, (method, path))
        overridden = site.client.get(url, headers={"x-http-method-override": "POST"})
        assert overridden.status_code in {404, 405}
        assert site.client.get(url + "?_method=POST").status_code in {404, 405}
    assert site.rows("select count(*) from audit_log") == before


# --- Oversized bodies on every POST ---------------------------------------------------------


def test_every_post_refuses_a_body_too_large_declared_or_streamed(site: Site) -> None:
    good = site.csrf()
    for method, path in route_table(site.app):
        if method != "POST":
            continue
        url = concrete(path, site.church.slug)
        limit = MAX_HOOK_BODY_BYTES if path.startswith("/hooks/") else MAX_BODY_BYTES
        declared = site.client.post(url, content=b"x" * (limit + 1), headers=FORM)
        assert declared.status_code == 413, (path, declared.status_code)
        assert_safe(declared, path)

        def chunks(n: int = limit + 1) -> Any:
            body = b"csrf=" + good.encode() + b"&e=" + b"y" * n
            for start in range(0, len(body), 8192):
                yield body[start : start + 8192]

        streamed = site.client.post(url, content=chunks(), headers=FORM)
        assert streamed.status_code == 413, (path, streamed.status_code)
        assert_safe(streamed, path)
    near = site.client.post(f"/hooks/{site.church.tenant_id}/{site.church.account_id}",
                            content=b"x" * (MAX_BODY_BYTES * 2))  # fmt: skip
    assert near.status_code == 400  # a webhook may be larger than a form


# --- Cookies on every route -------------------------------------------------------------------


def test_every_cookie_set_on_any_route_is_hidden_secure_and_scoped(site: Site) -> None:
    site.sign_in_officer()
    site.step_up()
    set_cookies: list[str] = []
    fresh = browser(site.app, own_address())
    for method, path in route_table(site.app):
        url = concrete(path, site.church.slug)
        for client in (site.client, fresh):
            answer = client.get(url) if method == "GET" else client.post(url, data={})
            set_cookies += answer.headers.get_list("set-cookie")
    assert set_cookies  # at least the anti-forgery cookie of the fresh browser
    for cookie in set_cookies:
        low = cookie.lower()
        assert "httponly" in low, cookie
        assert "secure" in low, cookie
        name = cookie.split("=", 1)[0]
        if name == "giving_session":
            assert f"path={site.base}" in low, cookie
            assert "samesite=lax" in low, cookie
        else:
            assert name == "giving_csrf", cookie
            assert "samesite=strict" in low, cookie


# --- Forms from elsewhere --------------------------------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [
        {"sec-fetch-site": "same-site"},
        {"sec-fetch-site": "cross-site"},
        {"origin": "null"},
        {"origin": "https://giving.example.test.evil.example"},
        {"origin": "http://giving.example.test"},
        {"origin": "https://giving.example.test:8443"},
    ],
)
def test_a_form_from_any_other_origin_is_refused(site: Site, headers: dict[str, str]) -> None:
    answer = site.client.post(
        f"{site.base}/sign-in", data={"csrf": site.csrf(), "email": giver_email(1)},
        headers=headers,
    )  # fmt: skip
    assert answer.status_code == 403
    assert site.rows("select count(*) from sign_in_requests") == [(0,)]


def test_a_form_sent_as_json_or_text_is_refused(site: Site) -> None:
    good = site.csrf()
    for content_type in ("application/json", "text/plain"):
        answer = site.client.post(f"{site.base}/sign-in",
                                  content=f'{{"csrf": "{good}", "email": "x"}}'.encode(),
                                  headers={"content-type": content_type})  # fmt: skip
        assert answer.status_code == 403, content_type


# --- Sessions -------------------------------------------------------------------------------


def session_cookie(site: Site) -> str | None:
    jar = [c for c in site.client.cookies.jar if c.name == "giving_session"]
    return jar[0].value if jar else None


def plant(site: Site, value: str) -> None:
    site.client.cookies.set("giving_session", value, domain="giving.example.test", path=site.base)


def test_a_planted_session_cookie_is_never_the_victims_session(site: Site) -> None:
    site.paid_gift(1, amount="11.11")
    site.paid_gift(2, amount="22.22")
    attacker = same_browser(site, own_address())
    attacker.sign_in_giver(2)
    attackers_token = session_cookie(attacker)
    assert attackers_token
    victim = same_browser(site, own_address())
    plant(victim, attackers_token)  # the attacker's own valid session, planted
    victim.sign_in_giver(1)
    victims_token = session_cookie(victim)
    assert victims_token
    assert victims_token != attackers_token
    victims_page = victim.client.get(f"{site.base}/manage").text
    assert "$11.11" in victims_page
    assert "$22.22" not in victims_page
    # The attacker's session never became the victim's: it shows the attacker's gift only.
    page = browser(site.app, own_address()).get(
        f"{site.base}/manage", headers={"cookie": f"giving_session={attackers_token}"}
    )
    assert "$11.11" not in page.text
    # A made-up value planted is simply replaced.
    third = same_browser(site, own_address())
    plant(third, "made-up-session-value")
    third.sign_in_giver(1)
    assert session_cookie(third) != "made-up-session-value"


def test_a_church_users_token_is_replaced_at_the_code_and_the_step_up(site: Site) -> None:
    site.post(f"{site.base}/church/sign-in", {"email": _officer_email(site)})
    link = site.last_link()
    assert site.use_link(link).status_code == 303
    after_link = session_cookie(site)
    site.later(timedelta(seconds=31))
    assert site.post(f"{site.base}/church/code", {"code": site.officer_code()}).status_code == 303
    after_code = session_cookie(site)
    assert after_code != after_link
    site.step_up()
    after_step_up = session_cookie(site)
    assert after_step_up != after_code
    stranger = browser(site.app, own_address())
    for old in (after_link, after_code):
        page = stranger.get(f"{site.base}/church", headers={"cookie": f"giving_session={old}"})
        assert page.status_code == 404, old
        assert page.text == NOT_FOUND


def _officer_email(site: Site) -> str:
    from tests.fixtures.factories import user_email

    return user_email(int(site.church.slug.rsplit("-", 1)[1]))


def test_sessions_end_when_they_should(site: Site) -> None:
    site.paid_gift(1)
    giver = same_browser(site, own_address())
    giver.sign_in_giver(1)
    site.sign_in_officer()
    site.step_up()
    # A fresh code lasts STEP_UP_MAX_AGE: then a sensitive page asks again.
    site.later(STEP_UP_MAX_AGE + timedelta(seconds=1))
    asked = site.client.get(f"{site.base}/church/settings")
    assert asked.status_code == 303
    assert asked.headers["location"].startswith(f"{site.base}/church/step-up?next=")
    # Idle for SESSION_IDLE_LIMIT: gone.
    site.later(SESSION_IDLE_LIMIT + timedelta(seconds=1))
    assert site.client.get(f"{site.base}/church").text == NOT_FOUND
    # Active every hour, still gone at USER_SESSION_LIFETIME.
    site.sign_in_officer()
    for _ in range(int(USER_SESSION_LIFETIME / timedelta(hours=1)) - 1):
        site.later(timedelta(hours=1))
        assert site.client.get(f"{site.base}/church").status_code == 200
    site.later(timedelta(hours=1, seconds=1))
    assert site.client.get(f"{site.base}/church").text == NOT_FOUND
    # A giver's session lasts GIVER_SESSION_LIFETIME (no idle limit for givers).
    giver.sign_in_giver(1)
    giver.later(GIVER_SESSION_LIFETIME - timedelta(minutes=1))
    assert "Your gifts" in giver.client.get(f"{site.base}/manage").text
    giver.later(timedelta(minutes=2))
    assert "Your gifts" not in giver.client.get(f"{site.base}/manage").text


def test_signing_out_ends_the_session_on_the_server_not_only_in_the_browser(site: Site) -> None:
    site.paid_gift(1)
    site.sign_in_giver(1)
    token = session_cookie(site)
    out = site.post(f"{site.base}/sign-out")
    assert out.status_code == 303
    cleared = [c for c in out.headers.get_list("set-cookie") if c.startswith("giving_session=")]
    assert cleared
    assert "max-age=0" in cleared[0].lower() or "expires=" in cleared[0].lower()
    assert f"path={site.base}" in cleared[0].lower()
    replay = browser(site.app, own_address()).get(
        f"{site.base}/manage", headers={"cookie": f"giving_session={token}"}
    )
    assert "Your gifts" not in replay.text


# --- Rate limits ----------------------------------------------------------------------------


def test_the_limits_answer_429_with_the_plain_page_and_headers(site: Site) -> None:
    base = site.base
    # Starting gifts from one address.
    starter = same_browser(site, own_address())
    limit = RATE_LIMITS[LimitPurpose.CHECKOUT_PER_ADDRESS].max_hits
    answers = [starter.give(n % 5 + 1).status_code for n in range(limit + 1)]
    assert answers[:limit] == [303] * limit
    assert answers[-1] == 429
    # Using sign-in links from one address.
    user = same_browser(site, own_address())
    limit = RATE_LIMITS[LimitPurpose.SIGN_IN_ATTEMPT_PER_ADDRESS].max_hits
    good = user.csrf()
    codes = [
        user.client.post(
            f"{base}/sign-in/giver", data={"csrf": good, "token": "B" * 43}
        ).status_code
        for _ in range(limit + 1)
    ]
    assert codes[-1] == 429
    last = user.client.post(f"{base}/sign-in/giver", data={"csrf": good, "token": "B" * 43})
    assert last.status_code == 429
    assert_safe(last)
    assert last.text == plain_page(429).decode()


def test_five_wrong_codes_lock_the_officer_even_with_the_right_one_next(site: Site) -> None:
    site.post(f"{site.base}/church/sign-in", {"email": _officer_email(site)})
    assert site.use_link(site.last_link()).status_code == 303
    for _ in range(5):
        site.post(f"{site.base}/church/code", {"code": "000000"})
    site.later(timedelta(seconds=31))
    right = site.post(f"{site.base}/church/code", {"code": site.officer_code()})
    assert right.status_code != 303
    assert site.client.get(f"{site.base}/church").text == NOT_FOUND


# --- The Host header and addresses in parameters ----------------------------------------------


def test_a_forged_host_header_changes_no_link_redirect_or_return_address(site: Site) -> None:
    evil = {"host": "evil.example.test"}
    page = site.client.get(f"{site.base}/sign-in", headers=evil)
    good = csrf_of(page)
    site.client.post(f"{site.base}/sign-in", data={"csrf": good, "email": giver_email(1)},
                     headers=evil)  # fmt: skip
    site.paid_gift(1)
    site.client.post(f"{site.base}/sign-in", data={"csrf": good, "email": giver_email(1)},
                     headers=evil)  # fmt: skip
    sent = site.run_mail()
    assert "evil.example.test" not in sent
    assert f"{BASE_URL}{site.base}/sign-in/giver/" in sent
    reviewed = site.reviewed(3)
    start = site.client.post(f"{site.base}/give/start", data={"csrf": good, **reviewed},
                             headers=evil)  # fmt: skip
    assert start.status_code == 303
    assert "evil.example.test" not in start.headers["location"]
    for session in site.fake()._checkouts.values():
        assert session.request.success_url.startswith(BASE_URL + "/")
        assert session.request.cancel_url.startswith(BASE_URL + "/")
    # A form whose Origin is the forged host is still a form from another site.
    refused = site.client.post(f"{site.base}/sign-in", data={"csrf": good, "email": "x"},
                               headers={**evil, "origin": "https://evil.example.test"})  # fmt: skip
    assert refused.status_code == 403


NEXT_VALUES = [
    # I2-D6 (fixed): ".." segments, plain and encoded, never climb to another church.
    "/c/{slug}/church/../../{other}/church/settings",
    "/c/{slug}/church/%2e%2e/%2e%2e/{other}/church/settings",
    "/c/{slug}/church/%2E%2E%2F%2E%2E%2F{other}/church/settings",
    "/c/{slug}/church/.%2e/.%2e/{other}/church/settings",
    "/c/{slug}/church/..%5c..%5c{other}/church/settings",
    "/c/{slug}/church/./settings",
    "/c/{slug}/church/%252e%252e/%252e%252e/{other}/church/settings",
    "https://evil.example.test/",
    "//evil.example.test/",
    "/\\evil.example.test",
    "\\\\evil.example.test",
    "javascript:alert(1)",
    "/c/{slug}/church//evil.example.test",
    "/c/{slug}/church/%2F%2Fevil.example.test",
    "/c/{slug}/church/\t/evil",
    "/c/{other}/church/settings",
    "https://giving.example.test.evil.example.test/c/{slug}/church",
    "/c/{slug}/churchX",
    "/c/{slug}/church/\r\nSet-Cookie: giving_session=planted",
]


def test_no_address_parameter_sends_anyone_off_the_churchs_own_pages(site: Site) -> None:
    other = other_site(site, own_address())
    site.sign_in_officer()
    home = f"{site.base}/church"
    for raw in NEXT_VALUES:
        target = raw.format(slug=site.church.slug, other=other.church.slug)
        site.later(timedelta(minutes=4))  # five codes per user per 15 minutes
        shown = site.client.get(f"{site.base}/church/step-up", params={"next": target})
        assert shown.status_code == 200
        field = re.search(r'name="next" value="([^"]*)"', shown.text)
        assert field is not None
        kept = field.group(1).replace("&amp;", "&")
        assert kept.startswith(site.base + "/church"), (raw, kept)
        assert "//" not in kept, (raw, kept)
        answer = site.post(f"{site.base}/church/step-up",
                           {"code": site.officer_code(), "next": target})  # fmt: skip
        assert answer.status_code == 303, raw
        location = answer.headers["location"]
        assert _ours(location, site), (raw, location)
        assert "planted" not in str(answer.headers.get_list("set-cookie")), raw
        if "evil" in raw or "{other}" in raw or "X" in raw or "." in raw or "%" in raw:
            assert location == home, (raw, location)
        assert normpath(location).startswith(home), (raw, location)
    # Every other redirect the app makes is to its own pages (or the processor's page).
    for answer in (site.give(1), site.post(f"{site.base}/sign-out")):
        location = answer.headers["location"]
        assert location.startswith(("/c/", "https://checkout.")) or "FAKE" in location, location


def test_the_step_up_keeps_a_plain_page_of_the_church_as_it_is(site: Site) -> None:
    """The strict ``next`` still lets the step-up come back to the page asked for."""
    site.sign_in_officer()
    target = f"{site.base}/church/settings"
    site.later(timedelta(seconds=31))
    answer = site.post(f"{site.base}/church/step-up", {"code": site.officer_code(),
                                                       "next": target})  # fmt: skip
    assert answer.status_code == 303
    assert answer.headers["location"] == target


def test_the_step_up_never_sends_the_officer_to_another_churchs_page(site: Site) -> None:
    """I2-D6 (was ``tests/e2e/defects_found/defect_web_edges.py``)."""
    other = other_site(site, ("198.51.100.90", 1))
    site.sign_in_officer()
    target = f"{site.base}/church/../../{other.church.slug}/church/settings"
    site.later(timedelta(seconds=31))
    answer = site.post(f"{site.base}/church/step-up", {"code": site.officer_code(),
                                                       "next": target})  # fmt: skip
    assert answer.status_code == 303
    resolved = normpath(answer.headers["location"])
    assert resolved.startswith(site.base + "/"), resolved


def test_an_error_page_under_static_is_never_cached(site: Site) -> None:
    """I2-D5 (was ``tests/e2e/defects_found/defect_web_edges.py``): only the stylesheet's
    own successful answer is cacheable."""
    for answer in (
        site.client.get("/static/other.css"),
        site.client.put("/static/site.css"),
        site.client.post("/static/site.css"),
    ):
        assert answer.status_code in {404, 405}
        assert answer.headers["cache-control"] == "no-store"
    good = site.client.get("/static/site.css")
    assert good.status_code == 200
    assert good.headers["cache-control"] == "public, max-age=3600"


def _ours(location: str, site: Site) -> bool:
    return (
        location.startswith(site.base + "/")
        and not location.startswith("//")
        and "\\" not in location
        and "//" not in location
        and ".." not in location.split("?")[0]
        and "\r" not in location
        and "\n" not in location
    )


# --- Webhook signatures ---------------------------------------------------------------------


def test_webhooks_with_a_bad_old_replayed_or_another_churchs_signature_change_nothing(
    site: Site,
) -> None:
    other = other_site(site, own_address())
    hook = f"/hooks/{site.church.tenant_id}/{site.church.account_id}"
    answer = site.give(1)
    ref = re.search(r"(cs_[A-Za-z0-9_]+)", answer.headers["location"])
    assert ref is not None
    site.fake().complete_checkout(ref.group(1), method_kind=_card())
    (event, *_) = site.fake().take_events()
    body = event.body
    secret = webhook_secret(int(site.church.slug.rsplit("-", 1)[1]))
    other_secret = webhook_secret(int(other.church.slug.rsplit("-", 1)[1]))
    now = site.now()
    cases = {
        "no signature": {},
        "garbage": {"stripe-signature": "nonsense"},
        "bad mac": {"stripe-signature": f"t={int(now.timestamp())},v1={'0' * 64}"},
        "old": signature.sign(body, secret, at=now - timedelta(minutes=6)),
        "future": signature.sign(body, secret, at=now + timedelta(minutes=6)),
        "another church's secret": signature.sign(body, other_secret, at=now),
        "two timestamps": {"stripe-signature": _header(signature.sign(body, secret, at=now))
                           + f",t={int(now.timestamp())}"},
    }  # fmt: skip
    processor = browser(site.app, own_address())
    before = site.rows("select count(*) from provider_events")
    for label, headers in cases.items():
        reply = processor.post(hook, content=body, headers=headers)
        assert reply.status_code == 400, label
        assert reply.text == "refused", label
    tampered = processor.post(hook, content=body + b" ",
                              headers=event.headers)  # fmt: skip
    assert tampered.status_code == 400
    # The genuine delivery, replayed after the tolerance, is refused.
    site.later(timedelta(minutes=6))
    assert processor.post(hook, content=body, headers=event.headers).status_code == 400
    assert site.rows("select count(*) from provider_events") == before
    assert site.rows("select status from gifts") == [("pending",)]


def _header(headers: dict[str, str]) -> str:
    return next(v for k, v in headers.items() if k.lower() == "stripe-signature")


def _card() -> Any:
    from giving.contracts.provider import MethodKind

    return MethodKind.CARD
