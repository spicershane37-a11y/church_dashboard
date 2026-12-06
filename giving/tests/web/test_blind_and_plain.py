# SPDX-License-Identifier: AGPL-3.0-or-later
"""Blind giving across every church screen, and plain, accessible pages.

* Walk every GET route of the church screens (read from the app's route table) as each role
  that is not the steward, with one, two or three givers who gave different amounts: no page
  shows any one gift's amount, a giver's name, email or number. Only the steward's logged
  look-up may (``test_church_people``). A deposit from fewer givers than the church's
  threshold (one gift, two gifts) shows its bank total only: no fund row (which would be the
  one gift), no fees and no corrections (join note item 5).
* Every template and every word module: no em dash, no script, no inline style; every form
  field has a label; headings go in order; every page says its wording is a DRAFT.
"""

from __future__ import annotations

import itertools
import re
from pathlib import Path

import pytest

from giving.contracts.authz import Role
from giving.contracts.provider import MethodKind
from giving.web import wording
from giving.web.app import route_table
from giving.web.context import TEMPLATES
from tests.fixtures.factories import giver_email, giver_name
from tests.web.support import Site

AMOUNTS = ("71.13", "82.27", "93.41")
PARTIALS = frozenset({"base.html", "reason.html", "ack_code.html", "qr.html"})


@pytest.mark.db
@pytest.mark.parametrize("givers_in_deposit", [1, 2, 3])
@pytest.mark.parametrize("role", [Role.OFFICER, Role.BOOKKEEPER, Role.LEADER])
def test_no_church_screen_shows_what_one_person_gave(
    site: Site, role: Role, givers_in_deposit: int
) -> None:
    for n, amount in enumerate(AMOUNTS[:givers_in_deposit], start=1):
        site.paid_gift(n, amount=amount)
    payout = site.payout()
    site.publish_totals()  # the totals job: a snapshot, then each ready deposit decided
    givers = [str(g) for (g,) in site.rows("select id from givers")]
    viewer = site.person(40 + len(role.value), role)
    viewer.fresh_code()
    pages = [
        path.replace("{slug}", site.church.slug).replace("{payout}", payout)
        for method, path in route_table(site.app)
        if method == "GET"
        and path.startswith("/c/{slug}/church")
        and "{" not in path.replace("{slug}", "").replace("{payout}", "")
    ]
    assert len(pages) > 12
    shown = 0
    for path in pages:
        page = viewer.client.get(path)
        if page.status_code == 200:
            shown += 1
        for secret in (*AMOUNTS, *givers, *(giver_name(n) for n in (1, 2, 3)),
                       *(giver_email(n) for n in (1, 2, 3))):  # fmt: skip
            assert secret not in page.text, (role, path, secret)
            assert secret not in page.headers.get("location", ""), (role, path, secret)
        if path.endswith(f"/deposits/{payout}") and page.status_code == 200:
            small = givers_in_deposit < 3  # the default threshold
            assert ("only its total is shown" in page.text) is small
            assert ("Processing fees" in page.text) is not small
            assert ("General Fund" in page.text) is not small
    assert shown >= 3


@pytest.mark.db
def test_a_payment_that_is_no_gift_is_not_shown_to_officers(site: Site) -> None:
    """A second payment for one gift (two tabs) is one giver's money but no gift's: its line
    keeps the deposit open, and the explain screen still never shows it (decision 13)."""
    answer = site.give(1, amount="64.37")
    found = re.search(r"(cs_[A-Za-z0-9_]+)", answer.headers["location"])
    assert found is not None
    site.fake().complete_checkout(found.group(1), method_kind=MethodKind.CARD, pay_twice=True)
    ((gift_id,),) = site.rows("select id::text from gifts")
    site.client.get(f"{site.base}/give/return/{gift_id}")  # the giver comes back: recorded
    for n in (2, 3, 4):  # enough other givers that the deposit would be big enough
        site.paid_gift(n, amount=AMOUNTS[n - 2])
    payout = site.payout()
    site.publish_totals()
    # The gift's own charge line is the gift's; the second payment's is no gift's (join
    # note item 9: without the return page, the gift was never recorded, so no line was).
    lines = site.rows(
        "select l.gift_id::text, g.payment_ref = l.payment_ref from payout_lines l"
        " join payouts p on p.id = l.payout_id left join gifts g on g.id = l.gift_id"
        " where l.category = 'charge' and p.reconcile_status = 'mismatch' order by 1 nulls last"
    )
    assert (gift_id, True) in lines
    assert lines[-1] == (None, None)  # exactly one line no gift explains
    assert [line for line in lines if line[0] is None] == [(None, None)]
    site.sign_in_officer()
    site.step_up()
    page = site.client.get(f"{site.base}/church/explain")
    assert page.status_code == 200
    assert "64.37" not in page.text
    assert "A charge line" not in page.text
    # The end-to-end tester's leak: the deposit showed the second payment as "not yet
    # explained". It is never decided (money no gift explains): total only, and a flag.
    page = site.client.get(f"{site.base}/church/deposits/{payout}")
    assert page.status_code == 200
    assert "only its total is shown" in page.text
    assert "not explained yet" in page.text
    assert "64.37" not in page.text
    assert "Not yet explained" not in page.text


def template_texts() -> dict[str, str]:
    return {p.name: p.read_text(encoding="utf-8") for p in sorted(TEMPLATES.glob("*.html"))}


def test_no_page_or_word_has_an_em_dash_a_script_or_an_inline_style() -> None:
    words = Path(wording.__file__).read_text(encoding="utf-8")
    for name, text in {**template_texts(), "wording.py": words}.items():
        assert chr(0x2014) not in text, name  # em dash
        assert chr(0x2013) not in text, name  # en dash
        assert "<script" not in text, name
        assert "style=" not in text, name


def test_every_form_field_has_a_label_and_headings_go_in_order() -> None:
    for name, text in template_texts().items():
        for field in re.findall(r"<(?:input|select|textarea)\b[^>]*>", text):
            if 'type="hidden"' in field:
                continue
            found = re.search(r'id="([^"]+)"', field)
            if found is None:  # then it must sit inside its own <label>...</label>
                wrapped = re.findall(r"<label[^>]*>.*?</label>", text, flags=re.DOTALL)
                assert any(field in label for label in wrapped), (name, field)
                continue
            assert f'for="{found.group(1)}"' in text, (name, field)
        levels = [int(h) for h in re.findall(r"<h([1-6])", text)]
        for before, after in itertools.pairwise(levels):
            assert after <= before + 1, name
        assert "<h1" not in text or name == "base.html", name  # one h1, from the base


def test_every_page_is_marked_draft_and_in_english() -> None:
    texts = template_texts()
    base = texts["base.html"]
    assert "{{ draft_line }}" in base
    assert '<html lang="en">' in base
    for name, text in texts.items():
        if name not in PARTIALS:
            assert text.startswith('{% extends "base.html" %}'), name
