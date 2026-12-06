# SPDX-License-Identifier: AGPL-3.0-or-later
"""The give page, the review step, the start of a gift and the pages the processor sends the
giver back to, on the real stack (R6) with ``FakeProvider``."""

from __future__ import annotations

import html
import re
from datetime import date

import pytest

from giving.checkout.service import REVIEW_AGAIN
from giving.contracts.fake_provider import Fault
from giving.contracts.provider import MethodKind
from giving.contracts.ratelimit import RATE_LIMITS, LimitPurpose
from giving.contracts.settings import Features
from giving.contracts.vault import Sealed, SealPurpose, place
from giving.vault import open_sealed
from giving.web import wording
from tests.web.support import Site, browser

pytestmark = pytest.mark.db


def gift_rows(site: Site) -> list[tuple[str, int]]:
    return [(str(s), int(t)) for s, t in site.rows("select status, total_cents from gifts")]


def processor_ref(location: str) -> str:
    found = re.search(r"(cs_[A-Za-z0-9_]+)", location)
    assert found is not None, location
    return found.group(1)


def test_the_give_page_shows_the_churchs_funds_and_bank_first(site: Site) -> None:
    page = site.client.get(f"{site.base}/give")
    assert page.status_code == 200
    assert "General Fund" in page.text
    assert page.text.index('value="bank"') < page.text.index('value="card"')
    assert "Every month" in page.text
    assert 'name="cover_fee"' in page.text
    assert wording.SWITCHED_OFF not in page.text


def test_a_one_time_card_gift_goes_to_the_processor_and_comes_back_with_thanks(
    site: Site,
) -> None:
    answer = site.give()
    assert answer.status_code == 303
    location = answer.headers["location"]
    assert location.startswith("https://")
    assert gift_rows(site) == [("pending", 5000)]
    ((gift_id,),) = site.rows("select id from gifts")
    back = site.client.get(f"{site.base}/give/return/{gift_id}?session_id=cs_FAKE_HINT")
    assert back.status_code == 200
    assert "Not finished yet" in back.text  # the giver has not paid on the processor's page
    fake = site.stack.fakes.get(site.church.tenant_id, site.church.account_id)
    fake.complete_checkout(processor_ref(location), method_kind=MethodKind.CARD)
    back = site.client.get(f"{site.base}/give/return/{gift_id}")
    assert "<h1>Thank you</h1>" in back.text
    assert "$50.00" not in back.text  # the return page shows no amount (anyone may open it)
    assert gift_rows(site) == [("succeeded", 5000)]


def test_the_return_page_says_nothing_for_an_unknown_or_bad_reference(site: Site) -> None:
    for reference in ("00000000-0000-4000-8000-000000000000", "not-an-id"):
        page = site.client.get(f"{site.base}/give/return/{reference}")
        assert page.status_code == 200
        assert "Nothing to show" in page.text


def test_the_cancel_page_says_nothing_was_taken(site: Site) -> None:
    page = site.client.get(f"{site.base}/give/cancelled/anything")
    assert page.status_code == 200
    assert "Nothing was taken" in page.text


def test_covering_the_fee_shows_the_exact_extra_before_anything_is_written(site: Site) -> None:
    page = site.post(f"{site.base}/give/review", site.gift_form(cover_fee="yes"))
    assert page.status_code == 200
    assert "You chose to add about $1.80" in page.text  # fee_cover_cents at the standard rate
    assert "The total is $51.80" in page.text
    assert site.rows("select count(*) from gifts") == [(0,)]
    assert site.give(cover_fee="yes").status_code == 303
    assert gift_rows(site) == [("pending", 5180)]


def test_a_repeating_gift_shows_its_permission_and_stores_exactly_that(site: Site) -> None:
    page = site.post(
        f"{site.base}/give/review",
        site.gift_form(frequency="monthly", method="bank", start="2026-12-01"),
    )
    assert "Your permission" in page.text
    assert "DRAFT WORDING" in page.text
    assert "I agree" in page.text
    answer = site.give(frequency="monthly", method="bank", start="2026-12-01")
    assert answer.status_code == 303
    assert site.rows("select status from schedules") == [("pending_setup",)]


def test_a_repeating_gift_with_other_wording_than_was_shown_is_reviewed_again(
    site: Site,
) -> None:
    form = {**site.reviewed(frequency="monthly", start="2026-12-01"), "shown": "00" * 32}
    page = site.post(f"{site.base}/give/start", form)
    assert page.status_code == 200
    assert REVIEW_AGAIN in page.text
    assert site.rows("select count(*) from schedules") == [(0,)]
    unreadable = {**form, "shown": "not hex"}
    assert REVIEW_AGAIN in site.post(f"{site.base}/give/start", unreadable).text


@pytest.mark.parametrize(
    ("changes", "words"),
    [
        ({"amount": "fifty"}, "Please type the amount in dollars"),
        ({"amount": "1.00"}, "between the smallest and largest"),
        ({"fund": "not-a-fund"}, "Please choose a fund and a way to pay"),
        ({"fund": "00000000-0000-4000-8000-000000000000"}, "Please choose a fund from the list"),
        ({"method": "cash"}, "Please choose a fund and a way to pay"),
        ({"frequency": "yearly"}, "Please choose how often"),
        ({"frequency": "monthly", "start": "soon"}, "Please choose how often"),
    ],
)
def test_the_review_step_refuses_what_is_not_right_in_plain_words(
    site: Site, changes: dict[str, str], words: str
) -> None:
    page = site.post(f"{site.base}/give/review", site.gift_form(**changes))
    assert page.status_code == 400
    assert words in page.text
    assert 'action="/c/' in page.text  # the give page again, filled in
    assert site.rows("select count(*) from gifts") == [(0,)]


def test_a_start_that_is_not_right_shows_the_give_page_again(site: Site) -> None:
    form = {**site.reviewed(), "amount": "1.00"}
    page = site.post(f"{site.base}/give/start", form)
    assert page.status_code == 400
    assert site.rows("select count(*) from gifts") == [(0,)]


def test_change_something_shows_the_give_page_filled_in(site: Site) -> None:
    page = site.post(f"{site.base}/give/edit", site.gift_form(amount="75.00"))
    assert page.status_code == 200
    assert 'value="75.00"' in page.text


def test_when_the_processor_cannot_open_its_page_nothing_is_taken(site: Site) -> None:
    fake = site.stack.fakes.get(site.church.tenant_id, site.church.account_id)
    fake.inject(Fault.CHECKOUT_CREATE_FAILS)
    page = site.give()
    assert page.status_code == 200
    assert wording.PROCESSOR_UNREACHABLE in page.text
    assert gift_rows(site) == [("cancelled", 5000)]


def test_giving_switched_off_is_said_plainly_and_nothing_starts(site: Site) -> None:
    form = site.reviewed()
    with site.tx() as conn:
        site.stack.tenancy.set_church_switches(conn, at=site.now(), giving_enabled=False)
    page = site.client.get(f"{site.base}/give")
    assert page.status_code == 503
    assert wording.SWITCHED_OFF in page.text
    assert site.post(f"{site.base}/give/start", form).status_code == 503
    assert site.rows("select count(*) from gifts") == [(0,)]


def test_a_church_offering_only_one_time_card_gifts(site: Site) -> None:
    with site.tx() as conn:
        site.stack.tenancy.update_settings(
            conn, at=site.now(), features=Features(recurring=False, bank=False, cover_fee=False)
        )
    page = site.client.get(f"{site.base}/give")
    assert 'value="bank"' not in page.text
    assert "Every month" not in page.text
    assert 'name="cover_fee"' not in page.text


def test_starting_gifts_is_limited_per_address(site: Site) -> None:
    limit = RATE_LIMITS[LimitPurpose.CHECKOUT_PER_ADDRESS].max_hits
    form = site.reviewed()
    for _ in range(limit):
        assert site.post(f"{site.base}/give/start", form).status_code == 303
    refused = site.post(f"{site.base}/give/start", form)
    assert refused.status_code == 429
    assert wording.TOO_MANY in refused.text
    other = browser(site.app, ("198.51.100.7", 50000))
    page = other.get(f"{site.base}/give")
    from tests.web.support import csrf_of

    # Another giver's address: this one's own limit (CONFIRM N5) is reached too.
    form = site.reviewed(2)
    assert (
        other.post(f"{site.base}/give/start", data={**form, "csrf": csrf_of(page)}).status_code
        == 303
    )


def test_the_return_page_is_limited_per_address(site: Site) -> None:
    limit = RATE_LIMITS[LimitPurpose.RETURN_PAGE_PER_ADDRESS].max_hits
    for _ in range(limit):
        assert site.client.get(f"{site.base}/give/return/x").status_code == 200
    assert site.client.get(f"{site.base}/give/return/x").status_code == 429


def test_the_give_page_dates_default_to_the_churchs_today(site: Site) -> None:
    page = site.client.get(f"{site.base}/give")
    assert f'value="{date(2026, 12, 1).isoformat()}"' in page.text


def test_what_a_giver_types_is_shown_as_text_never_as_markup(site: Site) -> None:
    page = site.post(f"{site.base}/give/edit", site.gift_form(name="<b>Test Giver</b>"))
    assert "&lt;b&gt;Test Giver&lt;/b&gt;" in page.text
    assert "<b>Test Giver</b>" not in page.text


@pytest.mark.parametrize("method", ["card", "bank"])
def test_the_stored_permission_is_the_text_the_page_showed_and_names_its_button(
    site: Site, method: str
) -> None:
    """Fix B item 6 (R4 finding 23): the permission recorded as the giver's agreement is the
    text shown on the review page, byte for byte, and it names the one button the giver
    pressed, with no box. Removal proof (fix-B.md): with the old "By ticking the box and
    pressing Start My Gift" wording this fails on the button and the box."""
    review = site.post(
        f"{site.base}/give/review",
        site.gift_form(frequency="monthly", method=method, start="2026-12-01", cover_fee="yes"),
    )
    assert review.status_code == 200
    button = re.search(r'<button type="submit">([^<]+)</button>', review.text)
    assert button is not None
    label = html.unescape(button.group(1))
    shown = re.search(r"<pre>(.*?)</pre>", review.text, re.S)
    assert shown is not None
    assert 'type="checkbox"' not in review.text
    answer = site.give(frequency="monthly", method=method, start="2026-12-01", cover_fee="yes")
    assert answer.status_code == 303
    with site.tx() as conn:
        ((row, sealed),) = conn.execute("select id, text_sealed from authorizations").fetchall()
        stored = open_sealed(
            Sealed.decode(bytes(sealed)), tenant_id=site.church.tenant_id,
            purpose=SealPurpose.AUTHORIZATION_TEXT, vault=site.stack.vault, conn=conn,
            bind=place(SealPurpose.AUTHORIZATION_TEXT, row),
        ).decode()  # fmt: skip
    assert stored == html.unescape(shown.group(1))
    assert f'pressing the button "{label}"' in stored
    assert "box" not in stored
    assert "Start My Gift" not in stored
    assert "All of it goes to the church" not in stored + review.text
    assert "the church receives about" in review.text
