# SPDX-License-Identifier: AGPL-3.0-or-later
"""CONFIRM N3 (HIGH): the program's own database login, with no master key, no officer and no
mailbox, moves a church's gifts to another processor account and nobody is told.

``security-model.md`` says the operator cannot move a church's money: "Pointing a church at
another processor account needs two officers and a wait ... with every officer and the
contact address told". The database rules of fix A check every step, but the steps are taken
in the name of whoever the program's login says:

1. a session row is ``sha256(token)``, unkeyed, so a row written by ``giving_app`` with a token
   of the writer's choice is a signed-in, code-confirmed, stepped-up officer session;
2. through the screens with it, the program itself seals the new key and proposes the change;
   a second forged session (another eligible officer) approves it;
3. ``giving_app`` may set a queued email to ``sent`` (the outbox guard allows queued to sent),
   so no alert is ever written by the sender.

Fixed (fix-confirm item 4; migration 0012). Was ``defect_db_login.py``.

1. A session or sign-in link is stored as a MAC under the key vault's service key
   (``auth.tokens.token_mac``): a row the database login writes is no session.
2. The database login can still call the change functions in any officer's name and mark
   alerts sent. But a wait counts only from deliveries the mail sender recorded with a MAC
   only the vault can make: a change whose alerts were merely marked sent never becomes due;
   and an account made active by forging those records is never charged, because the
   provider factory opens a key only with the activation MAC the change-applying job writes
   after it has checked every delivery's MAC. The self-check tells the officers and the
   contact address of such an account."""

from __future__ import annotations

import hashlib
import secrets
from datetime import timedelta

import pytest

from giving.contracts.authz import Role
from giving.ops.jobs import apply_changes
from tests.fixtures.factories import restricted_key
from tests.hardening_confirm.conftest import alerts, open_change, propose_new_account
from tests.web.support import Site, browser, services_of

pytestmark = pytest.mark.db


def _forged_session(site: Site, user_id: object) -> Site:
    """A session written straight into the database by the program's login."""
    token = secrets.token_urlsafe(32)
    now = site.now()
    with site.tx() as conn:
        conn.execute(
            "insert into sessions (tenant_id, token_hash, subject_kind, user_id, created_at,"
            " expires_at, last_seen_at, code_confirmed_at, stepped_up_at)"
            " values (%s, %s, 'user', %s, %s, %s, %s, %s, %s)",
            (site.church.tenant_id, hashlib.sha256(token.encode()).digest(), user_id, now,
             now + timedelta(hours=12), now, now, now),
        )  # fmt: skip
    client = browser(site.app, ("192.0.2.200", 1))
    client.cookies.set("giving_session", token, path=f"/c/{site.church.slug}")
    return Site(stack=site.stack, church=site.church, fund_id=site.fund_id, app=site.app,
                client=client)  # fmt: skip


def test_a_session_written_by_the_database_login_is_not_accepted(site: Site) -> None:
    forged = _forged_session(site, site.church.officer)
    page = forged.client.get(f"{site.base}/church/settings")
    assert page.status_code != 200 or "Add the key" not in page.text, (
        "a session row the database login wrote is a signed-in, stepped-up officer"
    )


def test_hushed_alerts_never_start_the_wait(site: Site) -> None:
    """Alerts marked sent by the database login, with no delivery the sender recorded, do
    not count: the change is never due, whatever time passes."""
    second = site.person(73, Role.OFFICER, settle=timedelta(days=91))
    site.sign_in_officer()
    site.step_up()
    propose_new_account(site)
    change, _, _ = open_change(site)
    with site.tx() as conn:
        conn.execute(
            "select church_change_decide(%s, 'approved', %s, 'user', %s, %s)",
            (change, second.user_id, str(second.user_id), site.now()),
        )
    for _ in range(3):
        apply_changes(services_of(site.stack), site.church.tenant_id, site.now())
        with site.tx() as conn:
            conn.execute(
                "update outbox_emails set status = 'sent', sent_at = %s"
                " where kind = 'officer_alert' and status = 'queued'",
                (site.now(),),
            )
        site.later(timedelta(days=4))
    with site.tx() as conn:
        ((due,),) = conn.execute("select church_change_due_at(%s)", (change,)).fetchall()
    assert due is None
    assert site.rows("select status from provider_accounts where status = 'active'") == [
        ("active",)
    ]
    assert site.rows("select id from provider_accounts where status = 'active'") == [
        (site.church.account_id,)
    ]


def test_an_account_made_active_by_forged_deliveries_is_never_charged(site: Site) -> None:
    """The database login forges the delivery records too and applies the change itself:
    the database lets the account become active, but the program never opens its key, the
    job refuses it, and everyone is told."""
    second = site.person(73, Role.OFFICER, settle=timedelta(days=91))
    site.sign_in_officer()
    site.step_up()
    new = propose_new_account(site)
    change, _, _ = open_change(site)
    # The second officer approves on the screens (the integrity round: an approval written
    # straight into the database is no approval, test_attacks_on_protected_rows).
    second.fresh_code()
    second.post(f"{site.base}/church/changes/{change}/approve")
    apply_changes(services_of(site.stack), site.church.tenant_id, site.now())  # queues alerts

    def forge() -> None:
        with site.tx() as conn:
            conn.execute(
                "update outbox_emails set status = 'sent', sent_at = %s"
                " where kind = 'officer_alert' and status = 'queued'",
                (site.now(),),
            )
            conn.execute(
                "insert into outbox_deliveries (tenant_id, outbox_id, sent_at, key_version, mac)"
                " select tenant_id, id, db_now(), 1, decode(repeat('ab', 32), 'hex')"
                " from outbox_emails where kind = 'officer_alert' and status = 'sent'"
                " and id not in (select outbox_id from outbox_deliveries)"
            )

    forge()
    site.later(timedelta(hours=73))
    # The job will not apply it: the deliveries' MACs do not check.
    apply_changes(services_of(site.stack), site.church.tenant_id, site.now())
    assert site.rows("select status from church_changes where id = %s", change) == [("approved",)]
    # The integrity round: a delivery record whose MAC does not check is set aside and
    # everyone is told of it (``integrity_failed``), the contact address too; the real alerts
    # are queued again, so the database too waits for them.
    assert "contact" in alerts(site, "integrity_failed")
    forge()  # the copies queued again are forged as well
    site.later(timedelta(hours=73))
    # The database login applies it itself: the database cannot tell the MACs are false.
    with site.tx() as conn:
        conn.execute("select church_change_apply(%s, %s)", (change, site.now()))
    assert site.rows("select id::text from provider_accounts where status = 'active'") == [(new,)]
    # But the program will not open its key: no gift goes there.
    answer = site.give(n=11)
    assert answer.status_code == 503
    assert site.rows("select count(*) from gifts where provider_account_id = %s", new) == [(0,)]
    # The daily self-check tells every officer and the contact address.
    report = site.stack.reconciler.run_self_check(site.church.tenant_id)
    assert any(f.code.value == "account_not_confirmed" for f in report.findings)
    assert "contact" in alerts(site, "account_not_confirmed")


def test_forged_sessions_cannot_propose_or_approve(site: Site) -> None:
    """CONFIRM N3's own steps: forged sessions of two officers. Neither is a session."""
    second = site.person(73, Role.OFFICER, settle=timedelta(days=91))
    proposer = _forged_session(site, site.church.officer)
    added = proposer.post(
        f"{site.base}/church/processor",
        {"processor": "fake", "mode": "test", "key": restricted_key(667)},
    )
    assert added.status_code == 404
    approver = _forged_session(site, second.user_id)
    assert approver.client.get(f"{site.base}/church/settings").status_code == 404
    assert site.rows("select count(*) from provider_accounts where status = 'pending'") == [(0,)]
