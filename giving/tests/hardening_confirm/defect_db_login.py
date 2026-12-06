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

Not collected (``defect_*``): each test fails while the defect stands. The first is the
fixable link (a session the database alone cannot mint: key the stored hash with a key the
vault holds); the second is the one a database writer can always do, written down so the
security model stops claiming otherwise."""

from __future__ import annotations

import hashlib
import secrets
from datetime import timedelta

import pytest

from giving.contracts.authz import Role
from giving.ops.jobs import apply_changes
from tests.hardening_confirm.conftest import open_change, propose_new_account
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


def test_the_database_login_alone_cannot_move_the_money_unseen(site: Site) -> None:
    second = site.person(73, Role.OFFICER, settle=timedelta(days=31))
    sent_before = site.stack.sent.getvalue()

    def hush() -> None:
        with site.tx() as conn:
            conn.execute(
                "update outbox_emails set status = 'sent', sent_at = %s"
                " where kind = 'officer_alert' and status = 'queued'",
                (site.now(),),
            )

    proposer = _forged_session(site, site.church.officer)
    new = propose_new_account(proposer)
    hush()
    change, _, _ = open_change(site)
    approver = _forged_session(site, second.user_id)
    approver.post(f"{site.base}/church/changes/{change}/approve")
    hush()
    site.later(timedelta(hours=72, minutes=5))
    apply_changes(services_of(site.stack), site.church.tenant_id, site.now())
    hush()
    site.run_mail()
    written = site.stack.sent.getvalue()[len(sent_before) :]
    active = site.rows("select id::text from provider_accounts where status = 'active'")
    assert active != [(new,)] or "account" in written.lower(), (
        "with only the program's database login the church's gifts now go to a new account,"
        " and no alert was ever written by the sender"
    )
