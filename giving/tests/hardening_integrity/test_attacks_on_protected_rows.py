# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fix-integrity item 10: for each table whose rows a security decision depends on, someone
with the program's database login (``giving_app``) or the database's owner, but without the
master keys, inserts a row, changes one, copies one from another row, or puts back an older
one. The program refuses each and records it (``integrity_events``), and every officer is
alerted (``AlertCode.INTEGRITY_FAILED``).

What is **not** refused, and why, is in ``fix-integrity.md`` ("What remains"): a row put back
exactly as it was, MAC and all, while nothing else in the record contradicts it (a session
that was signed out, given back to whoever holds its cookie; a user's or the contact
address's older state, by the owner)."""

from __future__ import annotations

import secrets
from datetime import timedelta
from typing import Any

import pytest

from giving.auth.tokens import token_mac
from giving.contracts.authz import Role
from giving.ops.jobs import StepFailed, check_integrity
from tests.fixtures.factories import owner_tx, resigned_state, restricted_key, user_email
from tests.hardening_confirm.conftest import open_change, propose_new_account, superuser
from tests.hardening_integrity.conftest import (
    as_church,
    events,
    integrity_alerts,
    owner,
    run_job,
    second_officer,
)
from tests.web.support import Site, browser, csrf_of, services_of

__all__ = ["owner", "superuser"]

pytestmark = pytest.mark.db


def _refused(site: Site, purpose: str) -> None:
    assert purpose in {p for _, p in events(site)}, events(site)
    assert integrity_alerts(site) > 0


def _alert_everyone(site: Site) -> None:
    """An alert to every officer and the contact address, about nothing in particular."""
    from giving.contracts.email import Recipient, RecipientKind, TemplateKind

    with site.tx() as conn:
        site.stack.outbox(
            conn, kind=TemplateKind.OFFICER_ALERT,
            recipient=Recipient(RecipientKind.OFFICERS_AND_CONTACT),
            params={"alert": "policy_changed", "subject_id": str(site.church.tenant_id),
                    "day": site.now().date().isoformat()},
            vault=site.stack.vault, at=site.now(),
        )  # fmt: skip


def _layer(site: Site, alone: bool) -> str:
    """Since fix-integrity-2 the church's signed manifest catches each of these first (its
    rows differ from what the program signed: ``integrity.manifest``). With ``alone``, the
    manifest is signed again over the attack (as only someone with the master keys could),
    so the row's own MAC must catch it by itself: each layer is shown to work alone. Returns
    the purpose the first finding is recorded under."""
    if not alone:
        return "manifest"
    with site.tx() as conn:
        resigned_state(conn, site.church.tenant_id, vault=site.stack.vault, at=site.now())
    return ""


def _signed_in(site: Site) -> bool:
    return site.client.get(f"{site.base}/church/settings").status_code == 200


# --- Sessions --------------------------------------------------------------------------------


def test_a_session_row_inserted_with_a_copied_mac_is_no_session(site: Site) -> None:
    site.sign_in_officer()
    token = secrets.token_urlsafe(32)
    now = site.now()
    with site.tx() as conn:
        ((mac,),) = conn.execute(
            "select row_mac from sessions where user_id = %s and revoked_at is null",
            (site.church.officer,),
        ).fetchall()
        conn.execute(
            "insert into sessions (tenant_id, token_hash, subject_kind, user_id, created_at,"
            " expires_at, last_seen_at, code_confirmed_at, stepped_up_at, row_mac)"
            " values (%s, %s, 'user', %s, %s, %s, %s, %s, %s, %s)",
            (site.church.tenant_id, token_mac(site.stack.vault, token), site.church.officer,
             now, now + timedelta(hours=12), now, now, now, mac),
        )  # fmt: skip
    forged = browser(site.app, ("192.0.2.210", 1))
    forged.cookies.set("giving_session", token, path=f"/c/{site.church.slug}")
    assert forged.get(f"{site.base}/church/settings").status_code != 200
    _refused(site, "session")


@pytest.mark.parametrize("who", ["giving_app", "owner"])
def test_a_session_changed_to_look_stepped_up_is_refused(site: Site, owner: Any, who: str) -> None:
    site.sign_in_officer()
    update = "update sessions set stepped_up_at = %s where user_id = %s and revoked_at is null"
    if who == "owner":
        as_church(owner, site)
        owner.execute(update, (site.now(), site.church.officer))
    else:
        with site.tx() as conn:
            conn.execute(update, (site.now(), site.church.officer))
    assert not _signed_in(site)
    _refused(site, "session")


# --- Sign-in links and stop links --------------------------------------------------------------


def test_a_sign_in_link_row_with_a_copied_mac_signs_nobody_in(site: Site) -> None:
    site.sign_in_officer()  # one real link, used
    token = secrets.token_urlsafe(32)
    with site.tx() as conn:
        ((mac,),) = conn.execute(
            "select row_mac from login_tokens order by created_at desc limit 1"
        ).fetchall()
        conn.execute(
            "insert into login_tokens (tenant_id, token_hash, purpose, user_id, created_at,"
            " expires_at, row_mac) values (%s, %s, 'user_sign_in', %s, %s, %s, %s)",
            (site.church.tenant_id, token_mac(site.stack.vault, token), site.church.officer,
             site.now(), site.now() + timedelta(minutes=10), mac),
        )  # fmt: skip
    reader = browser(site.app, ("192.0.2.211", 1))
    page = reader.get(f"{site.base}/sign-in/user/{token}")
    used = reader.post(f"{site.base}/sign-in/user", data={"csrf": csrf_of(page), "token": token})
    assert used.status_code != 303
    _refused(site, "login_token")


@pytest.mark.parametrize("who", ["giving_app", "owner"])
def test_a_stop_link_row_inserted_with_a_copied_mac_stops_nothing(
    site: Site, owner: Any, who: str
) -> None:
    site.sign_in_officer()
    site.step_up()
    propose_new_account(site)
    change, _, _ = open_change(site)
    site.run_mail()
    token = secrets.token_urlsafe(32)
    insert = (
        "insert into stop_tokens (tenant_id, token_mac, change_id, recipient, created_at,"
        " row_mac) select tenant_id, %s, change_id, recipient, created_at, row_mac"
        " from stop_tokens where change_id = %s limit 1"
    )
    args = (token_mac(site.stack.vault, token), change)
    if who == "owner":
        as_church(owner, site)
        owner.execute(insert, args)
    else:
        with site.tx() as conn:
            conn.execute(insert, args)
    link = f"{site.base}/stop/{token}"
    reader = browser(site.app, ("192.0.2.212", 1))
    reader.post(link, data={"csrf": csrf_of(reader.get(link))})
    assert site.rows("select status from church_changes where id = %s", change) == [("pending",)]
    _refused(site, "stop_token")


# --- People: roles and status ------------------------------------------------------------------


@pytest.mark.parametrize("alone", [False, True])
def test_a_role_row_made_round_the_program_is_no_role(site: Site, owner: Any, alone: bool) -> None:
    clerk = site.person(65, Role.BOOKKEEPER)
    as_church(owner, site)
    owner.execute(
        "insert into user_roles (tenant_id, user_id, role, granted_at, granted_by, effective_at,"
        " row_mac) select tenant_id, %s, 'officer', granted_at, granted_by, effective_at, row_mac"
        " from user_roles where user_id = %s and role = 'officer'",
        (clerk.user_id, site.church.officer),
    )
    first = _layer(site, alone)
    assert clerk.client.get(f"{site.base}/church/settings").status_code in {403, 404}
    _refused(site, first or "user_role")


@pytest.mark.parametrize("alone", [False, True])
def test_a_role_granted_by_calling_the_database_directly_is_no_role(
    site: Site, alone: bool
) -> None:
    clerk = site.person(66, Role.BOOKKEEPER)
    with site.tx() as conn:  # the database's own rules let an officer grant it...
        conn.execute(
            "select role_grant(%s, 'officer', %s, 'user', %s, null, %s)",
            (clerk.user_id, site.church.officer, str(site.church.officer), site.now()),
        )
    first = _layer(site, alone)
    site.later(timedelta(hours=25))  # ... and it takes effect a day later
    clerk.sign_in_officer(email=user_email(66), user_id=clerk.user_id)
    assert clerk.client.get(f"{site.base}/church/settings").status_code in {403, 404}
    _refused(site, first or "user_role")


def test_an_officers_status_changed_by_the_owner_is_refused(site: Site, owner: Any) -> None:
    site.sign_in_officer()
    as_church(owner, site)
    owner.execute("update users set status = 'invited' where id = %s", (site.church.officer,))
    owner.execute("update users set status = 'active' where id = %s", (site.church.officer,))
    owner.execute(
        "update users set row_mac = (select row_mac from users where id <> %s limit 1)"
        " where id = %s",
        (site.church.officer, site.church.officer),
    )
    assert not _signed_in(site)
    _refused(site, "user")


# --- The contact address -----------------------------------------------------------------------


@pytest.mark.parametrize("alone", [False, True])
def test_a_contact_address_written_by_the_owner_is_never_sent_to(
    site: Site, owner: Any, alone: bool
) -> None:
    site.sign_in_officer()
    site.step_up()
    as_church(owner, site)
    owner.execute(
        "update tenant_settings set profile = jsonb_set(profile, '{contact_email}',"
        " '\"attacker@example.test\"')"
    )
    first = _layer(site, alone)
    # No change can be proposed while it stands (the proposal binds who is told) ...
    site.post(f"{site.base}/church/processor",
              {"processor": "fake", "mode": "test", "key": restricted_key(667)})  # fmt: skip
    assert site.rows("select count(*) from church_changes where status = 'pending'") == [(0,)]
    # ... the daily sweep finds it (and, as it stands, the manifest differing too), and the
    # officers are told; the address never is.
    with pytest.raises(StepFailed, match=f"integrity_failed_{2 if first else 1}"):
        check_integrity(services_of(site.stack), site.church.tenant_id, site.now())
    _refused(site, "contact")
    if not first:
        # The manifest signed over the attacker's address: the contact row's own check
        # still refuses it and records it. (Who is then told is the address that manifest
        # names: with the master keys, anything goes.)
        return
    _refused(site, first)
    site.run_mail()
    assert "a***@example.test" not in site.stack.sent.getvalue()


def test_a_first_contact_address_given_on_the_screens_is_trusted(
    site: Site, superuser: Any
) -> None:
    """A church with no contact address (as one made before it had to have one): the first
    one, given by an officer on the settings page, gets its MAC there and is sent to."""
    superuser.execute("set session_replication_role = replica")
    superuser.execute(
        "update tenant_settings set profile = jsonb_set(profile, '{contact_email}', 'null'),"
        " contact_mac = null where tenant_id = %s",
        (site.church.tenant_id,),
    )
    superuser.execute("set session_replication_role = origin")
    site.sign_in_officer()
    site.step_up()
    with site.tx() as conn:
        p = site.stack.tenancy.get_profile(conn)
    form = {
        "legal_name": p.legal_name or "", "display_name": p.display_name or "",
        "address": "\n".join(p.address_lines or ()), "phone": p.phone or "",
        "contact_email": "office-first@example.test", "tax_id": p.tax_id or "",
        "website": p.website or "",
    }  # fmt: skip
    assert site.post(f"{site.base}/church/settings/profile", form).status_code in {200, 303}
    _alert_everyone(site)
    assert site.rows(
        "select count(*) from outbox_emails where dedupe_key like %s",
        "officer_alert:policy_changed:%:contact",
    ) == [(1,)]


@pytest.mark.parametrize("alone", [False, True])
def test_an_older_contact_address_put_back_by_the_owner_is_never_sent_to(
    site: Site, superuser: Any, alone: bool
) -> None:
    """The superuser keeps the contact row (address, MAC and all) and puts it back after a contact
    change took effect: its MAC still checks, but it does not name the newest contact change
    that took effect, so it is refused and never sent to."""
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
    assert site.rows("select profile ->> 'contact_email' from tenant_settings") == [
        ("board-new@example.test",)
    ]
    superuser.execute("set session_replication_role = replica")  # past the settings guard
    superuser.execute(
        "update tenant_settings set profile = %s::jsonb, contact_change = %s, contact_mac = %s"
        " where tenant_id = %s",
        (profile, set_by, mac, site.church.tenant_id),
    )
    superuser.execute("set session_replication_role = origin")
    if alone:
        # The manifest signed over the put-back row: the contact row's own check (it does
        # not name the newest contact change) still refuses it and records it. (Who is then
        # told is the address that manifest names: with the master keys, anything goes.)
        _layer(site, alone)
        _alert_everyone(site)
        _refused(site, "contact")
        return
    site.run_mail()  # what was queued before (the old address is told of the change)
    sent_before = len(site.stack.sent.getvalue())
    _alert_everyone(site)
    # The contact address is still told: the newest one, which the last signed manifest
    # names (CONFIRM-3 Y2), never the older one put back.
    assert site.rows(
        "select count(*) from outbox_emails where dedupe_key like %s",
        "officer_alert:policy_changed:%:contact",
    ) == [(1,)]
    site.run_mail()
    blocks = site.stack.sent.getvalue()[sent_before:].split("----- outbox email ")
    told = [b.split("To: ", 1)[1].split("\n", 1)[0] for b in blocks
            if "Who may see what has changed" in b]  # fmt: skip
    officers = site.rows(
        "select count(*) from outbox_emails where dedupe_key like %s and dedupe_key not like %s",
        "officer_alert:policy_changed:%",
        "%:contact",
    )[0][0]
    # The officers (officer...@) and the newest contact address (board-new@); the older
    # one (office...@, masked the same as the officers') only as often as there are officers.
    assert sorted(told) == sorted(["b***@example.test"] + ["o***@example.test"] * officers)
    _refused(site, "contact")


# --- Changes and their steps -------------------------------------------------------------------


@pytest.mark.parametrize("alone", [False, True])
def test_a_change_row_with_a_copied_proposal_mac_is_set_aside(
    site: Site, owner: Any, alone: bool
) -> None:
    site.sign_in_officer()
    site.step_up()
    first = propose_new_account(site)
    change, _, _ = open_change(site)
    site.post(f"{site.base}/church/changes/{change}/cancel")
    as_church(owner, site)
    owner.execute(
        "insert into church_changes (tenant_id, id, seq, kind, mode, proposed_by, proposed_at,"
        " account_id, account_ref, payload, effective_at, expires_at, proposed_session,"
        " recipients, proposal_mac) select tenant_id, gen_random_uuid(),"
        " (select max(a.seq) from audit_log a), kind, mode,"
        " proposed_by, proposed_at, account_id, account_ref, payload, effective_at,"
        " expires_at + interval '1 year', proposed_session, recipients, proposal_mac"
        " from church_changes where id = %s",
        (change,),
    )
    layer = _layer(site, alone)
    site.later(timedelta(days=8))
    run_job(site)
    assert site.rows("select status from provider_accounts where id = %s", first) == [("pending",)]
    _refused(site, layer or "change.proposed")


@pytest.mark.parametrize("alone", [False, True])
def test_an_officer_taken_out_of_the_database_after_a_proposal_is_still_waited_for(
    site: Site, superuser: Any, alone: bool
) -> None:
    """Deleting a row leaves no MAC to fail. The superuser deletes an officer's role row after a
    change was proposed, and spoils their address: they were bound into the proposal as
    someone who must be told, so the change waits for proof they were (it never comes)."""
    other = site.person(68, Role.OFFICER)  # an officer of a day: the change waits 7 days
    site.sign_in_officer()
    site.step_up()
    account = propose_new_account(site)
    _, mode, _ = open_change(site)
    assert mode == "wait"
    superuser.execute("set session_replication_role = replica")
    superuser.execute(
        "delete from user_roles where user_id = %s and role = 'officer'", (other.user_id,)
    )
    superuser.execute(
        "update users set identity_sealed = '\\x00'::bytea where id = %s", (other.user_id,)
    )
    superuser.execute("set session_replication_role = origin")
    _layer(site, alone)  # alone: only the proposal's list of who must be told holds it
    site.run_mail()
    site.later(timedelta(days=8))
    run_job(site)
    site.later(timedelta(days=8))
    run_job(site)
    assert site.rows("select status from provider_accounts where id = %s", account) == [
        ("pending",)
    ]


@pytest.mark.parametrize("alone", [False, True])
def test_a_cancelled_change_put_back_by_the_owner_stays_closed(
    site: Site, owner: Any, alone: bool
) -> None:
    site.sign_in_officer()
    site.step_up()
    account = propose_new_account(site)
    change, _, _ = open_change(site)
    site.run_mail()
    site.post(f"{site.base}/church/changes/{change}/cancel")
    as_church(owner, site)
    owner.execute(
        "update church_changes set status = 'pending', cancelled_at = null, cancelled_by = null"
        " where id = %s",
        (change,),
    )
    first = _layer(site, alone)
    site.later(timedelta(days=8))
    run_job(site)
    assert site.rows("select status from provider_accounts where id = %s", account) == [
        ("pending",)
    ]
    _refused(site, first or "change.proposed")


@pytest.mark.parametrize("alone", [False, True])
def test_an_approval_written_by_the_owner_is_set_aside(site: Site, owner: Any, alone: bool) -> None:
    second = second_officer(site)
    site.sign_in_officer()
    site.step_up()
    account = propose_new_account(site)
    change, mode, _ = open_change(site)
    assert mode == "two_officer"
    as_church(owner, site)
    owner.execute(
        "update church_changes set status = 'approved', approved_by = %s, approved_at = now(),"
        " effective_at = now() where id = %s",
        (second.user_id, change),
    )
    first = _layer(site, alone)
    site.run_mail()
    site.later(timedelta(days=4))
    run_job(site)
    assert site.rows("select status from provider_accounts where id = %s", account) == [
        ("pending",)
    ]
    if first:  # as it stands: the job holds everything while the manifest differs
        assert site.rows("select status from church_changes where id = %s", change) == [
            ("approved",)
        ]
        _refused(site, first)
        return
    assert site.rows("select status from church_changes where id = %s", change) == [("cancelled",)]
    _refused(site, "change.approved")


def test_a_damaged_change_never_silences_the_contact_address(site: Site, owner: Any) -> None:
    """The owner makes a closed change claim a step it never took. The job and the sweep set
    it aside; every other alert still reaches the contact address (who is told never depends
    on a row someone could damage to silence it)."""
    site.sign_in_officer()
    site.step_up()
    propose_new_account(site)
    change, _, _ = open_change(site)
    site.post(f"{site.base}/church/changes/{change}/cancel")
    with site.tx() as conn:  # another change, honest, waiting
        waiting = site.stack.church_admin.propose_contact(
            conn, site.church.officer_principal(), "board-new@example.test", at=site.now()
        ).id
    as_church(owner, site)
    owner.execute(
        "update church_changes set status = 'applied',"
        " applied_at = proposed_at + interval '9 days', cancelled_at = null,"
        " effective_at = coalesce(effective_at, proposed_at + interval '8 days'),"
        " cancelled_by = null, stopped_by = null where id = %s",
        (change,),
    )
    _alert_everyone(site)
    assert site.rows(
        "select count(*) from outbox_emails where dedupe_key like %s",
        "officer_alert:policy_changed:%:contact",
    ) == [(1,)]
    with pytest.raises(StepFailed, match="integrity_failed"):
        check_integrity(services_of(site.stack), site.church.tenant_id, site.now())
    _refused(site, "change.applied")
    # While a change in the church's record fails its check, no other change takes effect
    # (who must be told cannot be worked out from rows that may have been changed).
    site.run_mail()
    site.later(timedelta(days=8))
    run_job(site)
    assert site.rows("select status from church_changes where id = %s", waiting) == [("pending",)]


# --- Alerts and their delivery -----------------------------------------------------------------


def test_an_email_row_written_round_the_program_is_never_sent(site: Site) -> None:
    with site.tx() as conn:
        conn.execute(
            "insert into outbox_emails (tenant_id, kind, template_version, recipient_sealed,"
            " params_sealed, dedupe_key, created_at, send_after)"
            " select tenant_id, kind, template_version, recipient_sealed, params_sealed,"
            " dedupe_key || '.copy', created_at, send_after from outbox_emails"
            " where kind = 'officer_alert' limit 1"
        )
    site.run_mail()
    assert site.rows(
        "select status, last_error_code from outbox_emails where dedupe_key like %s", "%.copy"
    ) == [("cancelled", "integrity_failed")]
    _refused(site, "outbox")


def test_a_change_alert_marked_sent_or_copied_by_the_database_login_is_sent_again(
    site: Site,
) -> None:
    """The program's login marks the contact address's alert of a change as sent (it never
    was) and copies another alert row beside it. The job counts neither: the copy is set
    aside, and the contact address's alert is queued again under a new key, the same day."""
    site.sign_in_officer()
    site.step_up()
    propose_new_account(site)
    change, _, _ = open_change(site)
    prefix = f"officer_alert:account_change_proposed:{change}:%"
    with site.tx() as conn:
        conn.execute(
            "update outbox_emails set status = 'sent', sent_at = %s"
            " where dedupe_key like %s and dedupe_key like '%%:contact'",
            (site.now(), prefix),
        )
        conn.execute(
            "insert into outbox_emails (tenant_id, kind, template_version, recipient_sealed,"
            " params_sealed, dedupe_key, created_at, send_after, row_mac)"
            " select tenant_id, kind, template_version, recipient_sealed, params_sealed,"
            " dedupe_key || '.r7', created_at, send_after, row_mac from outbox_emails"
            " where dedupe_key like %s and dedupe_key not like '%%:contact' limit 1",
            (prefix,),
        )
    run_job(site)
    assert site.rows(
        "select status from outbox_emails where dedupe_key like %s and dedupe_key like %s",
        prefix, "%:contact.r2",
    ) == [("queued",)]  # fmt: skip
    _refused(site, "outbox")
    site.run_mail()  # the sender refuses the copy too
    assert site.rows(
        "select status, last_error_code from outbox_emails where dedupe_key like %s",
        "%.r7",
    ) == [("cancelled", "integrity_failed")]  # fmt: skip
    run_job(site)  # and it is not looked at again
    assert site.rows("select status from church_changes where id = %s", change) == [("pending",)]


def test_a_delivery_row_the_sender_did_not_write_proves_nothing(site: Site) -> None:
    site.sign_in_officer()
    site.step_up()
    account = propose_new_account(site)
    with site.tx() as conn:
        conn.execute(
            "update outbox_emails set status = 'sent', sent_at = %s where status = 'queued'",
            (site.now(),),
        )
        conn.execute(
            "insert into outbox_deliveries (tenant_id, outbox_id, sent_at, row_mac)"
            " select o.tenant_id, o.id, db_now(),"
            " (select row_mac from outbox_emails limit 1) from outbox_emails o"
            " where o.status = 'sent' and not exists (select 1 from outbox_deliveries d"
            " where d.outbox_id = o.id)"
        )
    site.later(timedelta(days=8))
    run_job(site)
    assert site.rows("select status from provider_accounts where id = %s", account) == [
        ("pending",)
    ]
    _refused(site, "delivery")
    # The real alerts are queued again, to everyone, for the wait to start from.
    assert site.rows(
        "select count(*) from outbox_emails where status = 'queued' and dedupe_key like %s",
        "officer_alert:account_change_proposed:%",
    ) != [(0,)]


def test_an_alert_about_a_change_that_is_not_there_still_reaches_everyone(site: Site) -> None:
    """Who is told of a change is worked out from the change; when it is not there (its row
    deleted by someone with the database), the alert goes to every officer, the contact
    address and every officer who left in the last 30 days, as the rows stand."""
    from uuid import uuid4

    from giving.contracts.email import Recipient, RecipientKind, TemplateKind

    gone = site.person(72, Role.OFFICER, settle=timedelta(days=1))
    gone.fresh_code()
    gone.post(f"{site.base}/church/people/{gone.user_id}/remove", {"role": "officer"})
    damaged = site.person(73, Role.OFFICER, settle=timedelta(days=1))
    damaged.fresh_code()
    damaged.post(f"{site.base}/church/people/{damaged.user_id}/remove", {"role": "officer"})
    with owner_tx(site.church.tenant_id) as conn:  # its address will not open
        conn.execute(
            "update users set identity_sealed = '\\x00'::bytea where id = %s",
            (damaged.user_id,),
        )
    missing = uuid4()
    for _ in range(2):  # the second time, nobody is told again
        with site.tx() as conn:
            site.stack.outbox(
                conn, kind=TemplateKind.OFFICER_ALERT,
                recipient=Recipient(RecipientKind.OFFICERS_AND_CONTACT),
                params={"alert": "change_cancelled", "subject_id": str(missing),
                        "day": site.now().date().isoformat()},
                vault=site.stack.vault, at=site.now(),
            )  # fmt: skip
    keys = [
        str(k).rsplit(":", 1)[1]
        for (k,) in site.rows(
            "select dedupe_key from outbox_emails where dedupe_key like %s",
            f"officer_alert:change_cancelled:{missing}:%",
        )
    ]
    assert sorted(keys) == sorted([str(site.church.officer), "contact", str(gone.user_id)])
