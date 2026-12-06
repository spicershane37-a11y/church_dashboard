# SPDX-License-Identifier: AGPL-3.0-or-later
"""Manage My Giving on the real stack: a giver sees only their own gifts, repeating gifts and
statements; pauses, starts again, stops and changes their own repeating gift (the new
permission shown first and stored as shown); another giver's records are "not found"."""

from __future__ import annotations

import re
from datetime import datetime, timedelta

import pytest

from giving.checkout.service import REVIEW_AGAIN
from giving.contracts.provider import MethodKind
from giving.core.clock import UTC
from giving.web import wording
from tests.fixtures.factories import giver_name
from tests.web.support import Site, browser

pytestmark = pytest.mark.db

NOT_FOUND = wording.NOT_FOUND


def monthly_gift(site: Site, n: int = 1) -> str:
    """Giver ``n`` starts a monthly card gift (first gift today) and pays on the page."""
    answer = site.give(n, frequency="monthly")  # first gift today
    ref = re.search(r"(cs_[A-Za-z0-9_]+)", answer.headers["location"])
    assert ref is not None
    fake = site.stack.fakes.get(site.church.tenant_id, site.church.account_id)
    fake.complete_checkout(ref.group(1), method_kind=MethodKind.CARD)
    ((gift_id, schedule_id),) = site.rows(
        "select id, schedule_id::text from gifts where checkout_ref = %s", ref.group(1)
    )
    assert "Thank you" in site.client.get(f"{site.base}/give/return/{gift_id}").text
    return schedule_id


def status_of(site: Site, schedule_id: str) -> str:
    ((status,),) = site.rows("select status from schedules where id = %s", schedule_id)
    return str(status)


def test_signed_out_manage_is_the_sign_in_page(site: Site) -> None:
    page = site.client.get(f"{site.base}/manage")
    assert page.status_code == 200
    assert "Send me a sign-in link" in page.text


def test_a_giver_sees_their_own_gifts_and_repeating_gifts(site: Site) -> None:
    schedule_id = monthly_gift(site)
    site.sign_in_giver()
    page = site.client.get(f"{site.base}/manage")
    assert page.status_code == 200
    assert "General Fund" in page.text
    assert "$50.00" in page.text
    assert "Every month" in page.text
    assert "Card ending" in page.text
    assert "Received" in page.text
    assert f"/manage/schedules/{schedule_id}/change" in page.text
    assert "No statements yet" in page.text


def test_a_giver_with_nothing_yet_sees_a_plain_page(site: Site) -> None:
    assert site.give().status_code == 303
    site.sign_in_giver()
    page = site.client.get(f"{site.base}/manage")
    assert "You have no repeating gifts." in page.text


def test_pause_start_again_and_stop_a_repeating_gift(site: Site) -> None:
    schedule_id = monthly_gift(site)
    site.sign_in_giver()
    for what, status in (("pause", "paused"), ("resume", "active"), ("cancel", "cancelled")):
        answer = site.post(f"{site.base}/manage/schedules/{schedule_id}/{what}")
        assert answer.status_code == 303
        assert answer.headers["location"] == f"{site.base}/manage?done=1"
        assert status_of(site, schedule_id) == status
    assert wording.SAVED in site.client.get(f"{site.base}/manage?done=1").text
    actions = site.rows(
        "select data::text from audit_log where action = 'schedule.changed' order by seq"
    )
    assert [a[0].count(schedule_id) for a in actions] == [1, 1, 1]
    assert site.post(f"{site.base}/manage/schedules/{schedule_id}/explode").status_code == 404


def test_changing_the_amount_shows_the_new_permission_first(site: Site) -> None:
    schedule_id = monthly_gift(site)
    site.sign_in_giver()
    form = site.client.get(f"{site.base}/manage/schedules/{schedule_id}/change")
    assert form.status_code == 200
    assert 'value="$50.00"' in form.text
    method = re.search(r'<option value="([0-9a-f-]+)"', form.text)
    assert method is not None
    values = {"amount": "70.00", "method": method.group(1), "cover_fee": "yes"}
    review = site.post(f"{site.base}/manage/schedules/{schedule_id}/change/review", values)
    assert review.status_code == 200
    assert "DRAFT WORDING" in review.text
    assert giver_name(1) not in review.text  # the change wording names no giver
    shown = re.search(r'name="shown" value="([0-9a-f]+)"', review.text)
    assert shown is not None
    done = site.post(
        f"{site.base}/manage/schedules/{schedule_id}/change/confirm",
        {**values, "shown": shown.group(1)},
    )
    assert done.status_code == 303
    rows = site.rows(
        "select amount_cents, fee_cover_cents from schedules where id = %s", schedule_id
    )
    assert rows[0][0] == 7000
    assert rows[0][1] > 0


def test_a_change_confirmed_with_other_wording_is_reviewed_again(site: Site) -> None:
    schedule_id = monthly_gift(site)
    site.sign_in_giver()
    form = site.client.get(f"{site.base}/manage/schedules/{schedule_id}/change")
    method = re.search(r'<option value="([0-9a-f-]+)"', form.text)
    assert method is not None
    values = {"amount": "70.00", "method": method.group(1), "cover_fee": ""}
    for shown in ("00" * 32, "not hex"):
        page = site.post(
            f"{site.base}/manage/schedules/{schedule_id}/change/confirm", {**values, "shown": shown}
        )
        assert page.status_code == 200
        assert REVIEW_AGAIN in page.text
    rows = site.rows("select amount_cents from schedules where id = %s", schedule_id)
    assert rows == [(5000,)]


@pytest.mark.parametrize(
    ("values", "words"),
    [
        ({"amount": "lots", "method": "", "cover_fee": ""}, "Please type the amount"),
        ({"amount": "70", "method": "not-mine", "cover_fee": ""}, "Please choose one of your"),
        ({"amount": "1", "method": "<first>", "cover_fee": ""}, "between the smallest"),
    ],
)
def test_a_change_that_is_not_right_is_asked_again(
    site: Site, values: dict[str, str], words: str
) -> None:
    schedule_id = monthly_gift(site)
    site.sign_in_giver()
    form = site.client.get(f"{site.base}/manage/schedules/{schedule_id}/change")
    method = re.search(r'<option value="([0-9a-f-]+)"', form.text)
    assert method is not None
    values = {k: method.group(1) if v == "<first>" else v for k, v in values.items()}
    page = site.post(f"{site.base}/manage/schedules/{schedule_id}/change/review", values)
    assert page.status_code == 400
    assert words in page.text


def test_another_givers_repeating_gift_is_not_found(site: Site) -> None:
    theirs = monthly_gift(site, 2)
    monthly_gift(site, 1)
    site.sign_in_giver(1)
    for path in (f"/manage/schedules/{theirs}/change", "/manage/schedules/not-an-id/change"):
        page = site.client.get(site.base + path)
        assert page.status_code == 404
        assert NOT_FOUND in page.text
    assert site.post(f"{site.base}/manage/schedules/{theirs}/cancel").status_code == 404
    assert status_of(site, theirs) == "active"


def test_without_a_givers_session_every_private_page_is_not_found(site: Site) -> None:
    schedule_id = monthly_gift(site)
    stranger = browser(site.app, ("198.51.100.20", 1))
    assert stranger.get(f"{site.base}/manage/schedules/{schedule_id}/change").status_code == 404
    assert stranger.get(f"{site.base}/manage/statements/{schedule_id}").status_code == 404
    site.sign_in_officer()  # a church user is not a giver
    assert site.client.get(f"{site.base}/manage/schedules/{schedule_id}/change").status_code == 404
    assert "Send me a sign-in link" in site.client.get(f"{site.base}/manage").text


def test_a_giver_downloads_their_own_statement_and_no_one_elses(site: Site) -> None:
    monthly_gift(site, 1)
    monthly_gift(site, 2)
    site.stack.clock.set(datetime(2027, 1, 5, 12, tzinfo=UTC))
    with site.tx() as conn:
        site.stack.statements.issue_year(conn, 2026, vault=site.stack.vault, at=site.now())
    site.sign_in_giver(1)
    page = site.client.get(f"{site.base}/manage")
    assert "Statement for 2026" in page.text
    link = re.search(r'href="([^"]+/manage/statements/[0-9a-f-]+)"', page.text)
    assert link is not None
    download = site.client.get(link.group(1))
    assert download.status_code == 200
    assert download.headers["content-disposition"] == 'attachment; filename="statement-2026.txt"'
    assert giver_name(1) in download.text
    assert giver_name(2) not in download.text
    theirs = site.rows(
        "select s.id from statements s where s.giver_id <> ("
        " select giver_id from statements where id = %s)",
        link.group(1).rsplit("/", 1)[1],
    )
    assert site.client.get(f"{site.base}/manage/statements/{theirs[0][0]}").status_code == 404
    assert site.client.get(f"{site.base}/manage/statements/nonsense").status_code == 404
    assert site.client.get(f"{site.base}/manage/statements/{theirs[0][0]}0").status_code == 404


def test_the_manage_page_is_never_stored_by_a_browser(site: Site) -> None:
    monthly_gift(site)
    site.sign_in_giver()
    page = site.client.get(f"{site.base}/manage")
    assert page.headers["cache-control"] == "no-store"
    site.later(timedelta(days=1))
