# SPDX-License-Identifier: AGPL-3.0-or-later
"""Odd input on every route (I2 item 7, method and parameter tampering): every route of the
route table, as a signed-in officer with a fresh code and as a signed-in giver, with odd
values in every address part, every query parameter a page reads and every form field a page
posts. No answer may be the "broken" 500 page: odd input is refused plainly (400, 404, 409)
or shown back as a problem, never an unhandled error.
"""

from __future__ import annotations

import re
from typing import Any

import pytest

from giving.web.app import plain_page, route_table
from tests.e2e.support import own_address
from tests.fixtures.real_stack import RealStack
from tests.separation.support import same_browser
from tests.web.support import Site, browser, make_site

pytestmark = pytest.mark.db

BROKEN = plain_page(500).decode()
ODD = [
    "", "0", "-1", "99999999999999999999999", "1e309", "NaN", "9999-12", "0000-00",
    "2026-13", "../..", "%00", "\x00", "a" * 300, "<script>", "' or 1=1 --", "‮",
    "00000000-0000-0000-0000-000000000000", "ffffffff-ffff-ffff-ffff-ffffffffffff",
]  # fmt: skip
QUERY = ("year", "after", "next", "done", "session_id")
FIELDS = ("amount", "fund", "frequency", "start", "method", "cover_fee", "name", "email",
          "token", "code", "next", "reason", "note", "giver", "month", "on", "pct", "fixed",
          "status", "giving", "recurring", "mail", "role", "threshold", "signoffs", "min",
          "max", "ceiling", "key", "secret", "processor", "mode", "shown", "legal_name",
          "address", "contact_email", "website", "phone", "tax_id", "display_name")  # fmt: skip


def fill(path: str, slug: str, value: str) -> str:
    from urllib.parse import quote

    return re.sub(
        r"\{(\w+)\}", lambda m: slug if m.group(1) == "slug" else quote(value, safe=""), path
    )


@pytest.fixture
def people(real_stack: RealStack) -> tuple[Site, Site]:
    site = make_site(real_stack)
    site.client = browser(site.app, own_address())
    site.paid_gift(1)
    giver = same_browser(site, own_address())
    giver.sign_in_giver(1)
    site.sign_in_officer()
    site.step_up()
    return site, giver


SKIPPED = frozenset(
    {
        ("POST", "/hooks/{tenant_id}/{account_id}"),  # bodies, not forms: test_edges
        ("POST", "/c/{slug}/sign-out"),  # would end the walk's own session
        ("POST", "/c/{slug}/church/code"),  # odd codes would lock the officer (decision 21)
        ("POST", "/c/{slug}/church/step-up"),
        ("POST", "/c/{slug}/church/enrol"),
        ("POST", "/c/{slug}/church/status"),  # would close the church for the rest of the walk
    }
)


DEFECTS = frozenset(
    {
        ("POST", "/c/{slug}/church/funds", "\x00"),  # I2-D7
        ("POST", "/c/{slug}/church/sign-off", "9999-12"),  # I2-D8
    }
)
"""The two found here, left out so the rest still guards: each is a failing test in
``tests/e2e/defects_found/defect_odd_input.py``."""


def test_no_odd_value_anywhere_breaks_a_page(people: tuple[Site, Site]) -> None:
    broken: list[tuple[Any, ...]] = []
    for who in people:
        good = who.csrf()
        for method, path in route_table(who.app):
            if (method, path) in SKIPPED:
                continue
            for value in ODD:
                if (method, path, value) in DEFECTS:
                    continue
                url = fill(path, who.church.slug, value)
                query = dict.fromkeys(QUERY, value)
                if method == "GET":
                    answer = who.client.get(url, params=query)
                else:
                    form = {"csrf": good, **dict.fromkeys(FIELDS, value)}
                    answer = who.client.post(url, data=form, params=query)
                if answer.status_code >= 500 and answer.status_code != 503:
                    broken.append((method, path, repr(value)[:40], answer.status_code))
                if answer.text == BROKEN:
                    broken.append((method, path, repr(value)[:40], "the broken page"))
    assert broken == [], "\n".join(map(str, broken))
    officer, giver = people
    assert officer.client.get(f"{officer.base}/church").status_code == 200  # not vacuous
    assert "Your gifts" in giver.client.get(f"{giver.base}/manage").text
