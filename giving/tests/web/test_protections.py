# SPDX-License-Identifier: AGPL-3.0-or-later
"""The protections every route has, checked against **the app's own route table**, so a route
added later is checked too (S3):

* every state-changing form refuses a missing or wrong anti-forgery field and a post from
  another site;
* every response carries the security headers, error pages included;
* every private route without a session of this church, and every route of a church that does
  not exist, is the same plain "not found";
* a session of one church opens nothing at another, and one church's record ids are "not
  found" at another;
* errors show no stack trace and no giver data, and nothing a giver typed reaches the log.
"""

from __future__ import annotations

import logging
import re
from typing import Any

import pytest

from giving.web import wording
from giving.web.app import plain_page, route_table
from giving.web.forms import csrf_for
from giving.web.middleware import CONTENT_SECURITY_POLICY, SECURITY_HEADERS
from tests.fixtures.factories import giver_email, giver_name
from tests.fixtures.real_stack import ready_church
from tests.web.support import Site, browser, csrf_of

pytestmark = pytest.mark.db

PUBLIC: frozenset[tuple[str, str]] = frozenset(
    {
        ("GET", "/health"),
        ("GET", "/ready"),
        ("GET", "/static/site.css"),
        ("POST", "/hooks/{tenant_id}/{account_id}"),
        (
            "GET",
            "/practice/pay/{tenant_id}/{account_id}/{checkout_ref}",
        ),  # practice mode only (ops.trial)
        ("POST", "/practice/pay/{tenant_id}/{account_id}/{checkout_ref}"),
        ("GET", "/c/{slug}/give"),
        ("POST", "/c/{slug}/give/review"),
        ("POST", "/c/{slug}/give/edit"),
        ("POST", "/c/{slug}/give/start"),
        ("GET", "/c/{slug}/give/return/{reference}"),
        ("GET", "/c/{slug}/give/cancelled/{reference}"),
        ("GET", "/c/{slug}/manage"),
        ("GET", "/c/{slug}/sign-in"),
        ("POST", "/c/{slug}/sign-in"),
        ("GET", "/c/{slug}/church/sign-in"),
        ("POST", "/c/{slug}/church/sign-in"),
        ("GET", "/c/{slug}/sign-in/{kind}/{token}"),
        ("POST", "/c/{slug}/sign-in/{kind}"),
        ("GET", "/c/{slug}/church/code"),
        ("POST", "/c/{slug}/church/code"),
        ("POST", "/c/{slug}/church/enrol"),
        ("GET", "/c/{slug}/church/step-up"),
        ("POST", "/c/{slug}/church/step-up"),
        ("POST", "/c/{slug}/sign-out"),
        # The "Stop this change" link (migration 0012; CONFIRM N1, N2): no session by design,
        # the same page and the same answer whatever the token, rate limited
        # (tests/hardening_confirm/test_fixed_second_person.py).
        ("GET", "/c/{slug}/stop/{token}"),
        ("POST", "/c/{slug}/stop/{token}"),
    }
)
"""Routes anyone may use. Every other route is private: a test below proves each one is "not
found" without a session of the church. A new route is private unless listed here."""

NO_FORM: frozenset[str] = frozenset({"/hooks/{tenant_id}/{account_id}"})
"""The one POST without a form: the processor's webhook, authenticated by its signature."""

ID = "00000000-0000-4000-8000-000000000000"
NOT_FOUND = plain_page(404).decode()


def routes(app: Any) -> list[tuple[str, str]]:
    found = route_table(app)
    assert len(found) > 40  # the route table is really read
    return found


def concrete(path: str, slug: str) -> str:
    values = {"slug": slug, "kind": "giver", "token": "A" * 43, "part": "profile"}
    return re.sub(r"\{(\w+)\}", lambda m: values.get(m.group(1), ID), path)


def call(site: Site, method: str, path: str, data: dict[str, str] | None = None) -> Any:
    if method == "GET":
        return site.client.get(path)
    return site.client.post(path, data=data)


# --- Anti-forgery -------------------------------------------------------------------------------


def test_every_form_refuses_a_missing_or_wrong_token_or_another_site(site: Site) -> None:
    good = site.csrf()
    before = site.rows("select count(*) from audit_log")
    posts = [p for m, p in routes(site.app) if m == "POST" and p not in NO_FORM]
    assert len(posts) > 25
    for path in posts:
        url = concrete(path, site.church.slug)
        for data, headers in (
            ({}, {}),
            ({"csrf": "forged"}, {}),
            ({"csrf": good + "x"}, {}),
            ({"csrf": good}, {"origin": "https://evil.example.test"}),
            ({"csrf": good}, {"sec-fetch-site": "cross-site"}),
        ):
            answer = site.client.post(url, data=data, headers=headers)
            assert answer.status_code == 403, (path, data, headers)
            assert wording.FORM_REFUSED in answer.text
    assert site.rows("select count(*) from audit_log") == before


def test_a_token_from_another_browser_does_not_fit(site: Site) -> None:
    other = browser(site.app, ("198.51.100.30", 1))
    theirs = csrf_of(other.get(f"{site.base}/sign-in"))
    site.csrf()  # this browser has its own cookie
    answer = site.client.post(f"{site.base}/sign-in", data={"csrf": theirs, "email": "x"})
    assert answer.status_code == 403


def test_a_form_with_no_cookie_is_refused_whatever_its_field(site: Site) -> None:
    """Without the browser's cookie there is nothing for the field to match, even the MAC of
    an empty cookie (which the server never hands out)."""
    stranger = browser(site.app, ("198.51.100.32", 1))
    field = csrf_for(site.stack.vault, "")
    answer = stranger.post(f"{site.base}/sign-in", data={"csrf": field, "email": "x"})
    assert answer.status_code == 403


def test_a_form_with_files_or_too_many_fields_is_refused(site: Site) -> None:
    good = site.csrf()
    answer = site.client.post(
        f"{site.base}/sign-in", data={"csrf": good}, files={"f": ("a.txt", b"x")}
    )
    assert answer.status_code == 403
    many = {f"f{n}": "x" for n in range(70)}
    assert site.client.post(f"{site.base}/sign-in", data={"csrf": good, **many}).status_code == 403


def test_the_anti_forgery_cookie_is_strict_and_hidden_from_script(site: Site) -> None:
    fresh = browser(site.app, ("198.51.100.31", 1))
    cookie = fresh.get(f"{site.base}/sign-in").headers["set-cookie"].lower()
    for part in ("giving_csrf=", "httponly", "secure", "samesite=strict", "path=/"):
        assert part in cookie
    assert "set-cookie" not in fresh.get(f"{site.base}/sign-in").headers  # kept, not renewed


# --- Headers -----------------------------------------------------------------------------------


EXPECTED_HEADERS = {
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
"""Written out here, not read from the module, so removing one there fails here (R7)."""


def assert_headers(answer: Any, *, cache: str = "no-store") -> None:
    assert dict(SECURITY_HEADERS) == EXPECTED_HEADERS
    for name, value in EXPECTED_HEADERS.items():
        assert answer.headers[name] == value, name
    assert answer.headers["cache-control"] == cache
    assert re.fullmatch(r"[0-9a-f]{16}", answer.headers["x-request-id"])


def test_every_route_answers_with_the_security_headers(site: Site) -> None:
    site.sign_in_officer()
    good = site.csrf()
    for method, path in routes(site.app):
        url = concrete(path, site.church.slug)
        answer = call(site, method, url, {"csrf": good})
        cache = "public, max-age=3600" if path.startswith("/static/") else "no-store"
        assert_headers(answer, cache=cache)
    assert_headers(site.client.get("/no/such/page"))
    assert_headers(site.client.delete(f"{site.base}/give"))
    assert "script-src" not in CONTENT_SECURITY_POLICY  # default-src 'none': no script at all
    assert "'unsafe-inline'" not in CONTENT_SECURITY_POLICY


def test_pages_carry_no_script_and_no_inline_style(site: Site) -> None:
    site.sign_in_officer()
    site.step_up()
    for path in ("/give", "/manage", "/church", "/church/settings", "/church/people"):
        text = site.client.get(site.base + path).text
        assert "<script" not in text
        assert "style=" not in text
        assert "<label" in text or "<a " in text


# --- Not found, the same everywhere ------------------------------------------------------------


def test_every_route_of_a_church_that_does_not_exist_is_not_found(site: Site) -> None:
    good = site.csrf()
    for method, path in routes(site.app):
        if "{slug}" not in path:
            continue
        answer = call(site, method, concrete(path, "no-such-church"), {"csrf": good})
        assert answer.status_code == 404, (method, path)
        assert answer.text == NOT_FOUND


def test_every_private_route_without_a_session_is_not_found(site: Site) -> None:
    good = site.csrf()
    private = [(m, p) for m, p in routes(site.app) if (m, p) not in PUBLIC]
    assert len(private) > 25
    for method, path in private:
        answer = call(site, method, concrete(path, site.church.slug), {"csrf": good})
        assert answer.status_code == 404, (method, path)
        assert answer.text == NOT_FOUND


def test_a_session_of_one_church_opens_nothing_at_another(site: Site) -> None:
    other = ready_church(site.stack)
    site.paid_gift(1)
    site.sign_in_officer()
    site.step_up()
    good = site.csrf()
    private = [(m, p) for m, p in routes(site.app) if (m, p) not in PUBLIC]
    for method, path in private:
        answer = call(site, method, concrete(path, other.slug), {"csrf": good})
        assert answer.status_code == 404, (method, path)
        assert answer.text == NOT_FOUND
    # The browser's cookie is sent only under this church's own address.
    assert site.client.cookies.get("giving_session") is not None
    jar = [c for c in site.client.cookies.jar if c.name == "giving_session"]
    assert [c.path for c in jar] == [site.base]


def test_one_churchs_records_are_not_found_at_another(site: Site) -> None:
    from tests.web.test_manage_pages import monthly_gift

    schedule_id = monthly_gift(site, 1)
    payout = site.payout()
    other_church = ready_church(site.stack)
    with site.tx(other_church.tenant_id) as conn:
        other_fund = site.stack.ledger.create_fund(
            conn, name="General", description=None, at=site.now()
        )
    from tests.web.support import Site as SiteType

    other = SiteType(
        stack=site.stack, church=other_church, fund_id=other_fund, app=site.app,
        client=browser(site.app, ("198.51.100.40", 1)),
    )  # fmt: skip
    monthly_gift(other, 1)  # the same person gives at the other church too
    other.sign_in_giver(1)
    for path in (
        f"/manage/schedules/{schedule_id}/change",
        f"/manage/statements/{schedule_id}",
    ):
        answer = other.client.get(other.base + path)
        assert answer.status_code == 404
        assert answer.text == NOT_FOUND
    assert other.post(f"{other.base}/manage/schedules/{schedule_id}/cancel").text == NOT_FOUND
    other.sign_in_officer()
    for path in (f"/church/deposits/{payout}",):
        assert other.client.get(other.base + path).text == NOT_FOUND
    ((status,),) = site.rows("select status from schedules where id = %s", schedule_id)
    assert status == "active"


# --- Safe errors and quiet logs ----------------------------------------------------------------


def test_an_unexpected_error_is_a_plain_page_and_one_quiet_log_line(
    site: Site, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(*args: object, **kwargs: object) -> object:
        raise RuntimeError(f"{giver_email(1)} {giver_name(1)} 5000")

    monkeypatch.setattr(site.stack.ledger, "list_funds", broken)
    with caplog.at_level(logging.DEBUG):
        page = site.client.get(f"{site.base}/give")
    assert page.status_code == 500
    assert page.text == plain_page(500).decode()
    assert_headers(page)
    logged = caplog.text
    assert "RuntimeError" in logged
    for secret in (giver_email(1), giver_name(1), "5000", "Traceback"):
        assert secret not in logged
        assert secret not in page.text


def test_a_whole_visit_leaves_no_giver_data_or_secret_in_the_log(
    site: Site, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        site.paid_gift(1)
        site.sign_in_giver(1)
        site.client.get(f"{site.base}/manage")
        site.sign_in_officer()
        site.step_up()
        for path in ("/church/totals", "/church/deposits", "/church/audit", "/church/people"):
            site.client.get(site.base + path)
    logged = "\n".join(
        r.getMessage() for r in caplog.records if not r.name.startswith(("httpx", "asyncio"))
    )  # the program's log, not the test client's
    links = re.findall(r"/sign-in/(?:giver|user)/([A-Za-z0-9_-]+)", site.stack.sent.getvalue())
    secrets_seen = [
        giver_email(1), giver_name(1), "$50.00", "5000", "whsec_", "rk_test_",
        *links, *(c.value for c in site.client.cookies.jar),
    ]  # fmt: skip
    for secret in secrets_seen:
        assert secret not in logged, secret
    assert "/c/{slug}/sign-in/{kind}/{token}" in logged  # the pattern, never the address


def test_a_body_that_is_too_large_is_refused_before_it_is_read(site: Site) -> None:
    good = site.csrf()
    big = site.client.post(f"{site.base}/sign-in", data={"csrf": good, "email": "x" * 70_000})
    assert big.status_code == 413
    assert_headers(big)
    assert big.text == plain_page(413).decode()
