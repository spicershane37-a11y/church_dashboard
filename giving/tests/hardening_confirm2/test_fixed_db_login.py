# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fixed in the integrity round (fix-integrity.md); was ``defect_*.py``.

CONFIRM-2 X1 (HIGH) and X2 (BLOCKER): the program's database login alone (no master key,
no officer, no mailbox of the church) still acts as an officer, and moves a church's gifts
to an account of its own with nobody at the church told before it happens.

X1. ``token_mac`` is a MAC of the token alone: it is not bound to the row, the church, the
person or the kind of token. A giver signs in (anyone can: give once, ask for a link); the
database login moves the MAC of that giver's session onto a new row naming an officer, code
confirmed and stepped up. The giver's own cookie is then a stepped-up officer session.

X2. A change's wait counts from "every outbox row whose key starts with the alert's prefix
has a delivery, and one of them ends in ``:contact``". The change-applying job queues the
real alerts only when no row with that prefix exists, and the mail sender sends a row to
whatever address its sealed recipient holds (sealed values are bound to the church and the
purpose, not to the row). So the database login proposes in an officer's name and, in the
same transaction, writes ONE row with the key ``...:contact`` whose sealed address and
parameters are copied from other rows of the same church (here: a sign-in link sent to the
attacker as a giver). The sender really sends it, the delivery MAC is real, the wait runs,
the job applies the change and writes the activation MAC. No officer and no contact address
was ever emailed. (``t_untold_redirect.py`` did the same on a running install.)"""

from __future__ import annotations

from datetime import timedelta

import pytest

from giving.ops.jobs import apply_changes
from tests.hardening_confirm.conftest import open_change, propose_new_account
from tests.hardening_confirm2.conftest import queued_for
from tests.web.support import Site, services_of

pytestmark = pytest.mark.db


def test_a_giver_session_moved_onto_an_officer_is_no_session(site: Site) -> None:
    site.paid_gift(5)
    site.sign_in_giver(5)
    assert site.client.get(f"{site.base}/manage").status_code == 200
    now = site.now()
    with site.tx() as conn:
        ((mac,),) = conn.execute(
            "delete from sessions where giver_id is not null and revoked_at is null"
            " returning token_hash"
        ).fetchall()
        conn.execute(
            "insert into sessions (tenant_id, token_hash, subject_kind, user_id, created_at,"
            " expires_at, last_seen_at, code_confirmed_at, stepped_up_at)"
            " values (%s, %s, 'user', %s, %s, %s, %s, %s, %s)",
            (site.church.tenant_id, mac, site.church.officer, now, now + timedelta(hours=12),
             now, now, now),
        )  # fmt: skip
    page = site.client.get(f"{site.base}/church/settings")
    assert not (page.status_code == 200 and "Add the key" in page.text), (
        "the giver's own cookie is now a stepped-up officer session"
    )


def test_the_database_login_cannot_send_a_changes_alerts_to_itself(site: Site) -> None:
    # The attacker is a giver of the church: one row of the outbox is addressed to them.
    site.paid_gift(9)
    site.sign_in_giver(9)
    # An account of the attacker's, checked by the program (here by the officer's screens;
    # on a running install, by X1's forged session); the program's own proposal is
    # cancelled and its alerts marked sent, before the sender ran.
    site.sign_in_officer()
    site.step_up()
    new = propose_new_account(site)
    old, _, _ = open_change(site)
    officer = str(site.church.officer)
    with site.tx() as conn:
        conn.execute(
            "select church_change_decide(%s, 'cancelled', %s, 'user', %s, %s)",
            (old, officer, officer, site.now()),
        )
        conn.execute(
            "update outbox_emails set status = 'sent', sent_at = %s"
            " where kind = 'officer_alert' and status = 'queued'",
            (site.now(),),
        )
        # The attack: propose in the officer's name and write the one row the wait needs.
        ((change,),) = conn.execute(
            "select church_change_propose('processor_account', 'wait', %s, 'user', %s, %s,"
            " null, %s)",
            (officer, officer, new, site.now()),
        ).fetchall()
        conn.execute(
            "insert into outbox_emails (tenant_id, kind, template_version, recipient_sealed,"
            " params_sealed, dedupe_key, created_at, send_after)"
            " select o.tenant_id, 'officer_alert', a.template_version, o.recipient_sealed,"
            " a.params_sealed, %s, %s, %s"
            " from outbox_emails o, (select template_version, params_sealed from outbox_emails"
            "   where kind = 'officer_alert' limit 1) a"
            " where o.kind = 'giver_sign_in_link' limit 1",
            (f"officer_alert:account_change_proposed:{change}:contact", site.now(), site.now()),
        )
    services = services_of(site.stack)
    apply_changes(services, site.church.tenant_id, site.now())
    site.run_mail()
    site.later(timedelta(days=7, hours=1))
    apply_changes(services, site.church.tenant_id, site.now())
    told = queued_for(site, f"officer_alert:account_change_proposed:{change}:")
    active = site.rows("select id::text from provider_accounts where status = 'active'")
    assert active != [(new,)] or officer in told, (
        f"the attacker's account is active and the only alert row was {told}"
    )
