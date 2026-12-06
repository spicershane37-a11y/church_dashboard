# SPDX-License-Identifier: AGPL-3.0-or-later
"""The sensitive flows with neither clock standing still (fix-integrity item 7; CONFIRM-2 X5).

The program runs on the real time (``tests.fixtures.real_clock.TickingClock``) and the
database's ``db_now()`` on its own real clock, each read when its code reads it: the program
when a request begins, the database later, as on a server. The waits (24 hours, 72 hours, 7
days) are crossed by moving both clocks forward together; nothing is made shorter. Every
flow here is one a fake clock that the database copied would hide a clock-agreement bug in:
signing in and stepping up, inviting an officer (X5: always refused before), a steward
grant, removing an officer, an account change, a contact change, a stop link and a privacy
proposal."""

from __future__ import annotations

import html
from collections.abc import Iterator
from datetime import timedelta
from typing import cast

import pytest

from giving.contracts.authz import Role
from giving.core.clock import FakeClock
from giving.db.pool import Pool
from giving.ops.jobs import apply_changes
from giving.web import wording
from tests.fixtures.real_clock import TickingClock
from tests.fixtures.real_stack import build_real_stack
from tests.hardening_confirm.conftest import open_change, propose_new_account, stop_links
from tests.web.support import Site, browser, csrf_of, make_site, services_of

pytestmark = pytest.mark.db


@pytest.fixture
def site(app_pool: Pool) -> Iterator[Site]:
    clock = TickingClock()
    yield make_site(build_real_stack(app_pool, cast(FakeClock, clock)))


def _officer(site: Site) -> Site:
    site.sign_in_officer()
    site.step_up()
    return site


def _apply(site: Site) -> None:
    apply_changes(services_of(site.stack), site.church.tenant_id, site.now())


def test_an_officer_signs_in_and_steps_up(site: Site) -> None:
    _officer(site)
    assert site.client.get(f"{site.base}/church/settings").status_code == 200


def test_an_officer_invites_an_officer_on_the_screen(site: Site) -> None:
    officer = _officer(site)
    answer = officer.post(
        f"{site.base}/church/people",
        {"name": "Test User 801", "email": "user801@example.test", "role": "officer"},
    )
    assert answer.status_code == 303, html.unescape(answer.text)
    ((effective, granted),) = site.rows(
        "select r.effective_at, r.granted_at from user_roles r join users u on u.id = r.user_id"
        " where r.role = 'officer' and r.effective_at > r.granted_at"
    )
    assert effective - granted >= timedelta(hours=24)


def test_an_officer_and_a_steward_are_granted_and_sign_in(site: Site) -> None:
    second = site.person(802, Role.OFFICER)
    assert second.client.get(f"{site.base}/church").status_code == 200
    steward = site.person(803, Role.STEWARD, settle=timedelta(days=8))
    assert steward.client.get(f"{site.base}/church").status_code == 200


def test_an_officer_is_removed_after_everyone_was_told(site: Site) -> None:
    second = site.person(804, Role.OFFICER)
    officer = _officer(site)
    answer = officer.post(f"{site.base}/church/people/{second.user_id}/disable")
    assert wording.REMOVAL_PROPOSED in html.unescape(answer.text)
    site.run_mail()
    site.later(timedelta(hours=23))
    _apply(site)
    assert site.rows("select status from users where id = %s", second.user_id) == [("active",)]
    site.later(timedelta(hours=2))
    _apply(site)
    assert site.rows("select status from users where id = %s", second.user_id) == [("disabled",)]


def test_a_new_account_takes_effect_after_its_wait(site: Site) -> None:
    officer = _officer(site)
    account = propose_new_account(officer)
    _, mode, _ = open_change(site)
    assert mode == "wait"  # no other officer could approve
    site.run_mail()
    site.later(timedelta(days=6, hours=23))
    _apply(site)
    assert site.rows("select status from provider_accounts where id = %s", account) == [
        ("pending",)
    ]
    site.later(timedelta(hours=2))
    _apply(site)
    assert site.rows("select status from provider_accounts where id = %s", account) == [
        ("active",)
    ]


def test_a_new_contact_address_takes_effect_after_its_wait(site: Site) -> None:
    officer = _officer(site)
    form = {
        "legal_name": "Test Church", "display_name": "Test Church",
        "address": "1 Test Street", "phone": "555-0100",
        "contact_email": "board-new@example.test", "tax_id": "", "website": "",
    }  # fmt: skip
    answer = officer.post(f"{site.base}/church/settings/profile", form)
    assert wording.CONTACT_PROPOSED in html.unescape(answer.text)
    site.run_mail()
    site.later(timedelta(days=7, hours=1))
    _apply(site)
    assert site.rows("select profile ->> 'contact_email' from tenant_settings") == [
        ("board-new@example.test",)
    ]


def test_the_contact_address_stops_a_change_with_its_link(site: Site) -> None:
    officer = _officer(site)
    propose_new_account(officer)
    change, _, _ = open_change(site)
    site.run_mail()
    link = stop_links(site)["contact"][0]
    reader = browser(site.app, ("198.51.100.9", 1))
    assert reader.post(link, data={"csrf": csrf_of(reader.get(link))}).status_code == 200
    assert site.rows("select status, stopped_by from church_changes where id = %s", change) == [
        ("cancelled", "contact")
    ]


def test_a_privacy_change_waits_and_takes_effect(site: Site) -> None:
    officer = _officer(site)
    officer.post(
        f"{site.base}/church/settings/policy", {"threshold": "5", "signoffs": "1", "reviewer": ""}
    )
    page = officer.post(
        f"{site.base}/church/settings/policy", {"threshold": "3", "signoffs": "1", "reviewer": ""}
    )
    assert wording.PROPOSED_WAITS in html.unescape(page.text)
    site.later(timedelta(days=7, hours=1))
    _apply(site)
    assert site.rows("select policy->>'small_group_threshold' from tenant_settings") == [("3",)]
