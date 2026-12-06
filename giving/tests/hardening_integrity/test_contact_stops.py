# SPDX-License-Identifier: AGPL-3.0-or-later
"""CONFIRM-2 X7 (fix-integrity item 6): whoever reads the contact address could veto every
change of it and of the account, forever.

Now a stop from the contact address **pauses** a change (it is cancelled, and can be proposed
again). If the same change is stopped from the contact address three times, each time after
two officers who are not linked approved it, the third stop does not cancel it: it is held,
and takes effect 30 days after everyone was told so, with an email every week. An officer
can still stop it (by link or on the screen). A church with one officer cannot get there: its
changes are never approved by a second officer (the residual, ``security-model.md``)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from tests.hardening_confirm.conftest import open_change, propose_new_account, stop_links
from tests.hardening_integrity.conftest import run_job, second_officer
from tests.web.support import Site, browser, csrf_of

pytestmark = pytest.mark.db


def _stop(site: Site, link: str) -> None:
    reader = browser(site.app, ("198.51.100.30", 1))
    assert reader.post(link, data={"csrf": csrf_of(reader.get(link))}).status_code == 200


def _approved_round(site: Site, second: Site, account: str | None) -> tuple[str, str]:
    """The first officer proposes the account (again), the second approves; mail goes out.
    Returns (account, change)."""
    if account is None:
        account = propose_new_account(site)
    else:
        again = site.post(f"{site.base}/church/processor/{account}/activate")
        assert again.status_code in {200, 303}, again.text
    change, mode, _ = open_change(site)
    assert mode == "two_officer"
    second.fresh_code()
    second.post(f"{site.base}/church/changes/{change}/approve")
    site.run_mail()
    return account, change


@pytest.fixture
def two(site: Site) -> tuple[Site, Site]:
    second = second_officer(site)
    site.sign_in_officer()
    site.step_up()
    return site, second


def test_a_stop_from_the_contact_address_pauses_and_the_change_can_be_proposed_again(
    two: tuple[Site, Site],
) -> None:
    site, second = two
    account, change = _approved_round(site, second, None)
    _stop(site, stop_links(site)["contact"][-1])
    assert site.rows("select status, stopped_by from church_changes where id = %s", change) == [
        ("cancelled", "contact")
    ]
    assert site.rows(
        "select count(*) from outbox_emails where dedupe_key like %s",
        f"officer_alert:change_paused:{change}:%",
    ) != [(0,)]
    _, again = _approved_round(site, second, account)
    assert again != change
    assert site.rows("select status from church_changes where id = %s", again) == [("approved",)]


def test_the_third_stop_of_the_same_approved_change_holds_it_30_days_with_weekly_alerts(
    two: tuple[Site, Site],
) -> None:
    site, second = two
    account = None
    for _ in range(2):
        account, change = _approved_round(site, second, account)
        _stop(site, stop_links(site)["contact"][-1])
        assert site.rows("select status from church_changes where id = %s", change) == [
            ("cancelled",)
        ]
    account, change = _approved_round(site, second, account)
    _stop(site, stop_links(site)["contact"][-1])
    ((status, held),) = site.rows(
        "select status, override_from is not null from church_changes where id = %s", change
    )
    assert (status, held) == ("approved", True)
    # The contact address cannot stop it again; a further link press does nothing.
    run_job(site)
    site.run_mail()
    _stop(site, stop_links(site)["contact"][-1])
    assert site.rows("select status from church_changes where id = %s", change) == [("approved",)]
    weeks = 0
    for _ in range(4):
        site.later(timedelta(days=7))
        run_job(site)
        site.run_mail()
        weeks += 1
        assert site.rows("select status from provider_accounts where id = %s", account) == [
            ("pending",)
        ]
    ((sent,),) = site.rows(
        "select count(distinct split_part(dedupe_key, ':', 4)) from outbox_emails"
        " where dedupe_key like %s",
        f"officer_alert:change_overriding_stops:{change}:%",
    )
    assert sent >= weeks  # one a week, to everyone
    site.later(timedelta(days=3))
    run_job(site)
    assert site.rows("select status from provider_accounts where id = %s", account) == [
        ("active",)
    ]


def test_an_officer_still_stops_a_held_change(two: tuple[Site, Site]) -> None:
    site, second = two
    account = None
    for _ in range(3):
        account, change = _approved_round(site, second, account)
        _stop(site, stop_links(site)["contact"][-1])
    run_job(site)
    site.run_mail()
    _stop(site, stop_links(site)[str(second.user_id)][-1])
    assert site.rows("select status, stopped_by from church_changes where id = %s", change) == [
        ("cancelled", "officer")
    ]


def test_stops_before_an_approval_never_count(site: Site) -> None:
    """With one officer (no second to approve), every contact stop pauses the change: three
    and more never hold it (the residual for a church with one officer)."""
    site.sign_in_officer()
    site.step_up()
    account = propose_new_account(site)
    for _ in range(3):
        change, mode, _ = open_change(site)
        assert mode == "wait"
        site.run_mail()
        _stop(site, stop_links(site)["contact"][-1])
        assert site.rows("select status from church_changes where id = %s", change) == [
            ("cancelled",)
        ]
        site.post(f"{site.base}/church/processor/{account}/activate")
