# SPDX-License-Identifier: AGPL-3.0-or-later
"""CONFIRM N11 and N12 (LOW), fixed (fix-confirm item 3; migration 0012).

N11: the waits ran on the program's clock, bounded only by an allowance the migration invited
a self-hoster to raise. Now every wait on a sensitive change is counted with the database's
own clock (``db_now()``): a program whose clock runs ahead cannot shorten a wait, nor one
whose clock runs behind. (The test database's ``db_now()`` follows the tests' fake clock;
these tests then pass the functions a time that differs from it, as a wrong program clock
would.)

N12: a wait counts from when its alerts were handed to the mail sender (a delivery record
with the sender's MAC), so while mail is held (the global switch, or failures) the change
does not progress. Delivery records and stop tokens are guarded in the database."""

from __future__ import annotations

from datetime import timedelta

import psycopg
import pytest

from giving.contracts.authz import Role
from giving.contracts.reasons import SwitchReason
from giving.ops.jobs import JobRunner, apply_changes
from giving.ops.switches import SwitchName, set_global
from tests.hardening_confirm.conftest import open_change, propose_new_account
from tests.web.support import Site, services_of

pytestmark = pytest.mark.db


def test_a_program_clock_ahead_does_not_make_an_officer_active_early(site: Site) -> None:
    third = site.person(77, Role.LEADER)
    with site.tx() as conn:
        conn.execute(
            "select role_grant(%s, 'officer', %s, 'user', %s, %s, %s)",
            (third.user_id, site.church.officer, str(site.church.officer),
             site.now() + timedelta(hours=24), site.now()),
        )  # fmt: skip
        # Asked with a program clock two days ahead, the database's own clock still says no.
        ((ahead,),) = conn.execute(
            "select is_active_officer(%s, %s)", (third.user_id, site.now() + timedelta(days=2))
        ).fetchall()
    assert ahead is False
    site.later(timedelta(hours=25))
    with site.tx() as conn:
        ((now,),) = conn.execute(
            "select is_active_officer(%s, %s)", (third.user_id, site.now())
        ).fetchall()
    assert now is True


def test_a_program_clock_behind_cannot_shorten_a_grants_wait(site: Site) -> None:
    third = site.person(78, Role.LEADER)
    behind = site.now() - timedelta(days=3)
    # Dated three days back, the grant is refused: the record takes no entry dated before
    # its latest (the integrity round: before, the 24-hour rule refused it).
    with pytest.raises(psycopg.errors.RaiseException, match="dated before"), site.tx() as conn:
        conn.execute(  # effective "24 hours after" a program time three days behind
            "select role_grant(%s, 'officer', %s, 'user', %s, %s, %s)",
            (third.user_id, site.church.officer, str(site.church.officer),
             behind + timedelta(hours=24), behind),
        )  # fmt: skip
    # Dated now, with a start from a clock three days behind: CONFIRM-2 X5 (migration 0013),
    # the database sets the start from its own clock, 24 hours on.
    with site.tx() as conn, conn.transaction(force_rollback=True):
        conn.execute(
            "select role_grant(%s, 'officer', %s, 'user', %s, %s, %s)",
            (third.user_id, site.church.officer, str(site.church.officer),
             behind + timedelta(hours=24), site.now()),
        )  # fmt: skip
        ((effective, db),) = conn.execute(
            "select effective_at, db_now() from user_roles where user_id = %s and role = 'officer'",
            (third.user_id,),
        ).fetchall()
        assert effective >= db + timedelta(hours=24)


def test_a_change_records_the_databases_time_not_the_programs(site: Site) -> None:
    site.sign_in_officer()
    site.step_up()
    propose_new_account(site)
    change, _, _ = open_change(site)
    ((proposed, db),) = site.rows(
        "select proposed_at, db_now() from church_changes where id = %s", change
    )
    assert proposed == db  # the test database's clock is the fake one: the same instant
    # A waiting privacy change proposed with a program clock four minutes behind still waits
    # 7 days by the database's clock.
    with site.tx() as conn:
        seq = conn.execute(
            "select policy_propose(%s, 'user', %s, '{}'::jsonb, %s, %s, '{}', %s, 'wait')",
            (site.church.officer, str(site.church.officer), "0" * 64,
             site.now() + timedelta(days=11), site.now() - timedelta(minutes=4)),
        ).fetchall()[0][0]  # fmt: skip
        ((effective, now),) = conn.execute(
            "select effective_at, db_now() from policy_proposals where seq = %s", (seq,)
        ).fetchall()
    assert effective >= now + timedelta(days=7)
    with pytest.raises(psycopg.Error, match="time has come"), site.tx() as conn:
        conn.execute("select policy_apply(%s, %s)", (seq, site.now() + timedelta(days=8)))


def test_held_mail_holds_the_change(site: Site) -> None:
    """The global mail switch holds the alerts: the change's wait does not start."""
    second = site.person(73, Role.OFFICER, settle=timedelta(days=91))
    site.sign_in_officer()
    site.step_up()
    old = site.rows("select id from provider_accounts where status = 'active'")
    propose_new_account(site)
    change, _, _ = open_change(site)
    second.fresh_code()
    second.post(f"{site.base}/church/changes/{change}/approve")
    services = services_of(site.stack)
    set_global(services, SwitchName.MAIL, off=True, reason=SwitchReason.MAINTENANCE, at=site.now())
    JobRunner(services).run("outbox")
    site.later(timedelta(days=10))
    apply_changes(services, site.church.tenant_id, site.now())
    assert site.rows("select status from church_changes where id = %s", change) == [("approved",)]
    assert site.rows("select id from provider_accounts where status = 'active'") == old


def test_delivery_records_and_stop_tokens_are_guarded(site: Site) -> None:
    site.sign_in_officer()
    site.step_up()
    propose_new_account(site)
    change, _, _ = open_change(site)
    ((queued,),) = site.rows(
        "select id from outbox_emails where status = 'queued' and kind = 'officer_alert'"
        " order by dedupe_key limit 1"
    )
    with pytest.raises(psycopg.Error, match="marked sent"), site.tx() as conn:
        conn.execute(
            "insert into outbox_deliveries (tenant_id, outbox_id, sent_at, key_version, mac)"
            " values (%s, %s, db_now(), 1, %s)",
            (site.church.tenant_id, queued, b"\x01" * 32),
        )
    site.run_mail()
    ((sent,),) = site.rows(
        "select o.id from outbox_emails o join outbox_deliveries d on d.outbox_id = o.id"
        " order by o.dedupe_key limit 1"
    )
    for sql in ("update outbox_deliveries set sent_at = sent_at where outbox_id = %s",
                "delete from outbox_deliveries where outbox_id = %s"):  # fmt: skip
        with pytest.raises(psycopg.Error), site.tx() as conn:
            conn.execute(sql, (sent,))
    with pytest.raises(psycopg.Error), site.tx() as conn:
        conn.execute("update stop_tokens set used_at = db_now() where change_id = %s", (change,))
    with pytest.raises(psycopg.Error), site.tx() as conn:
        conn.execute("delete from stop_tokens where change_id = %s", (change,))
