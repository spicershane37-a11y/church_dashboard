# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fixed in the integrity round (fix-integrity.md); was ``defect_*.py``.

CONFIRM-2 X5 (HIGH) and X6 (MEDIUM).

X5. ``role_grant`` (migration 0012) requires a new officer's start to be at least 24 hours
after ``greatest(p_at, db_now())``, but the program sets it to exactly ``at + 24 hours``,
with ``at`` read when the request began. On a real server ``db_now()`` is read later than
``at`` (by the time the request took, plus any clock difference), so every officer an officer
invites is refused ("a new officer takes effect after 24 hours"): no church can get a second
officer. The suite's ``db_now()`` follows the fake clock and equals ``at``, which hides it.
Seen with real clocks in practice mode: inviting the second officer on the People screen
answers 400 (``t_practice_walk.py``); and in SQL on the practice database:
``select role_grant(<user>, 'officer', <officer>, 'user', <officer>, now() + interval
'24 hours', now())`` raises. Here the request's ``at`` is 5 ms before the database's time.

X6. The anchor (N4's fix) is moved only by entries the program writes with a MAC. Entries the
database's own functions write carry no MAC by design: ``change.proposed``, ``change.approved``,
``change.cancelled``, ``change.stopped``, ``change.applied``, ``role.granted``. Those written
after the newest MACed entry are covered by nothing: the superuser, WITHOUT the master keys,
cuts them (and undoes what they record, here an officer's cancel of a change); the verifier
says ok, and the next MACed entry (``verify-audit``'s own ``operator.access``) seals the cut."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from giving.audit import verify_chain
from giving.contracts.authz import Role
from tests.hardening_confirm.conftest import open_change, propose_new_account
from tests.web.support import Site

pytestmark = pytest.mark.db


def test_an_officer_can_invite_an_officer_when_the_database_reads_its_clock_later(
    site: Site,
) -> None:
    with site.tx() as conn:
        user_id = site.stack.auth.invite_user(
            conn, name="Second Officer", email="second-officer@example.test",
            vault=site.stack.vault, at=site.now(),
        )  # fmt: skip
    request_began = site.now() - timedelta(milliseconds=5)
    with site.tx() as conn:
        site.stack.roles.grant_role(
            conn, user_id, Role.OFFICER, by=site.church.officer_principal(), at=request_began
        )


def test_a_cut_of_entries_the_database_wrote_is_seen(site: Site, superuser: Any) -> None:
    site.sign_in_officer()
    site.step_up()
    propose_new_account(site)
    change, _, _ = open_change(site)
    # The officer's cancel, on the screen (the review called the database function directly,
    # as the program then did; an entry written that way now has no MAC and is refused by
    # itself: ``test_an_entry_written_round_the_program_is_seen``).
    cancelled = site.post(f"{site.base}/church/changes/{change}/cancel")
    assert cancelled.status_code in {200, 303}, cancelled.text
    assert site.rows("select status from church_changes where id = %s", change) == [
        ("cancelled",)
    ]
    tenant = site.church.tenant_id
    with superuser.transaction():
        superuser.execute("set local session_replication_role = replica")
        superuser.execute(
            "update church_changes set status = 'pending', cancelled_at = null,"
            " cancelled_by = null where id = %s",
            (change,),
        )
        superuser.execute(
            "delete from audit_log where tenant_id = %s and action = 'change.cancelled'"
            " and seq = (select max(seq) from audit_log where tenant_id = %s)",
            (tenant, tenant),
        )
    with site.tx() as conn:
        result = verify_chain(conn, tenant_id=tenant, vault=site.stack.vault)
    assert not result.ok, "the officer's cancel was cut from the record and the record is 'ok'"


def test_an_entry_written_round_the_program_is_seen(site: Site) -> None:
    """The same cancel by calling the database's function directly (the program's login, no
    master key): its entry carries no MAC, and the record no longer verifies (fix-integrity
    item 8)."""
    site.sign_in_officer()
    site.step_up()
    propose_new_account(site)
    change, _, _ = open_change(site)
    officer = str(site.church.officer)
    with site.tx() as conn:
        conn.execute(
            "select church_change_decide(%s, 'cancelled', %s, 'user', %s, %s)",
            (change, officer, officer, site.now()),
        )
        result = verify_chain(conn, tenant_id=site.church.tenant_id, vault=site.stack.vault)
    assert (result.ok, str(result.problem)) == (False, "mac_missing")
