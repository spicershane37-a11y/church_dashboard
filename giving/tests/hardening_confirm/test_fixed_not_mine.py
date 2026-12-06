# SPDX-License-Identifier: AGPL-3.0-or-later
"""CONFIRM N5 (MEDIUM): an outsider makes a real giver block their OWN card, and stop their
own repeating gift, by giving one small gift in the giver's name.

A giver who gives signed out (the ordinary way) has every gift ``unconfirmed`` until they
answer. "This was not me" on ANY gift blocks every saved method of the giver that no
CONFIRMED gift uses (``web.routes.claims._UNCLAIMED_METHODS``): the giver's own card, saved
with their own unconfirmed monthly gift, is blocked along with the outsider's. Their own monthly
gift is then blocked at its next date (``payment_method_blocked`` to the giver, ``gift_skipped``
to the officers). The giver did exactly what the receipt asked.

Not collected (``defect_*``): fails while the defect stands."""

from __future__ import annotations

import re

import pytest

from giving.contracts.email import ClaimLink, claim_mac
from giving.contracts.provider import MethodKind
from tests.web.support import Site, browser, csrf_of

pytestmark = pytest.mark.db


def _paid(site: Site, n: int, **changes: str) -> str:
    answer = site.give(n, **changes)
    ref = re.search(r"(cs_[A-Za-z0-9_]+)", answer.headers["location"])
    assert ref is not None, answer.text
    site.fake().complete_checkout(ref.group(1), method_kind=MethodKind.CARD)
    ((gift_id,),) = site.rows("select id::text from gifts where checkout_ref = %s", ref.group(1))
    assert "Thank you" in site.client.get(f"{site.base}/give/return/{gift_id}").text
    return str(gift_id)


def test_not_mine_on_an_outsiders_gift_leaves_the_givers_own_card_alone(site: Site) -> None:
    own = _paid(site, 5, frequency="monthly")  # Vera's own monthly gift, given signed out
    ((schedule, method),) = site.rows(
        "select schedule_id::text, payment_method_id::text from gifts where id = %s", own
    )
    if method is None:
        ((method,),) = site.rows(
            "select payment_method_id::text from schedules where id = %s", schedule
        )
    outsider = _paid(site, 5, name="Someone Else FAKE", amount="5.00")  # in Vera's name
    ((claim,),) = site.rows("select id::text from gift_claims where gift_id = %s", outsider)
    mac = claim_mac(site.stack.vault, site.church.tenant_id, claim, ClaimLink.NOT_MINE)
    link = f"{site.base}/claim/{claim}/not-mine/{mac}"
    reader = browser(site.app, ("203.0.113.250", 1))
    answer = reader.post(link, data={"csrf": csrf_of(reader.get(link))})
    assert answer.status_code == 200
    ((status,),) = site.rows("select status from payment_methods where id = %s", method)
    assert status == "active", (
        "Vera said an outsider's $5 gift was not hers, and her own card (her own monthly gift)"
        " was blocked"
    )
