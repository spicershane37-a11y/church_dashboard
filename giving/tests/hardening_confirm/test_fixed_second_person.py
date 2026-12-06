# SPDX-License-Identifier: AGPL-3.0-or-later
"""CONFIRM N1 and N2 (HIGH): the "second eligible officer" on a change of where the money goes
can be supplied by one human.

N1, the sock proposes and its maker approves. Fix A's eligibility rule (migration 0009
``officer_eligible``) refuses an approver whom the PROPOSER invited or gave a role in the last
30 days. It does not refuse the officer who invited the PROPOSER. So one officer of more than a
week makes a second account an officer (24 hours, everyone told), signs in as it, proposes a
processor account of their own from it, and approves it as themselves: 24 + 72 hours, and the
money goes to the new account. The steward rule checks both directions; this one checks one.

N2, the other officers removed first. Any officer, with a fresh code, disables another officer
(People screen, "disable", for good) or removes their officer role at once, and **nobody is
told** (no alert code exists for it). An officer left alone then proposes the new account; with
no eligible second officer it is left to the 7-day wait, which only an active officer can
cancel: the removed officer cannot sign in, and the contact address, which is told, has no way
to cancel it.

Not collected (``defect_*``): each test fails while the defect stands."""

from __future__ import annotations

from datetime import timedelta

import pytest

from giving.contracts.authz import Role
from giving.ops.jobs import apply_changes
from tests.hardening_confirm.conftest import alerts, open_change, propose_new_account
from tests.web.support import Site, services_of

pytestmark = pytest.mark.db


def test_the_officer_who_made_the_proposer_cannot_be_its_second_person(site: Site) -> None:
    # The church's officer (an officer for more than a week, alone) makes a second officer.
    sock = site.person(70, Role.OFFICER)
    sock.fresh_code()
    new = propose_new_account(sock)
    change, mode, proposer = open_change(site)
    assert (mode, proposer) == ("two_officer", str(sock.user_id))
    # The maker approves the sock's proposal.
    site.sign_in_officer()
    site.step_up()
    site.post(f"{site.base}/church/changes/{change}/approve")
    ((status,),) = site.rows("select status from church_changes where id = %s", change)
    site.later(timedelta(hours=72, minutes=5))
    apply_changes(services_of(site.stack), site.church.tenant_id, site.now())
    active = site.rows("select id::text from provider_accounts where status = 'active'")
    assert status == "pending", (
        "the officer who brought the proposer in 25 hours ago approved the proposer's change"
    )
    assert active != [(new,)], "one person moved the church's gifts to a new account in 4 days"


def test_disabling_or_removing_an_officer_tells_the_other_officers_and_the_contact(
    site: Site,
) -> None:
    honest = site.person(71, Role.OFFICER, settle=timedelta(days=31))
    other = site.person(72, Role.OFFICER, settle=timedelta(days=1))
    site.sign_in_officer()
    site.step_up()
    disabled = site.post(f"{site.base}/church/people/{honest.user_id}/disable")
    removed = site.post(f"{site.base}/church/people/{other.user_id}/remove", {"role": "officer"})
    assert (disabled.status_code, removed.status_code) == (303, 303)
    told = site.rows(
        "select dedupe_key from outbox_emails where kind = 'officer_alert'"
        " and (dedupe_key like %s or dedupe_key like %s)",
        f"%:{honest.user_id}:%",
        f"%:{other.user_id}:%",
    )
    granted = [k for (k,) in told if ":officer_granted:" not in str(k)]
    assert granted, "an officer was disabled and another removed, and nobody was told"


def test_an_officer_left_alone_by_removing_the_other_cannot_move_the_money(site: Site) -> None:
    honest = site.person(71, Role.OFFICER, settle=timedelta(days=31))
    site.sign_in_officer()
    site.step_up()
    assert site.post(f"{site.base}/church/people/{honest.user_id}/disable").status_code == 303
    new = propose_new_account(site)
    _, mode, _ = open_change(site)
    assert "contact" in alerts(site, "account_change_proposed")
    site.later(timedelta(days=7, hours=1))
    apply_changes(services_of(site.stack), site.church.tenant_id, site.now())
    active = site.rows("select id::text from provider_accounts where status = 'active'")
    assert (mode, active) != ("wait", [(new,)]), (
        "the only other officer was disabled without a word, and 7 days later the gifts went to"
        " the remaining officer's new account; nobody else could cancel it"
    )
