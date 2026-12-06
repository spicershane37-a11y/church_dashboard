# SPDX-License-Identifier: AGPL-3.0-or-later
"""CONFIRM-2 X3 and X4 (fix-integrity items 4 and 5).

X3: resetting another officer's authenticator is a change like a removal: everyone, the
officer and the contact address included, is told with a stop link; it takes effect 24
hours after that; anyone can stop it; and the reset officer stays among everyone told of
every change. X4: a stop link's token is looked at before anything is counted; a real token
is never refused, whatever others posted; only posts that stopped nothing are counted, per
address and across every church."""

from __future__ import annotations

import html
from datetime import timedelta

import pytest

from giving.contracts.ratelimit import LimitPurpose
from giving.core.errors import PermissionDenied
from giving.db.tx import service_tx
from giving.web import wording
from tests.hardening_confirm.conftest import alerts, open_change, propose_new_account, stop_links
from tests.hardening_integrity.conftest import run_job, second_officer
from tests.web.support import Site, browser, csrf_of

pytestmark = pytest.mark.db


def _press(site: Site, link: str, address: str = "198.51.100.40") -> int:
    reader = browser(site.app, (address, 1))
    return int(reader.post(link, data={"csrf": csrf_of(reader.get(link))}).status_code)


# --- X3 -----------------------------------------------------------------------------------


def test_resetting_another_officer_waits_24_hours_with_everyone_told(site: Site) -> None:
    second = second_officer(site)
    site.sign_in_officer()
    site.step_up()
    page = site.post(f"{site.base}/church/people/{second.user_id}/reset")
    assert wording.RESET_PROPOSED in html.unescape(page.text)
    assert site.rows("select status from users where id = %s", second.user_id) == [("active",)]
    told = alerts(site, "officer_reset_proposed")
    assert sorted(told) == sorted(["contact", str(site.church.officer), str(second.user_id)])
    site.run_mail()
    site.later(timedelta(hours=23))
    run_job(site)
    assert site.rows("select status from users where id = %s", second.user_id) == [("active",)]
    site.later(timedelta(hours=2))
    run_job(site)
    assert site.rows("select status from users where id = %s", second.user_id) == [("invited",)]
    assert site.rows(
        "select count(*) from sessions where user_id = %s and revoked_at is null", second.user_id
    ) == [(0,)]
    # The reset officer is still told of every change, with a stop link.
    site.sign_in_officer()
    site.step_up()
    propose_new_account(site)
    assert str(second.user_id) in alerts(site, "account_change_proposed")
    site.run_mail()
    assert str(second.user_id) in stop_links(site)


def test_the_officer_being_reset_stops_it_with_their_link(site: Site) -> None:
    second = second_officer(site)
    site.sign_in_officer()
    site.step_up()
    site.post(f"{site.base}/church/people/{second.user_id}/reset")
    change, _, _ = (
        site.rows("select id::text, mode, kind from church_changes where kind = 'officer_reset'")
    )[0]
    site.run_mail()
    assert _press(site, stop_links(site)[str(second.user_id)][-1]) == 200
    assert site.rows("select status from church_changes where id = %s", change) == [("cancelled",)]
    site.later(timedelta(days=2))
    run_job(site)
    assert site.rows("select status from users where id = %s", second.user_id) == [("active",)]


def test_the_sign_in_package_refuses_an_officers_reset_at_once(site: Site) -> None:
    second = second_officer(site)
    with site.tx() as conn, pytest.raises(PermissionDenied, match="by a change"):
        site.stack.auth.reset_authenticator(
            conn, second.user_id, by=site.church.officer_principal(), at=site.now()
        )  # type: ignore[arg-type]


def test_an_account_change_within_30_days_of_a_reset_waits_14_days(site: Site) -> None:
    second = second_officer(site)
    site.sign_in_officer()
    site.step_up()
    site.post(f"{site.base}/church/people/{second.user_id}/reset")
    site.run_mail()
    site.later(timedelta(hours=25))
    run_job(site)
    site.sign_in_officer()
    site.step_up()
    account = propose_new_account(site)
    _, mode, _ = open_change(site)
    assert mode == "wait"
    site.run_mail()
    site.later(timedelta(days=8))
    run_job(site)
    assert site.rows("select status from provider_accounts where id = %s", account) == [
        ("pending",)
    ]
    site.later(timedelta(days=7))
    run_job(site)
    assert site.rows("select status from provider_accounts where id = %s", account) == [("active",)]


# --- X4 -----------------------------------------------------------------------------------


def test_a_real_token_works_whatever_was_posted_before(site: Site) -> None:
    site.sign_in_officer()
    site.step_up()
    propose_new_account(site)
    change, _, _ = open_change(site)
    site.run_mail()
    made_up = f"{site.base}/stop/" + "B" * 43
    with service_tx(site.stack.pool) as conn:  # the budget across every church, spent
        for _ in range(1000):
            site.stack.limiter.hit(
                conn, LimitPurpose.STOP_LINK_FAILED_ALL, "all", now=site.now(),
                vault=site.stack.vault,
            )  # fmt: skip
    assert _press(site, made_up, "198.51.100.41") == 429
    for _ in range(12):  # and this address's own
        _press(site, made_up, "198.51.100.42")
    assert _press(site, stop_links(site)["contact"][0], "198.51.100.42") == 200
    assert site.rows("select status from church_changes where id = %s", change) == [("cancelled",)]


def test_failures_are_limited_per_address(site: Site) -> None:
    made_up = f"{site.base}/stop/" + "C" * 43
    answers = [_press(site, made_up, "198.51.100.43") for _ in range(11)]
    assert answers[:10] == [200] * 10
    assert answers[10] == 429
    assert _press(site, made_up, "198.51.100.44") == 200  # another address is not limited


def test_wrong_used_and_late_tokens_get_the_same_page(site: Site) -> None:
    site.sign_in_officer()
    site.step_up()
    propose_new_account(site)
    site.run_mail()
    link = stop_links(site)["contact"][0]
    reader = browser(site.app, ("198.51.100.45", 1))
    first = reader.post(link, data={"csrf": csrf_of(reader.get(link))}).text
    used = reader.post(link, data={"csrf": csrf_of(reader.get(link))}).text
    wrong_link = f"{site.base}/stop/" + "D" * 43
    wrong = reader.post(wrong_link, data={"csrf": csrf_of(reader.get(wrong_link))}).text
    assert first == used == wrong


def test_an_officer_does_not_reset_their_own_authenticator_by_a_change(site: Site) -> None:
    """Their own lost authenticator is reset by another officer (or, for a church's only
    officer, the operator), never by a change they propose themselves."""
    with pytest.raises(PermissionDenied, match="another officer"), site.tx() as conn:
        site.stack.church_admin.reset_officer(
            conn, site.church.officer_principal(), site.church.officer, at=site.now()
        )


def test_a_change_is_proposed_only_in_a_signed_in_session(site: Site) -> None:
    """A principal not found in a session (no ``session_id``) proposes nothing: a proposal's
    MAC binds the session it was made in (fix-integrity item 2)."""
    from dataclasses import replace

    sessionless = replace(site.church.officer_principal(), session_id=None)
    with pytest.raises(PermissionDenied, match="signed-in session"), site.tx() as conn:
        site.stack.church_admin.propose_contact(
            conn, sessionless, "board-new@example.test", at=site.now()
        )
