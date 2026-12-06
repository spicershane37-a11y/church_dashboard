# SPDX-License-Identifier: AGPL-3.0-or-later
"""CONFIRM-3: the database owner (``giving_owner``) or superuser, WITHOUT the master keys.

Each test is one finding of ``docs/build-notes/hardening/CONFIRM-3.md``; the reviewer's
``defect_owner.py``, collected now that it is fixed (``fix-integrity-2.md``). Where the fix
refuses earlier than the reviewer's steps went (no gift is started, no change is opened,
``upgrade-integrity`` refuses), the test says so, and checks the refusal was alerted.

* Y1 (BLOCKER) an account is used to take gifts if ANY activation row of it checks, or if it is
  in ``accounts_before_0012`` (no MAC at all): the owner switches the church back to an account
  it left, or to one it never chose, and the next gift lands there; nobody is told.
* Y2 (HIGH) deleting a row is seen by no MAC: an honest officer's role row deleted takes them
  out of every alert (and out of "eligible", so the change is left to wait); a newer contact
  change deleted makes an older contact row, put back MAC and all, check again.
* Y3 (HIGH) an officer disabled by a change that took effect is brought back by replaying
  their older users row: nothing compares it with the applied removal.
* Y4 (HIGH) a change ended by lapsing leaves no entry in the record, and ``status`` and
  ``expires_at`` are in no MAC: put back months later, it takes effect at once, its wait
  counted from the old deliveries, with no new alert before it.
* Y5 (MEDIUM) the contact address's stop is turned into a 30-day hold by bare columns
  (``override_from``; or two made-up "stopped by the contact address" rows).
* Y6 (HIGH, with the operator) ``upgrade-integrity`` gives a MAC to every row whose MAC is
  NULL whenever it is run: forged rows written by the owner are blessed.
"""

from __future__ import annotations

import json
import uuid
from datetime import timedelta
from typing import Any

import pytest

from giving.contracts.provider import MethodKind
from giving.integrity import recipients
from giving.ops.jobs import StepFailed, check_integrity
from giving.ops.upgrade import AlreadyUpgraded, upgrade_integrity
from tests.fixtures.factories import user_email
from tests.hardening_confirm.conftest import (
    alerts,
    open_change,
    propose_new_account,
    stop_links,
    superuser,
    use_stop_link,
)
from tests.hardening_integrity.conftest import as_church, owner, run_job, second_officer
from tests.web.support import Site, services_of

__all__ = ["owner", "superuser"]

pytestmark = pytest.mark.db


def _gift_on(site: Site, account: str, n: int) -> str:
    """Giver ``n`` gives; the processor account ``account`` is paid. Returns the account the
    program put the gift on."""
    answer = site.give(n)
    if "location" not in answer.headers:  # fix-integrity-2: giving refused, nothing charged
        return "refused"
    cs = answer.headers["location"].split("/")[-1]
    found = [c for c in answer.headers["location"].split("/") if c.startswith("cs_")]
    cs = found[0] if found else cs
    ((gift_account,),) = site.rows(
        "select provider_account_id::text from gifts where checkout_ref = %s", cs
    )
    site.stack.fakes.get(site.church.tenant_id, uuid.UUID(account)).complete_checkout(
        cs, method_kind=MethodKind.CARD
    )
    return str(gift_account)


def _switch_active(owner: Any, site: Site, to: str, *, stamp: bool = False) -> None:
    """The owner makes ``to`` the church's active account (one statement: the church must
    always have one). The activation guard lets the owner through by design."""
    as_church(owner, site)
    with owner.transaction():
        owner.execute("update provider_accounts set status = 'disabled' where status = 'active'")
        owner.execute(
            "update provider_accounts set status = 'active', activated_at = case when %s"
            " then db_now() else activated_at end where id = %s::uuid",
            (stamp, to),
        )


def _integrity_ok(site: Site) -> bool:
    try:
        check_integrity(services_of(site.stack), site.church.tenant_id, site.now())
    except StepFailed:
        return False
    return True


# --- Y1 ---------------------------------------------------------------------------------------


def test_y1_an_account_the_church_left_takes_no_gift(site: Site, owner: Any) -> None:
    old = str(site.church.account_id)
    second = second_officer(site)
    site.sign_in_officer()
    site.step_up()
    new = propose_new_account(site)
    change, _, _ = open_change(site)
    second.fresh_code()
    assert second.post(f"{site.base}/church/changes/{change}/approve").status_code in {200, 303}
    run_job(site)
    site.run_mail()
    site.later(timedelta(hours=73))
    run_job(site)
    assert site.rows("select id::text from provider_accounts where status = 'active'") == [(new,)]
    # The owner, no keys: back to the account the church left.
    _switch_active(owner, site, old)
    on = _gift_on(site, old, 41)
    assert on != old or not _integrity_ok(site), (
        "a gift was put on the account the church moved away from, and every check is ok"
    )


def test_y1_an_account_written_into_the_migrations_list_takes_no_gift(
    site: Site, owner: Any
) -> None:
    site.sign_in_officer()
    site.step_up()
    never = propose_new_account(site, 667)
    change, _, _ = open_change(site)
    site.post(f"{site.base}/church/changes/{change}/cancel")
    as_church(owner, site)
    owner.execute(
        "insert into accounts_before_0012 (tenant_id, account_id, account_ref)"
        " select tenant_id, id, account_ref from provider_accounts where id = %s",
        (never,),
    )
    _switch_active(owner, site, never, stamp=True)
    on = _gift_on(site, never, 42)
    assert on != never, "a gift was put on an account no change ever made active"


# --- Y2 ---------------------------------------------------------------------------------------


def test_y2_an_officer_whose_role_row_was_deleted_is_still_told(site: Site, owner: Any) -> None:
    second = second_officer(site)
    as_church(owner, site)
    owner.execute(
        "delete from user_roles where user_id = %s and role = 'officer'", (second.user_id,)
    )
    site.sign_in_officer()
    site.step_up()
    propose_new_account(site)
    if not site.rows("select 1 from church_changes where status in ('pending', 'approved')"):
        # fix-integrity-2: the change is refused (the manifest names the deleted officer), and
        # the deleted officer is told that a record failed its check.
        assert not _integrity_ok(site)
        assert str(second.user_id) in alerts(site, "integrity_failed")
        return
    _, mode, _ = open_change(site)
    run_job(site)
    told = alerts(site, "account_change_proposed")
    assert str(second.user_id) in told or not _integrity_ok(site), (
        f"mode {mode}; told {told}; the deleted officer is not told and every check is ok"
    )


def test_y2_an_older_contact_address_cannot_be_put_back_by_deleting_the_newer_change(
    site: Site, superuser: Any
) -> None:
    ((profile, set_by, mac),) = site.rows(
        "select profile::text, contact_change, contact_mac from tenant_settings"
    )
    with site.tx() as conn:
        site.stack.church_admin.propose_contact(
            conn, site.church.officer_principal(), "board-new@example.test", at=site.now()
        )
    site.run_mail()
    site.later(timedelta(days=7, hours=1))
    run_job(site)
    ((newer,),) = site.rows("select id::text from church_changes where kind = 'contact_email'")
    superuser.execute("set session_replication_role = replica")  # past the guards
    superuser.execute("delete from stop_tokens where change_id = %s", (newer,))
    superuser.execute("delete from church_changes where id = %s", (newer,))
    superuser.execute(
        "update tenant_settings set profile = %s::jsonb, contact_change = %s, contact_mac = %s"
        " where tenant_id = %s",
        (profile, set_by, mac, site.church.tenant_id),
    )
    superuser.execute("set session_replication_role = origin")
    with site.tx() as conn:
        try:
            now = recipients.contact_now(conn, site.church.tenant_id, vault=site.stack.vault)
        except recipients.Hostile:
            now = None
    older = json.loads(str(profile))["contact_email"]
    assert now != older or not _integrity_ok(site), (
        f"the contact address is back to {now} (not board-new@) and every check is ok"
    )


# --- Y3 ---------------------------------------------------------------------------------------


def test_y3_an_officer_disabled_by_a_change_stays_disabled(site: Site, owner: Any) -> None:
    second = second_officer(site, 65)
    ((status, mac),) = site.rows("select status, row_mac from users where id = %s", second.user_id)
    site.sign_in_officer()
    site.step_up()
    site.post(f"{site.base}/church/people/{second.user_id}/disable")
    run_job(site)
    site.run_mail()
    site.later(timedelta(hours=25))
    run_job(site)
    assert site.rows("select status from users where id = %s", second.user_id) == [("disabled",)]
    as_church(owner, site)
    owner.execute("alter table users disable trigger users_guard")  # its own table
    owner.execute(
        "update users set status = %s, row_mac = %s where id = %s", (status, mac, second.user_id)
    )
    owner.execute("alter table users enable trigger users_guard")
    second.post(f"{site.base}/church/sign-in", {"email": user_email(65)})
    second.use_link(second.last_link())
    second.later(timedelta(seconds=31))
    second.post(f"{site.base}/church/code", {"code": second.code()})
    page = second.client.get(f"{site.base}/church/settings")
    assert page.status_code != 200 or not _integrity_ok(site), (
        "the officer disabled by an applied change is an officer again, and every check is ok"
    )


# --- Y4 ---------------------------------------------------------------------------------------


def test_y4_a_lapsed_change_never_takes_effect(site: Site, owner: Any) -> None:
    site.sign_in_officer()
    site.step_up()
    new = propose_new_account(site)
    change, mode, _ = open_change(site)
    assert mode == "wait"
    run_job(site)
    site.run_mail()
    as_church(owner, site)
    owner.execute(
        "update church_changes set expires_at = proposed_at + interval '1 second' where id = %s",
        (change,),
    )
    site.later(timedelta(minutes=1))
    contact = stop_links(site)["contact"][0]
    use_stop_link(site, contact)  # the contact address presses its link: nothing happens
    site.later(timedelta(days=100))
    owner.execute(
        "update church_changes set status = 'pending', expires_at = db_now() + interval '30 days'"
        " where id = %s",
        (change,),
    )
    before = len(alerts(site, "account_change_proposed"))
    run_job(site)
    run_job(site)
    applied = site.rows("select status from church_changes where id = %s", change)
    active = site.rows("select id::text from provider_accounts where status = 'active'")
    assert applied != [("applied",)], (
        f"a change that lapsed was put back 100 days later and took effect at once ({active}"
        f" is {new}: {active == [(new,)]}); new announcements before it:"
        f" {len(alerts(site, 'account_change_proposed')) - before}"
    )


# --- Y5 ---------------------------------------------------------------------------------------


def _approved_change(site: Site) -> str:
    second = second_officer(site)
    site.sign_in_officer()
    site.step_up()
    propose_new_account(site)
    change, _, _ = open_change(site)
    second.fresh_code()
    assert second.post(f"{site.base}/church/changes/{change}/approve").status_code in {200, 303}
    run_job(site)
    site.run_mail()
    return change


def test_y5_the_contact_addresss_stop_is_not_disarmed_by_a_bare_column(
    site: Site, owner: Any
) -> None:
    change = _approved_change(site)
    as_church(owner, site)
    owner.execute("update church_changes set override_from = db_now() where id = %s", (change,))
    use_stop_link(site, stop_links(site)["contact"][0])
    assert site.rows("select status from church_changes where id = %s", change) == [
        ("cancelled",)
    ], "the contact address's stop did nothing: one column the owner wrote disarmed it"


def test_y5_made_up_earlier_stops_do_not_turn_the_contact_addresss_stop_into_a_hold(
    site: Site, owner: Any
) -> None:
    change = _approved_change(site)
    ((kind, account, ref, by, approver),) = site.rows(
        "select kind, account_id, account_ref, proposed_by, approved_by from church_changes"
        " where id = %s",
        change,
    )
    as_church(owner, site)
    for i in range(2):
        owner.execute(
            "insert into church_changes (tenant_id, id, seq, kind, mode, proposed_by, proposed_at,"
            " account_id, account_ref, status, approved_by, approved_at, effective_at,"
            " expires_at, cancelled_at, stopped_by) values (%s, %s, %s, %s, 'two_officer', %s,"
            " db_now() - interval '20 days', %s, %s, 'cancelled', %s,"
            " db_now() - interval '19 days', db_now() - interval '16 days',"
            " db_now() + interval '60 days', db_now() - interval '18 days', 'contact')",
            (site.church.tenant_id, uuid.uuid4(), 900000 + i, kind, by, account, ref, approver),
        )
    use_stop_link(site, stop_links(site)["contact"][0])
    assert site.rows("select status from church_changes where id = %s", change) == [
        ("cancelled",)
    ], "the contact address's first stop was held for 30 days on two made-up rows"


# --- Y6 ---------------------------------------------------------------------------------------


def test_y6_upgrade_integrity_run_again_blesses_nothing_written_since(
    site: Site, owner: Any
) -> None:
    as_church(owner, site)
    owner.execute(
        "update tenant_settings set profile = jsonb_set(profile, '{contact_email}',"
        " '\"attacker@example.test\"'), contact_mac = null where tenant_id = %s",
        (site.church.tenant_id,),
    )
    with pytest.raises(AlreadyUpgraded):  # fix-integrity-2: strictly once per church
        upgrade_integrity(services_of(site.stack), site.church.tenant_id)
    done = "nothing"
    with site.tx() as conn:
        try:
            now = recipients.contact_now(conn, site.church.tenant_id, vault=site.stack.vault)
        except recipients.Hostile:
            now = None
    assert now != "attacker@example.test", (
        f"upgrade-integrity, run again, sealed {done}: the owner's address is the contact"
    )
