# SPDX-License-Identifier: AGPL-3.0-or-later
"""Changing where the church's money goes (hardening fix A item 1; R3 F1, F12, R2 F3), on
the real stack with the web app and the change-applying job.

* The church's first account is used at once; every officer and the contact address told.
* A different account is proposed: the old one keeps receiving; every officer and the
  contact address told at each step; a second, eligible officer approves; it then waits 72
  hours; any officer may cancel. With no eligible second officer it waits 7 days instead.
* When it takes effect, repeating gifts saved with the old account are paused and their
  givers told, saved methods blocked, processor customers forgotten; the next gift is made
  on the new account.
* A new key for the same processor account is an ordinary change, at once.
* The job probes the key again first and drops the change if it is no longer safe or now
  reaches another account.
* The database refuses every other way to make an account active."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import timedelta
from uuid import UUID

import psycopg
import pytest

from giving.contracts.authz import Role
from giving.contracts.provider import MethodKind
from giving.core.ids import ProviderAccountId
from giving.ops.jobs import apply_changes
from giving.web import wording
from tests.fixtures.factories import SAFE_CAPABILITIES, restricted_key
from tests.web.support import Site, services_of

pytestmark = pytest.mark.db

ELIGIBLE = timedelta(days=91)  # CONFIRM N1: not linked to the proposer within 90 days
WAIT_72 = timedelta(hours=72)


def _monthly(site: Site, n: int = 1) -> str:
    answer = site.give(n, frequency="monthly")
    ref = re.search(r"(cs_[A-Za-z0-9_]+)", answer.headers["location"])
    assert ref is not None
    site.fake().complete_checkout(ref.group(1), method_kind=MethodKind.CARD)
    ((gift_id, schedule_id),) = site.rows(
        "select id, schedule_id::text from gifts where checkout_ref = %s", ref.group(1)
    )
    assert "Thank you" in site.client.get(f"{site.base}/give/return/{gift_id}").text
    return str(schedule_id)


def _new_key(site: Site, n: int = 666, *, same_account: bool = False) -> tuple[str, int]:
    """The officer adds a key, its secret, and asks to use it. Returns the new account and
    the page's status."""
    page = site.post(
        f"{site.base}/church/processor",
        {"processor": "fake", "mode": "test", "key": restricted_key(n)},
    )
    assert page.status_code == 200, page.text
    ((account,),) = site.rows(
        "select id::text from provider_accounts where status = 'pending'"
        " order by created_at desc limit 1"
    )
    if same_account:  # the fake processor answers the new key as the same account
        old = site.fake().account_ref
        site.stack.fakes.provider(
            site.church.tenant_id, ProviderAccountId(UUID(account)), webhook_secret=None,
            account_ref=old,
        )  # fmt: skip
    secret = site.post(f"{site.base}/church/processor/{account}/secret", {"secret": "whsec_FAKE6"})
    assert secret.status_code == 303
    used = site.post(f"{site.base}/church/processor/{account}/activate")
    return account, used.status_code


def _active(site: Site) -> list[str]:
    return [
        str(a) for (a,) in site.rows("select id from provider_accounts where status = 'active'")
    ]


def _alerts(site: Site, code: str) -> list[str]:
    return [
        str(k).rsplit(":", 1)[1]
        for (k,) in site.rows(
            "select dedupe_key from outbox_emails where dedupe_key like %s order by dedupe_key",
            f"officer_alert:{code}:%",
        )
    ]


def _change_id(site: Site) -> str:
    ((change,),) = site.rows("select id::text from church_changes where status in"
                             " ('pending', 'approved')")  # fmt: skip
    return str(change)


def _run_job(site: Site) -> None:
    apply_changes(services_of(site.stack), site.church.tenant_id, site.now())


def test_the_first_account_is_used_at_once_and_everyone_is_told(site: Site) -> None:
    assert _active(site) == [str(site.church.account_id)]
    told = _alerts(site, "account_connected")
    assert "contact" in told
    assert str(site.church.officer) in told
    ((mode, status),) = site.rows("select mode, status from church_changes")
    assert (mode, status) == ("first", "applied")


def test_a_different_account_waits_for_a_second_officer_and_72_hours(site: Site) -> None:
    schedule = _monthly(site)
    second = site.person(63, Role.OFFICER, settle=ELIGIBLE)
    site.sign_in_officer()
    site.step_up()
    old = str(site.church.account_id)
    new, status = _new_key(site)
    assert status == 200
    assert _active(site) == [old]  # the old account keeps receiving
    proposed = _alerts(site, "account_change_proposed")
    assert sorted(proposed) == sorted(["contact", str(site.church.officer), str(second.user_id)])
    page = site.client.get(f"{site.base}/church/settings").text
    assert wording.ACCOUNT_CHANGE_TITLE.replace("'", "&#39;") in page
    assert f"/church/changes/{_change_id(site)}/approve" not in page  # not to the proposer
    # The proposer cannot approve it, even by posting.
    own = site.post(f"{site.base}/church/changes/{_change_id(site)}/approve")
    assert "a different officer must approve it" in own.text
    # A gift now still goes to the old account.
    answer = site.give(n=9)
    ref = re.search(r"(cs_[A-Za-z0-9_]+)", answer.headers["location"]).group(1)  # type: ignore[union-attr]
    assert site.rows("select provider_account_id::text from gifts where checkout_ref = %s",
                     ref) == [(old,)]  # fmt: skip
    second.fresh_code()
    approved = second.post(f"{site.base}/church/changes/{_change_id(site)}/approve")
    assert wording.CHANGE_APPROVED in approved.text.replace("&#39;", "'")
    assert "contact" in _alerts(site, "account_change_approved")
    change = _change_id(site)
    # CONFIRM N12: the 72 hours count from when every alert was handed to the mail sender.
    site.later(timedelta(hours=2))
    _run_job(site)
    assert site.rows("select church_change_due_at(%s)", change) == [(None,)]
    site.run_mail()
    site.later(WAIT_72 - timedelta(minutes=5))
    _run_job(site)
    assert _active(site) == [old]  # not yet
    # Nor can the program's login apply it early, past the job's own check (R7: each layer).
    with pytest.raises(psycopg.Error, match="time has come"), site.tx() as conn:
        conn.execute("select church_change_apply(%s, %s)", (change, site.now()))
    site.later(timedelta(minutes=10))
    _run_job(site)
    assert _active(site) == [new]
    assert site.rows("select status from provider_accounts where id = %s", old) == [("disabled",)]
    assert site.rows("select status from church_changes where id = %s", change) == [("applied",)]
    # The repeating gift is paused, never charged on the new account; its giver is told,
    # but only 7 days later, with the officers' "complete" alert (CONFIRM N14).
    assert site.rows("select status from schedules where id = %s", schedule) == [("paused",)]
    assert site.rows(
        "select count(*) from outbox_emails where kind = 'schedule_paused' and send_after = %s",
        site.now() + timedelta(days=7),
    ) == [(1,)]
    assert "contact" in _alerts(site, "account_change_complete")
    site.run_mail()
    assert site.rows(
        "select count(*) from outbox_emails where kind = 'schedule_paused' and status = 'queued'"
    ) == [(1,)]
    assert site.rows("select distinct status from payment_methods") == [("blocked",)]
    assert site.rows("select count(*) from givers where processor_customer_ref is not null") == [
        (0,)
    ]
    assert "contact" in _alerts(site, "account_changed")
    # The next gift is made on the new account.
    answer = site.give(n=10)
    ref = re.search(r"(cs_[A-Za-z0-9_]+)", answer.headers["location"]).group(1)  # type: ignore[union-attr]
    assert site.rows("select provider_account_id::text from gifts where checkout_ref = %s",
                     ref) == [(new,)]  # fmt: skip
    # The paused gift cannot be resumed on the old account's card.
    with site.tx() as conn, pytest.raises(Exception, match="method"):
        site.stack.scheduler.resume_schedule(conn, UUID(schedule), at=site.now())  # type: ignore[arg-type]


def test_with_no_eligible_second_officer_it_waits_7_days(site: Site) -> None:
    site.person(64, Role.OFFICER)  # made by the officer a day ago: not eligible
    site.sign_in_officer()
    site.step_up()
    old = str(site.church.account_id)
    new, _ = _new_key(site)
    ((mode,),) = site.rows("select mode from church_changes where status = 'pending'")
    assert mode == "wait"
    page = site.client.get(f"{site.base}/church/settings").text.replace("&#39;", "'")
    assert "so it waits and takes effect no sooner than" in page
    site.run_mail()
    site.later(timedelta(days=7) - timedelta(minutes=5))
    _run_job(site)
    assert _active(site) == [old]
    site.later(timedelta(minutes=10))
    _run_job(site)
    assert _active(site) == [new]


def test_any_officer_cancels_it_and_everyone_is_told(site: Site) -> None:
    site.sign_in_officer()
    site.step_up()
    old = str(site.church.account_id)
    new, _ = _new_key(site)
    change = _change_id(site)
    cancelled = site.post(f"{site.base}/church/changes/{change}/cancel")
    assert wording.CHANGE_CANCELLED in cancelled.text
    assert "contact" in _alerts(site, "change_cancelled")
    site.later(timedelta(days=8))
    _run_job(site)
    assert _active(site) == [old]
    assert site.rows("select status from provider_accounts where id = %s", new) == [("pending",)]


def test_an_officer_brought_in_by_the_proposer_cannot_approve(site: Site) -> None:
    eligible = site.person(63, Role.OFFICER, settle=ELIGIBLE)
    fresh = site.person(65, Role.OFFICER)  # the proposer made them yesterday
    site.sign_in_officer()
    site.step_up()
    _new_key(site)
    fresh.fresh_code()
    refused = fresh.post(f"{site.base}/church/changes/{_change_id(site)}/approve")
    assert wording.NOT_ELIGIBLE in refused.text.replace("&#39;", "'")
    # The database refuses it too, without the page's own check (R7: each layer).
    with pytest.raises(psycopg.errors.InsufficientPrivilege), site.tx() as conn:
        conn.execute(
            "select church_change_decide(%s, 'approved', %s, 'user', %s, %s)",
            (_change_id(site), fresh.user_id, str(fresh.user_id), site.now()),
        )
    assert site.rows("select status from church_changes where status <> 'applied'") == [
        ("pending",)
    ]
    del eligible


def test_a_new_key_for_the_same_account_is_used_at_once(site: Site) -> None:
    site.sign_in_officer()
    site.step_up()
    new, status = _new_key(site, same_account=True)
    assert status == 303
    assert _active(site) == [new]
    assert "contact" in _alerts(site, "account_key_replaced")
    assert site.rows("select mode from church_changes where account_id = %s", new) == [
        ("same_account",)
    ]


@pytest.mark.parametrize("what", ["unsafe", "another_account"])
def test_the_change_is_dropped_if_the_key_changed_meanwhile(site: Site, what: str) -> None:
    eligible = site.person(63, Role.OFFICER, settle=ELIGIBLE).user_id
    site.sign_in_officer()
    site.step_up()
    old = str(site.church.account_id)
    new, _ = _new_key(site)
    change = _change_id(site)
    with site.tx() as conn:  # the eligible officer approves (the database checks it)
        conn.execute(
            "select church_change_decide(%s, 'approved', %s, 'user', %s, %s)",
            (change, eligible, str(eligible), site.now()),
        )
    _run_job(site)  # the job queues the approval's alert the direct call never queued
    site.run_mail()
    fake = site.stack.fakes.get(site.church.tenant_id, ProviderAccountId(UUID(new)))
    if what == "unsafe":
        fake._capabilities = replace(SAFE_CAPABILITIES, can_refund=True)
    else:
        fake.account_ref = "acct_FAKEsomeoneelse"
    site.later(WAIT_72 + timedelta(minutes=1))
    _run_job(site)
    assert _active(site) == [old]
    ((status,),) = site.rows("select status from church_changes where id = %s", change)
    assert status == "cancelled"
    reason = "key_unsafe" if what == "unsafe" else "another_account"
    assert site.rows(
        "select data::jsonb ->> 'reason' from audit_log where action = 'change.cancelled'"
    ) == [(reason,)]


def test_the_database_refuses_every_other_way_to_make_an_account_active(site: Site) -> None:
    """R3 F12, R2 F3: the program's login cannot make an account active itself, whatever it
    writes in ``capabilities``; nor through the change functions without their rules."""
    site.sign_in_officer()
    site.step_up()
    new, _ = _new_key(site)
    change = _change_id(site)
    officer = site.church.officer
    attempts = [
        ("update provider_accounts set status = 'active' where id = %s", (new,)),
        ("update provider_accounts set activated_at = now() where id = %s", (new,)),
        ("select church_change_apply(%s, %s)", (change, site.now())),  # not approved
        (  # the first-account path, for a church that has had one
            "select church_change_propose('processor_account', 'first', null, 'system',"
            " 'giving', %s, null, %s)",
            (new, site.now()),
        ),
        (  # the same-account path, for another account
            "select church_change_propose('processor_account', 'same_account', null,"
            " 'system', 'giving', %s, null, %s)",
            (new, site.now()),
        ),
        (  # approved by its own proposer
            "select church_change_decide(%s, 'approved', %s, 'user', %s, %s)",
            (change, officer, str(officer), site.now()),
        ),
        (  # left to wait while another officer could approve: there is none, so allowed;
            # but a second open change of the same kind is refused
            "select church_change_propose('processor_account', 'wait', %s, 'user', %s, %s,"
            " null, %s)",
            (officer, str(officer), new, site.now()),
        ),
    ]
    for sql, args in attempts:
        with pytest.raises(psycopg.Error), site.tx() as conn:
            conn.execute(sql, args)
    # The old account stepped down first, so only the guard stands in the way (the one
    # active account per church rule would refuse the bare update above on its own).
    with pytest.raises(psycopg.errors.InsufficientPrivilege), site.tx() as conn:
        conn.execute(
            "update provider_accounts set status = 'disabled' where id = %s",
            (site.church.account_id,),
        )
        conn.execute("update provider_accounts set status = 'active' where id = %s", (new,))
    assert _active(site) == [str(site.church.account_id)]
    # Nor can it change the contact address (told of every change) past the change rules.
    with pytest.raises(psycopg.errors.InsufficientPrivilege), site.tx() as conn:
        conn.execute(
            "update tenant_settings set profile = jsonb_set(profile, '{contact_email}',"
            " '\"elsewhere@example.test\"')"
        )
