# SPDX-License-Identifier: AGPL-3.0-or-later
"""CONFIRM N5 (MEDIUM): an outsider makes a real giver block their OWN card, and stop their
own repeating gift, by giving one small gift in the giver's name.

A giver who gives signed out (the ordinary way) has every gift ``unconfirmed`` until they
answer. "This was not me" on ANY gift blocks every saved method of the giver that no
CONFIRMED gift uses (``web.routes.claims._UNCLAIMED_METHODS``): the giver's own card, saved
with their own unconfirmed monthly gift, is blocked along with the outsider's. Their own monthly
gift is then blocked at its next date (``payment_method_blocked`` to the giver, ``gift_skipped``
to the officers). The giver did exactly what the receipt asked.

Fixed (fix-confirm item 6): "This was not me" stops and detaches only that gift or repeating
gift, and blocks only the method that gift itself used, only if nothing of the giver's own
ever used it. Gifts nobody signed in for are limited per address a day, and the year-end
statement says plainly how many gifts wait for confirmation and how to confirm them. Was
``defect_not_mine.py``."""

from __future__ import annotations

import re
from datetime import timedelta

import pytest

from giving.contracts.email import ClaimLink, claim_mac
from giving.contracts.provider import MethodKind
from giving.contracts.vault import Sealed, SealPurpose, place
from giving.vault import open_sealed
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
    # Her own monthly gift goes on, though she never confirmed it either.
    assert site.rows("select status from schedules where id = %s", schedule) == [("active",)]


def test_not_mine_blocks_the_disowned_gifts_own_card_only(site: Site) -> None:
    """An outsider's monthly gift on their own card, under Vera's address: disowned, it stops
    and its card is blocked. Vera's own card, confirmed, is untouched."""
    own = _paid(site, 5, frequency="monthly")
    site.confirm_by_link(own)
    ((own_method,),) = site.rows(
        "select s.payment_method_id::text from schedules s join gifts g on g.schedule_id = s.id"
        " where g.id = %s", own
    )  # fmt: skip
    outsider = _paid(site, 5, frequency="monthly", name="Someone Else FAKE", amount="9.00")
    ((schedule, method),) = site.rows(
        "select s.id::text, s.payment_method_id::text from schedules s join gifts g"
        " on g.schedule_id = s.id where g.id = %s", outsider
    )  # fmt: skip
    assert method != own_method
    ((claim,),) = site.rows("select id::text from gift_claims where schedule_id = %s", schedule)
    mac = claim_mac(site.stack.vault, site.church.tenant_id, claim, ClaimLink.NOT_MINE)
    link = f"{site.base}/claim/{claim}/not-mine/{mac}"
    reader = browser(site.app, ("203.0.113.250", 1))
    assert reader.post(link, data={"csrf": csrf_of(reader.get(link))}).status_code == 200
    assert site.rows("select status from schedules where id = %s", schedule) == [("cancelled",)]
    assert site.rows("select status from payment_methods where id = %s", method) == [("blocked",)]
    assert site.rows("select status from payment_methods where id = %s", own_method) == [
        ("active",)
    ]


def test_gifts_nobody_signed_in_for_are_limited_per_address(site: Site) -> None:
    for _ in range(10):  # an hour apart, so the limit per network address never bites
        assert site.give(7).status_code == 303
        site.later(timedelta(minutes=61))
    assert site.give(7).status_code == 429  # an eleventh receipt to that inbox today: no
    assert site.give(8).status_code == 303  # another address is not affected
    site.later(timedelta(hours=14))
    assert site.give(7).status_code == 303  # a day on, it may again


def test_the_statement_says_which_gifts_wait_for_confirmation(site: Site) -> None:
    confirmed = site.confirmed_gift(5)
    _paid(site, 5, amount="12.00")  # given signed out, never confirmed
    ((giver,),) = site.rows("select giver_id from gifts where id = %s", confirmed)
    year = site.now().year
    with site.tx() as conn:
        prepared = site.stack.statements.prepare(
            conn, giver, year, vault=site.stack.vault, at=site.now()
        )
        assert prepared is not None
        ((sealed,),) = conn.execute(
            "select content_sealed from statements where id = %s", (prepared.statement_id,)
        ).fetchall()
        text = open_sealed(
            Sealed.decode(bytes(sealed)), tenant_id=site.church.tenant_id,
            purpose=SealPurpose.STATEMENT_CONTENT, vault=site.stack.vault, conn=conn,
            bind=place(SealPurpose.STATEMENT_CONTENT, prepared.statement_id),
        ).decode()  # fmt: skip
    assert "Waiting for you: 1 gift given using your email address" in text
    assert "/manage" in text
    assert "Total: $50.00 (1 gift)." in text
