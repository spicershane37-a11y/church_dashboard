# SPDX-License-Identifier: AGPL-3.0-or-later
"""CONFIRM N1 and N2 (HIGH), fixed (fix-confirm items 1 and 2; migration 0012). Was
``defect_second_person.py``: the same attacks, now refused or made loud and stoppable.

N1, the sock proposes and its maker approves. The second-person rule is now symmetric and
transitive over 90 days (``officers_related``): an approver is not eligible if either of
approver and proposer invited, granted a role to, or reset the other, directly or through a
chain, within 90 days. The maker cannot approve; the change is left to the 7-day wait, which
counts from the delivery of its alerts to every officer and the contact address, each with
a "Stop this change" link that works without signing in.

N2, the other officers removed first. Disabling or removing an officer, or lowering their
role, is now itself a change: every officer (the one affected too) and the contact address
are emailed with a stop link, and it takes effect 24 hours after delivery; any officer may
cancel it. An officer removed in the last 30 days still gets every alert and stop link of an
account or contact change, and an account change proposed within 30 days of a removal waits
at least 14 days."""

from __future__ import annotations

import html
from datetime import timedelta

import psycopg
import pytest

from giving.contracts.authz import Principal, PrincipalKind, Role
from giving.ops.jobs import apply_changes
from giving.web import wording
from tests.hardening_confirm.conftest import (
    alerts,
    open_change,
    propose_new_account,
    stop_links,
    use_stop_link,
)
from tests.web.support import Site, services_of

pytestmark = pytest.mark.db

DAY = timedelta(days=1)


def _job(site: Site) -> None:
    apply_changes(services_of(site.stack), site.church.tenant_id, site.now())


def _active(site: Site) -> list[tuple[str]]:
    return site.rows("select id::text from provider_accounts where status = 'active'")


def _status(site: Site, change: str) -> str:
    ((status,),) = site.rows("select status from church_changes where id = %s", change)
    return str(status)


def test_the_officer_who_made_the_proposer_is_not_its_second_person(site: Site) -> None:
    old = _active(site)
    sock = site.person(70, Role.OFFICER)  # the church's officer makes a second account
    sock.fresh_code()
    new = propose_new_account(sock)
    change, mode, proposer = open_change(site)
    # Nobody unlinked to the sock can approve: it is left to the 7-day wait, never two_officer.
    assert (mode, proposer) == ("wait", str(sock.user_id))
    with site.tx() as conn:
        ((maker_ok,),) = conn.execute(
            "select officer_eligible(%s, %s, %s)", (site.church.officer, sock.user_id, site.now())
        ).fetchall()
    assert maker_ok is False
    # The maker cannot approve it, by the page or by the database.
    site.sign_in_officer()
    site.step_up()
    refused = site.post(f"{site.base}/church/changes/{change}/approve")
    assert wording.CHANGE_REFUSED in html.unescape(refused.text)
    with pytest.raises(psycopg.errors.InsufficientPrivilege), site.tx() as conn:
        conn.execute(
            "select church_change_decide(%s, 'approved', %s, 'user', %s, %s)",
            (change, site.church.officer, str(site.church.officer), site.now()),
        )
    assert _status(site, change) == "pending"
    # 72 hours after the proposal (mail not yet sent), nothing; the contact address is told,
    # with a stop link, once the mail goes.
    site.later(timedelta(hours=73))
    _job(site)
    assert _active(site) == old
    site.run_mail()
    assert "contact" in alerts(site, "account_change_proposed")
    links = stop_links(site)
    assert set(links) >= {"contact", str(site.church.officer), str(sock.user_id)}
    # The contact address stops it, without signing in; everyone is told.
    done = use_stop_link(site, links["contact"][0])
    assert wording.STOP_DONE in html.unescape(done)
    assert _status(site, change) == "cancelled"
    assert site.audited("change.stopped") == [("done", "church_change", change, None)]
    # The integrity round (X7): a stop by the contact address pauses the change (it may be
    # proposed again), and everyone is told so.
    assert "contact" in alerts(site, "change_paused")
    site.later(timedelta(days=8))
    _job(site)
    assert _active(site) == old
    assert (new,) not in _active(site)


def test_a_stop_link_works_once_and_answers_the_same_whatever_it_is(site: Site) -> None:
    site.sign_in_officer()
    site.step_up()
    propose_new_account(site)
    change, _, _ = open_change(site)
    site.run_mail()
    link = stop_links(site)["contact"][0]
    wrong = link[:-4] + ("AAAA" if not link.endswith("AAAA") else "BBBB")
    for bad in (wrong, f"{site.base}/stop/not-a-token"):
        assert wording.STOP_DONE in html.unescape(use_stop_link(site, bad))
    assert _status(site, change) == "pending"  # a wrong token stops nothing
    first = use_stop_link(site, link)
    again = use_stop_link(site, link, ("198.51.100.8", 1))
    assert first == again  # used: the same answer, nothing more happens
    assert _status(site, change) == "cancelled"
    assert len(site.audited("change.stopped")) == 1
    # The page before the button says nothing about the change, and is the same for any token.
    page = site.client.get(link).text.replace(link, "")
    assert page == site.client.get(wrong).text.replace(wrong, "")


def test_stop_links_are_limited_per_network_address(site: Site) -> None:
    for _ in range(10):
        use_stop_link(site, f"{site.base}/stop/{'A' * 43}", ("198.51.100.9", 1))
    from tests.web.support import browser, csrf_of

    reader = browser(site.app, ("198.51.100.9", 1))
    link = f"{site.base}/stop/{'B' * 43}"
    answer = reader.post(link, data={"csrf": csrf_of(reader.get(link))})
    assert answer.status_code == 429


def test_eligibility_is_symmetric_and_transitive_within_90_days(site: Site) -> None:
    maker = site.church.officer
    b = site.person(71, Role.OFFICER)  # made by the church's officer
    b_principal = Principal(kind=PrincipalKind.USER, tenant_id=site.church.tenant_id,
                            user_id=b.user_id, roles=frozenset({Role.OFFICER}),
                            stepped_up=True)  # fmt: skip
    c = site.person(72, Role.OFFICER, by=b_principal)  # made by b: a chain maker-b-c

    def eligible(candidate: object, proposer: object) -> bool:
        with site.tx() as conn:
            ((ok,),) = conn.execute(
                "select officer_eligible(%s, %s, %s)", (candidate, proposer, site.now())
            ).fetchall()
        return bool(ok)

    site.later(timedelta(days=10))
    for x, y in ((c.user_id, maker), (maker, c.user_id), (b.user_id, maker),
                 (maker, b.user_id), (c.user_id, b.user_id)):  # fmt: skip
        assert not eligible(x, y), (x, y)
    site.later(timedelta(days=30))  # 40 days on: still linked (the window is 90 days)
    assert not eligible(c.user_id, maker)
    assert not eligible(b.user_id, maker)
    site.later(timedelta(days=52))  # every link is now more than 90 days old
    assert eligible(c.user_id, maker)
    assert eligible(maker, c.user_id)


def test_removing_or_disabling_an_officer_tells_everyone_and_waits(site: Site) -> None:
    honest = site.person(71, Role.OFFICER, settle=timedelta(days=91))
    other = site.person(72, Role.OFFICER, settle=DAY)
    site.sign_in_officer()
    site.step_up()
    disabled = site.post(f"{site.base}/church/people/{honest.user_id}/disable")
    removed = site.post(f"{site.base}/church/people/{other.user_id}/remove", {"role": "officer"})
    for page in (disabled, removed):
        assert page.status_code == 200
        assert wording.REMOVAL_PROPOSED in html.unescape(page.text)
    told = alerts(site, "officer_removal_proposed")
    for who in ("contact", str(site.church.officer), str(honest.user_id), str(other.user_id)):
        assert who in told
    assert site.rows("select status from users where id = %s", honest.user_id) == [("active",)]
    site.run_mail()
    site.later(timedelta(hours=23))
    _job(site)
    assert site.rows("select status from users where id = %s", honest.user_id) == [("active",)]
    site.later(timedelta(hours=2))
    _job(site)
    assert site.rows("select status from users where id = %s", honest.user_id) == [("disabled",)]
    assert site.rows(
        "select count(*) from user_roles where user_id = %s and role = 'officer'", other.user_id
    ) == [(0,)]
    assert "contact" in alerts(site, "officer_removed")


def test_the_officer_being_removed_can_stop_it_or_cancel_it(site: Site) -> None:
    honest = site.person(71, Role.OFFICER, settle=DAY)
    site.sign_in_officer()
    site.step_up()
    site.post(f"{site.base}/church/people/{honest.user_id}/disable")
    change, _, _ = _removal(site)
    site.run_mail()
    use_stop_link(site, stop_links(site)[str(honest.user_id)][0])
    assert _status(site, change) == "cancelled"
    # Again, and this time the officer cancels it signed in, on the settings page.
    site.post(f"{site.base}/church/people/{honest.user_id}/disable")
    change, _, _ = _removal(site)
    honest.fresh_code()
    honest.post(f"{site.base}/church/changes/{change}/cancel")
    assert _status(site, change) == "cancelled"
    site.later(timedelta(days=3))
    _job(site)
    assert site.rows("select status from users where id = %s", honest.user_id) == [("active",)]


def _removal(site: Site) -> tuple[str, str, str]:
    ((change, mode, subject),) = site.rows(
        "select id::text, mode, subject_user::text from church_changes"
        " where kind = 'officer_removal' and status = 'pending'"
    )
    return str(change), str(mode), str(subject)


def test_an_officer_removed_still_hears_of_an_account_change_and_it_waits_14_days(
    site: Site,
) -> None:
    honest = site.person(71, Role.OFFICER, settle=timedelta(days=91))
    site.sign_in_officer()
    site.step_up()
    site.post(f"{site.base}/church/people/{honest.user_id}/disable")
    site.run_mail()
    site.later(timedelta(hours=25))
    _job(site)
    assert site.rows("select status from users where id = %s", honest.user_id) == [("disabled",)]
    site.sign_in_officer()
    site.step_up()
    old = _active(site)
    propose_new_account(site)
    change, mode, _ = open_change(site)
    assert mode == "wait"
    assert str(honest.user_id) in alerts(site, "account_change_proposed")
    site.run_mail()
    with site.tx() as conn:
        ((due, announced),) = conn.execute(
            "select church_change_due_at(%s), church_change_announced_at(%s)", (change, change)
        ).fetchall()
    assert due - announced >= timedelta(days=14)
    site.later(timedelta(days=8))
    _job(site)
    assert _active(site) == old
    # The removed officer stops it with their link, without signing in (they cannot).
    use_stop_link(site, stop_links(site)[str(honest.user_id)][-1])
    assert _status(site, change) == "cancelled"
    site.later(timedelta(days=8))
    _job(site)
    assert _active(site) == old


def test_an_officer_leaving_is_at_once_and_everyone_is_told(site: Site) -> None:
    other = site.person(72, Role.OFFICER, settle=DAY)
    other.fresh_code()
    left = other.post(f"{site.base}/church/people/{other.user_id}/remove", {"role": "officer"})
    assert wording.LEFT in html.unescape(left.text)
    assert site.rows(
        "select count(*) from user_roles where user_id = %s and role = 'officer'", other.user_id
    ) == [(0,)]
    told = alerts(site, "officer_removed")
    assert "contact" in told
    assert str(site.church.officer) in told
    assert site.rows("select mode, status from church_changes where kind = 'officer_removal'") == [
        ("self", "applied")
    ]


def test_the_database_refuses_removing_or_disabling_an_officer_directly(site: Site) -> None:
    other = site.person(72, Role.OFFICER, settle=DAY)
    with pytest.raises(psycopg.errors.InsufficientPrivilege), site.tx() as conn:
        conn.execute(
            "select role_remove(%s, 'officer', 'user', %s, %s)",
            (other.user_id, str(site.church.officer), site.now()),
        )
    with pytest.raises(psycopg.errors.InsufficientPrivilege), site.tx() as conn:
        conn.execute("update users set status = 'disabled' where id = %s", (other.user_id,))
    with pytest.raises(psycopg.errors.InsufficientPrivilege), site.tx() as conn:
        conn.execute(  # "leaving" in someone else's name
            "select officer_self_removal(%s, 'disable', 'user', %s, %s)",
            (other.user_id, str(site.church.officer), site.now()),
        )
    assert site.rows("select status from users where id = %s", other.user_id) == [("active",)]
