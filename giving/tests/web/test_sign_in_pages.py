# SPDX-License-Identifier: AGPL-3.0-or-later
"""Signing in on the real stack: links for givers and church users, the same reply whether or
not the address is known, a link's page that uses nothing, authenticator codes with the
five-code lock, step-up, signing out and sessions that end (decisions 20 to 22, 25)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from giving.contracts.auth import (
    GIVER_SESSION_LIFETIME,
    SESSION_COOKIE,
    SESSION_IDLE_LIMIT,
    TOTP_FAILURES_BEFORE_LOCK,
)
from giving.contracts.ratelimit import RATE_LIMITS, LimitPurpose
from giving.web import wording
from tests.fixtures.factories import giver_email, user_email
from tests.fixtures.real_stack import ready_church
from tests.web.support import Site, csrf_of

pytestmark = pytest.mark.db


def officer_email(site: Site) -> str:
    return user_email(int(site.church.slug.rsplit("-", 1)[1]))


def gave(site: Site, n: int = 1) -> None:
    """Giver ``n`` exists (they started a gift)."""
    assert site.give(n).status_code == 303


def test_a_known_and_an_unknown_address_get_the_same_reply(site: Site) -> None:
    gave(site)
    known = site.post(f"{site.base}/sign-in", {"email": giver_email(1)})
    unknown = site.post(f"{site.base}/sign-in", {"email": giver_email(2)})
    assert known.status_code == unknown.status_code == 200
    assert wording.LINK_SENT in known.text
    assert known.text.replace(csrf_of(known), "") == unknown.text.replace(csrf_of(unknown), "")
    assert site.rows("select count(*) from sign_in_requests") == [(2,)]


def test_an_address_that_is_not_one_is_asked_again(site: Site) -> None:
    page = site.post(f"{site.base}/sign-in", {"email": "nonsense"})
    assert page.status_code == 400
    assert "Please type your email address." in page.text
    assert site.rows("select count(*) from sign_in_requests") == [(0,)]


def test_opening_a_links_page_uses_nothing_and_its_button_signs_in(site: Site) -> None:
    gave(site)
    site.post(f"{site.base}/sign-in", {"email": giver_email(1)})
    link = site.last_link()
    for _ in range(3):  # a mail scanner, a preview, the giver: nothing is used
        page = site.client.get(link)
        assert page.status_code == 200
        assert "Sign me in" in page.text
    assert site.rows("select count(*) from login_tokens where used_at is not null") == [(0,)]
    answer = site.use_link(link)
    assert answer.status_code == 303
    assert answer.headers["location"] == f"{site.base}/manage"
    cookie = answer.headers["set-cookie"]
    for part in ("HttpOnly", "Secure", "SameSite=lax", f"Path={site.base}"):
        assert part.lower() in cookie.lower()
    assert "Manage My Giving" in site.client.get(f"{site.base}/manage").text
    again = site.use_link(link)
    assert again.status_code == 404  # used once


def test_a_link_of_the_wrong_kind_or_shape_is_not_found(site: Site) -> None:
    gave(site)
    site.post(f"{site.base}/sign-in", {"email": giver_email(1)})
    link = site.last_link()
    assert site.use_link(link.replace("/giver/", "/user/")).status_code == 404
    assert site.client.get(link.replace("/giver/", "/someone/")).status_code == 404
    assert site.post(f"{site.base}/sign-in/someone", {"token": "x"}).status_code == 404


def test_using_links_is_limited_per_address(site: Site) -> None:
    limit = RATE_LIMITS[LimitPurpose.SIGN_IN_ATTEMPT_PER_ADDRESS].max_hits
    for _ in range(limit):
        assert site.post(f"{site.base}/sign-in/giver", {"token": "A" * 43}).status_code == 404
    assert site.post(f"{site.base}/sign-in/giver", {"token": "A" * 43}).status_code == 429


def test_an_officer_signs_in_with_link_and_code_and_sees_the_church_screens(site: Site) -> None:
    assert site.client.get(f"{site.base}/church").status_code == 404  # not signed in
    site.post(f"{site.base}/church/sign-in", {"email": officer_email(site)})
    answer = site.use_link(site.last_link())
    assert answer.headers["location"] == f"{site.base}/church/code"
    assert site.client.get(f"{site.base}/church").status_code == 404  # no code yet
    assert "authenticator" in site.client.get(f"{site.base}/church/code").text
    site.later(timedelta(seconds=31))
    confirmed = site.post(f"{site.base}/church/code", {"code": site.officer_code()})
    assert confirmed.status_code == 303
    assert confirmed.headers["location"] == f"{site.base}/church"
    home = site.client.get(f"{site.base}/church")
    assert home.status_code == 200
    assert "officer" in home.text


def test_a_wrong_code_counts_and_five_lock_the_person(site: Site) -> None:
    site.post(f"{site.base}/church/sign-in", {"email": officer_email(site)})
    site.use_link(site.last_link())
    for _ in range(TOTP_FAILURES_BEFORE_LOCK):
        page = site.post(f"{site.base}/church/code", {"code": "000000"})
        assert page.status_code == 400
        assert wording.CODE_REFUSED in page.text
    assert site.rows("select totp_locked_until is not null from users") == [(True,)]
    site.later(timedelta(seconds=31))
    refused = site.post(f"{site.base}/church/code", {"code": site.officer_code()})
    assert refused.status_code == 400  # locked: even the right code is refused


def test_a_new_person_sets_up_their_authenticator_once(site: Site) -> None:
    site.sign_in_officer()
    site.step_up()
    page = site.post(
        f"{site.base}/church/people",
        {"name": "Test User 900", "email": "user900@example.test", "role": "leader"},
    )
    assert page.status_code == 303
    newcomer = Site(**{**site.__dict__, "client": type(site.client)(
        site.app, base_url=str(site.client.base_url), client=("203.0.113.10", 1),
        follow_redirects=False,
    )})  # fmt: skip
    newcomer.post(f"{site.base}/church/sign-in", {"email": "user900@example.test"})
    newcomer.use_link(newcomer.last_link())
    enrolled = newcomer.post(f"{site.base}/church/enrol")
    assert enrolled.status_code == 200
    assert "otpauth://" in enrolled.text
    from urllib.parse import parse_qs, urlparse

    from giving.auth import totp

    uri = enrolled.text.split("<pre>", 1)[1].split("</pre>", 1)[0].replace("&amp;", "&")
    secret = parse_qs(urlparse(uri).query)["secret"][0]
    # The QR code is drawn on our own page (inline SVG): it holds exactly this address, no
    # image or script comes from anywhere, the strict policy is unchanged, and the key is
    # still shown as text to type by hand.
    from giving.web import qr
    from tests.web.test_qr import read

    picture = qr.drawing(uri)
    assert f'd="{picture.path}"' in enrolled.text
    assert f'viewBox="0 0 {picture.size} {picture.size}"' in enrolled.text
    assert 'role="img"' in enrolled.text
    assert read(qr.encode(uri)) == uri
    assert "<img" not in enrolled.text
    assert "<script" not in enrolled.text
    assert enrolled.headers["content-security-policy"] == (
        "default-src 'none'; style-src 'self'; img-src 'self'; form-action 'self';"
        " frame-ancestors 'none'; base-uri 'none'"
    )
    assert " ".join(secret[i : i + 4] for i in range(0, len(secret), 4)) in enrolled.text
    assert enrolled.headers["cache-control"] == "no-store"
    site.later(timedelta(seconds=31))
    code = totp.code_for(secret, totp.step_at(site.now()))
    assert newcomer.post(f"{site.base}/church/code", {"code": code}).status_code == 303
    assert newcomer.client.get(f"{site.base}/church").status_code == 200


def test_setting_up_again_is_refused_once_an_authenticator_works(site: Site) -> None:
    site.post(f"{site.base}/church/sign-in", {"email": officer_email(site)})
    site.use_link(site.last_link())
    page = site.post(f"{site.base}/church/enrol")
    assert "already set up" in page.text


def test_step_up_returns_to_the_page_that_asked_and_nowhere_else(site: Site) -> None:
    site.sign_in_officer()
    site.later(timedelta(minutes=11))  # the code is no longer fresh
    asked = site.client.get(f"{site.base}/church/settings")
    assert asked.status_code == 303
    assert (
        asked.headers["location"] == f"{site.base}/church/step-up?next={site.base}/church/settings"
    )
    page = site.client.get(asked.headers["location"])
    assert wording.STEP_UP_NEEDED in page.text
    site.later(timedelta(seconds=31))
    back = site.post(
        f"{site.base}/church/step-up",
        {"code": site.officer_code(), "next": f"{site.base}/church/settings"},
    )
    assert back.headers["location"] == f"{site.base}/church/settings"
    assert site.client.get(f"{site.base}/church/settings").status_code == 200
    for elsewhere in ("https://evil.example.test/", f"{site.base}/church//x", "/c/other/church/x"):
        site.later(timedelta(seconds=31))
        answer = site.post(
            f"{site.base}/church/step-up", {"code": site.officer_code(), "next": elsewhere}
        )
        assert answer.headers["location"] == f"{site.base}/church"


def test_a_wrong_step_up_code_is_refused(site: Site) -> None:
    site.sign_in_officer()
    page = site.post(f"{site.base}/church/step-up", {"code": "123456", "next": ""})
    assert page.status_code == 400
    assert wording.CODE_REFUSED in page.text


def test_signing_out_ends_the_session(site: Site) -> None:
    gave(site)
    site.sign_in_giver()
    assert "Your gifts" in site.client.get(f"{site.base}/manage").text
    answer = site.post(f"{site.base}/sign-out")
    assert answer.status_code == 303
    assert SESSION_COOKIE in answer.headers["set-cookie"]
    assert "Your gifts" not in site.client.get(f"{site.base}/manage").text
    assert site.rows("select count(*) from sessions where revoked_at is null") == [(0,)]


def test_signing_out_with_no_session_is_harmless(site: Site) -> None:
    assert site.post(f"{site.base}/sign-out").status_code == 303


def test_a_givers_session_ends_after_its_lifetime(site: Site) -> None:
    gave(site)
    site.sign_in_giver()
    site.later(GIVER_SESSION_LIFETIME + timedelta(minutes=1))
    page = site.client.get(f"{site.base}/manage")
    assert "Send me a sign-in link" in page.text


def test_an_officers_session_ends_when_idle(site: Site) -> None:
    site.sign_in_officer()
    site.later(SESSION_IDLE_LIMIT + timedelta(minutes=1))
    assert site.client.get(f"{site.base}/church").status_code == 404


def test_the_church_sign_in_page_asks_for_an_address(site: Site) -> None:
    page = site.client.get(f"{site.base}/church/sign-in")
    assert page.status_code == 200
    assert f'action="{site.base}/church/sign-in"' in page.text


def test_links_for_one_address_are_limited_across_churches(site: Site) -> None:
    """Five a church (P09's own limit) at two churches is ten: the eleventh, at a third church,
    is counted by the limit across churches and queues nothing, with the same reply."""
    per_church = RATE_LIMITS[LimitPurpose.SIGN_IN_LINK_PER_EMAIL].max_hits
    across = RATE_LIMITS[LimitPurpose.SIGN_IN_LINK_PER_EMAIL_ALL_CHURCHES].max_hits
    churches = [site.church, ready_church(site.stack), ready_church(site.stack)]
    assert per_church * 2 == across
    for church in churches[:2]:
        for _ in range(per_church):
            page = site.post(f"/c/{church.slug}/sign-in", {"email": giver_email(9)})
            assert wording.LINK_SENT in page.text
    last = churches[2]
    page = site.post(f"/c/{last.slug}/sign-in", {"email": giver_email(9)})
    assert wording.LINK_SENT in page.text  # the same words whatever happened
    assert site.rows("select count(*) from sign_in_requests") == [(per_church,)]
    with site.tx(last.tenant_id) as conn:
        assert conn.execute("select count(*) from sign_in_requests").fetchone() == (0,)


def test_a_givers_session_opens_no_church_screen(site: Site) -> None:
    gave(site)
    site.sign_in_giver()
    for path in ("/church", "/church/totals", "/church/settings"):
        page = site.client.get(site.base + path)
        assert page.status_code == 404
        assert wording.NOT_FOUND in page.text
