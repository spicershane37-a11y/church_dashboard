# SPDX-License-Identifier: AGPL-3.0-or-later
"""Gifts given under someone else's address (R3 F6; ``givers.claims``, migration 0011), on the
real stack with the web app, the processor's page (``FakeProvider``) and the real outbox.

R3's scenario: an outsider sets up a monthly gift using Alice's email address and their own
card. Before this fix Alice's Manage My Giving listed the schedule and the card, Alice raised
it to $900 a month on the outsider's card, and the gifts were on her year-end statement.
Now the gift is charged and receipted to Alice's address with a "This was not me" link; her
page asks "Is this yours?"; she cannot change, pause or stop it; it is not on her statement;
"This was not me" stops it, blocks the card and tells the officers without an amount.

Removal proofs (``join-A-B.md``): each named protection was removed in a scratch copy and
these tests failed."""

from __future__ import annotations

import re
from datetime import timedelta

import psycopg
import pytest

from giving.contracts.provider import MethodKind
from giving.web import wording
from tests.fixtures.factories import giver_email, giver_name
from tests.web.support import Site

pytestmark = pytest.mark.db

ALICE = 1
OUTSIDER_NAME = giver_name(99)
_LINKS = re.compile(r"(/c/[a-z0-9-]+/claim/[0-9a-f-]{36}/(?:confirm|not-mine)/[0-9a-f]{64})")


def _monthly(site: Site, n: int, **changes: str) -> tuple[str, str]:
    """Someone starts a monthly card gift under giver ``n``'s address (first gift today) and
    pays on the processor's page. Returns the schedule and the first gift."""
    answer = site.give(n, frequency="monthly", **changes)
    ref = re.search(r"(cs_[A-Za-z0-9_]+)", answer.headers["location"])
    assert ref is not None, answer.text
    site.fake().complete_checkout(ref.group(1), method_kind=MethodKind.CARD)
    ((gift_id, schedule_id),) = site.rows(
        "select id::text, schedule_id::text from gifts where checkout_ref = %s", ref.group(1)
    )
    assert "Thank you" in site.client.get(f"{site.base}/give/return/{gift_id}").text
    return str(schedule_id), str(gift_id)


def _links(site: Site) -> dict[str, str]:
    """The claim links in the mail sent so far, by answer."""
    found: dict[str, str] = {}
    for link in _LINKS.findall(site.run_mail()):
        found[link.split("/")[5]] = link
    return found


def _claim(site: Site, schedule_id: str) -> tuple[str, str]:
    ((claim, status),) = site.rows(
        "select id::text, status from gift_claims where schedule_id = %s", schedule_id
    )
    return str(claim), str(status)


def _statement_gifts(site: Site, giver_id: str) -> list[str]:
    with site.tx() as conn:
        lines = site.stack.ledger.statement_lines(conn, giver_id, site.now().year)  # type: ignore[arg-type]
    return [str(line.gift_id) for line in lines]


def _giver_of(site: Site, gift_id: str) -> str:
    ((giver,),) = site.rows("select giver_id::text from gifts where id = %s", gift_id)
    return str(giver)


def test_an_outsider_cannot_raise_alices_gift_and_it_is_not_on_her_statement(site: Site) -> None:
    """The R3 scenario, end to end."""
    own = site.paid_gift(ALICE)  # Alice's own gift, given signed out like most gifts
    assert site.confirm_gifts(ALICE) == 1  # she confirms it
    site.client.cookies.clear()
    schedule, first = _monthly(site, ALICE, name=OUTSIDER_NAME)  # the outsider, Alice's address
    claim, status = _claim(site, schedule)
    assert status == "unconfirmed"
    alice = _giver_of(site, first)
    assert alice == _giver_of(site, own)

    # The receipt went to Alice's address with both links, the plain "This was not me" one.
    mail = site.run_mail()
    assert f"This was not me: https://giving.example.test{_links(site)['not-mine']}" in mail
    assert "confirm" in _links(site)

    # Alice's page asks; it does not list the gift as hers, nor offer the outsider's card.
    site.sign_in_giver(ALICE)
    page = site.client.get(f"{site.base}/manage").text
    assert "Is this yours?" in page
    assert f"/manage/claims/{claim}/confirm" in page
    assert f"/manage/schedules/{schedule}/change" not in page
    assert "Card ending" not in page  # her own gift saved no card; the outsider's is hidden

    # She cannot raise it, move it, pause it or stop it: every such page is "not found".
    for path in ("change", "pause", "cancel", "resume"):
        tried = (
            site.client.get(f"{site.base}/manage/schedules/{schedule}/change")
            if path == "change"
            else site.post(f"{site.base}/manage/schedules/{schedule}/{path}")
        )
        assert tried.status_code == 404, path
    raised = site.post(
        f"{site.base}/manage/schedules/{schedule}/change/confirm",
        {"amount": "900.00", "method": "", "cover_fee": "", "day": "", "shown": "00"},
    )
    assert raised.status_code == 404
    assert site.rows("select amount_cents, status from schedules where id = %s", schedule) == [
        (5000, "active")
    ]

    # Her statement has her own gift and not the outsider's.
    assert _statement_gifts(site, alice) == [own]

    # "This was not me", from the receipt: a page with a button, then the answer.
    link = _links(site)["not-mine"]
    shown = site.client.get(link)
    assert shown.status_code == 200
    assert wording.CLAIM_BUTTON["not-mine"] in shown.text
    assert _claim(site, schedule)[1] == "unconfirmed"  # opening the page changes nothing
    done = site.post(link)
    assert done.status_code == 200
    assert wording.CLAIM_DONE["not-mine"].replace("'", "&#39;") in done.text
    assert _claim(site, schedule)[1] == "not_mine"
    assert site.rows("select status from schedules where id = %s", schedule) == [("cancelled",)]
    ((method,),) = site.rows("select payment_method_id::text from schedules where id = %s",
                             schedule)  # fmt: skip
    assert site.rows("select status from payment_methods where id = %s", method) == [("blocked",)]
    # The officers are told, with no amount; the record names the claim, not a person.
    alert = site.rows(
        "select dedupe_key from outbox_emails where dedupe_key like %s",
        "officer_alert:gift_not_mine:%",
    )
    assert len(alert) == len(site.rows("select 1 from user_roles where role = 'officer'"))
    officer_mail = site.run_mail().split("Giving alert: A gift was not given")[1]
    assert "$" not in officer_mail.split("Sign in to see more")[0]
    assert [a[:3] for a in site.audited("gift.claim_not_mine")] == [("done", "gift_claim", claim)]

    # Gone from her page for good; still not on her statement; a second answer does nothing.
    page = site.client.get(f"{site.base}/manage").text
    assert "Is this yours?" not in page
    assert f"/manage/schedules/{schedule}" not in page
    assert _statement_gifts(site, alice) == [own]
    again = site.post(link)
    assert wording.CLAIM_ANSWERED in again.text
    confirm = _links(site)["confirm"]
    assert wording.CLAIM_ANSWERED in site.client.get(confirm).text


def test_confirming_makes_it_the_givers_own(site: Site) -> None:
    schedule, first = _monthly(site, ALICE)
    alice = _giver_of(site, first)
    assert _statement_gifts(site, alice) == []
    site.sign_in_giver(ALICE)
    assert site.client.get(f"{site.base}/manage/schedules/{schedule}/change").status_code == 404
    claim, _ = _claim(site, schedule)
    answered = site.post(f"{site.base}/manage/claims/{claim}/confirm")
    assert answered.status_code == 303
    assert _claim(site, schedule)[1] == "confirmed"
    page = site.client.get(f"{site.base}/manage").text
    assert "Is this yours?" not in page
    assert f"/manage/schedules/{schedule}/change" in page
    assert "Card ending" in page
    assert site.client.get(f"{site.base}/manage/schedules/{schedule}/change").status_code == 200
    assert _statement_gifts(site, alice) == [first]
    assert [a[:3] for a in site.audited("gift.claim_confirmed")] == [("done", "gift_claim", claim)]


def test_confirming_from_the_receipt_needs_no_sign_in(site: Site) -> None:
    gift = site.paid_gift(ALICE)
    links = _links(site)
    assert set(links) == {"confirm", "not-mine"}
    assert site.post(links["confirm"]).status_code == 200
    assert _statement_gifts(site, _giver_of(site, gift)) == [gift]
    # The other link of the same receipt now answers nothing.
    assert wording.CLAIM_ANSWERED in site.post(links["not-mine"]).text
    assert site.rows("select status from gift_claims") == [("confirmed",)]


def test_a_gift_given_signed_in_under_ones_own_address_is_confirmed_at_once(site: Site) -> None:
    site.paid_gift(ALICE)
    site.confirm_gifts(ALICE)
    sent = len(_LINKS.findall(site.run_mail()))
    schedule, first = _monthly(site, ALICE)  # still signed in as Alice
    assert _claim(site, schedule)[1] == "confirmed"
    assert first in _statement_gifts(site, _giver_of(site, first))
    assert len(_LINKS.findall(site.run_mail())) == sent  # its emails carry no claim links
    # Signed in as Alice but giving under Bob's address: Bob is asked.
    other, _ = _monthly(site, 2)
    assert _claim(site, other)[1] == "unconfirmed"


def test_a_link_answers_only_its_own_claim_and_its_own_answer(site: Site) -> None:
    site.paid_gift(ALICE)
    links = _links(site)
    confirm = links["confirm"]
    claim, mac = confirm.split("/")[4], confirm.split("/")[6]
    for wrong in (
        confirm.replace(mac, "0" * 64),  # not the service's proof
        f"{site.base}/claim/{claim}/not-mine/{mac}",  # the confirm proof used to disown
        f"{site.base}/claim/{claim}/keep/{mac}",  # no such answer
        f"{site.base}/claim/not-an-id/confirm/{mac}",
        f"{site.base}/claim/00000000-0000-0000-0000-000000000000/confirm/{mac}",
    ):
        assert site.client.get(wrong).status_code == 404, wrong
        assert site.post(wrong).status_code == 404, wrong
    assert site.rows("select status from gift_claims") == [("unconfirmed",)]


def test_another_givers_question_is_not_found(site: Site) -> None:
    site.paid_gift(ALICE)  # so Alice can sign in
    schedule, _ = _monthly(site, 2)
    claim, _ = _claim(site, schedule)
    site.sign_in_giver(ALICE)
    for answer in ("confirm", "not-mine"):
        assert site.post(f"{site.base}/manage/claims/{claim}/{answer}").status_code == 404
    assert site.post(f"{site.base}/manage/claims/{claim}/maybe").status_code == 404
    assert site.post(f"{site.base}/manage/claims/nonsense/confirm").status_code == 404
    site.client.cookies.clear()  # signed out
    assert site.post(f"{site.base}/manage/claims/{claim}/confirm").status_code == 404
    assert _claim(site, schedule)[1] == "unconfirmed"


def test_an_answered_question_cannot_be_answered_again_on_the_page(site: Site) -> None:
    schedule, _ = _monthly(site, ALICE)
    claim, _ = _claim(site, schedule)
    site.sign_in_giver(ALICE)
    assert site.post(f"{site.base}/manage/claims/{claim}/not-mine").status_code == 303
    assert site.post(f"{site.base}/manage/claims/{claim}/confirm").status_code == 404
    assert _claim(site, schedule)[1] == "not_mine"


def test_the_database_keeps_each_answer_once(site: Site) -> None:
    schedule, _ = _monthly(site, ALICE)
    claim, _ = _claim(site, schedule)
    with site.tx() as conn:
        conn.execute(
            "update gift_claims set status = 'confirmed', decided_at = %s, decided_by = 'link'"
            " where id = %s",
            (site.now(), claim),
        )
    for sql in (
        "update gift_claims set status = 'not_mine' where id = %s",
        "update gift_claims set created_at = created_at - interval '1 day' where id = %s",
        "delete from gift_claims where id = %s",
    ):
        with pytest.raises(psycopg.Error), site.tx() as conn:
            conn.execute(sql, (claim,) * sql.count("%s"))
    with pytest.raises(psycopg.Error), site.tx() as conn:  # an answer needs its time and way
        conn.execute(
            "insert into gift_claims (tenant_id, giver_id, schedule_id, status, created_at)"
            " select tenant_id, giver_id, id, 'confirmed', now() from schedules where id = %s",
            (schedule,),
        )


def test_the_claim_is_written_with_the_gift(site: Site) -> None:
    """Every gift the give page starts has its claim, in the same transaction: a one-time
    gift its own, a repeating gift its schedule's."""
    once = site.paid_gift(ALICE)
    schedule, first = _monthly(site, 2)
    assert site.rows("select gift_id::text, schedule_id from gift_claims where gift_id = %s",
                     once) == [(once, None)]  # fmt: skip
    assert site.rows("select count(*) from gift_claims where gift_id = %s", first) == [(0,)]
    assert _claim(site, schedule)[1] == "unconfirmed"
    assert giver_email(ALICE) not in str(site.rows("select * from gift_claims"))


def test_a_one_time_gift_that_was_not_theirs_stops_nothing_else(site: Site) -> None:
    """'This was not me' for a one-time gift: nothing repeats, so nothing is stopped; the
    officers are still told; the giver's own confirmed gifts are untouched."""
    own = site.confirmed_gift(ALICE)
    other = site.paid_gift(ALICE, name=OUTSIDER_NAME)
    ((claim,),) = site.rows("select id::text from gift_claims where gift_id = %s", other)
    site.sign_in_giver(ALICE)
    assert site.post(f"{site.base}/manage/claims/{claim}/not-mine").status_code == 303
    assert site.audited("gift.claim_not_mine")[0][:3] == ("done", "gift_claim", str(claim))
    ((stopped,),) = site.rows(
        "select data::jsonb ->> 'stopped' from audit_log where action = 'gift.claim_not_mine'"
    )
    assert stopped == "false"
    assert _statement_gifts(site, _giver_of(site, own)) == [own]


def test_a_repeating_gift_whose_set_up_was_never_finished_is_not_asked_about(
    site: Site,
) -> None:
    site.paid_gift(ALICE)  # so Alice can sign in
    start = (site.now() + timedelta(days=10)).date().isoformat()
    answer = site.give(ALICE, frequency="monthly", start=start, name=OUTSIDER_NAME)
    assert answer.status_code == 303  # sent to the processor's set-up page, never finished
    assert site.rows("select count(*) from gift_claims where schedule_id is not null") == [(1,)]
    site.sign_in_giver(ALICE)
    page = site.client.get(f"{site.base}/manage").text
    assert page.count("/manage/claims/") == 2  # only the one-time gift's two answers


def test_two_gifts_that_were_not_theirs_each_stop_and_block_once(site: Site) -> None:
    """Two repeating gifts set up under Alice's address by someone else, both disowned: each
    stops, each card is blocked once (a card already blocked is left as it is)."""
    first, _ = _monthly(site, ALICE, name=OUTSIDER_NAME)
    second, _ = _monthly(site, ALICE, name=OUTSIDER_NAME, fund=str(site.fund_id), amount="7.00")
    site.sign_in_giver(ALICE)
    for schedule in (first, second):
        claim, _ = _claim(site, schedule)
        assert site.post(f"{site.base}/manage/claims/{claim}/not-mine").status_code == 303
    assert site.rows("select distinct status from schedules") == [("cancelled",)]
    assert site.rows("select distinct status from payment_methods") == [("blocked",)]
