# SPDX-License-Identifier: AGPL-3.0-or-later
"""Item 5 of the integrity leftovers (``fix-integrity-2.md``; CONFIRM-3 Y2 to Y4, Y9): each
church's protected state is one signed set, the manifest (``integrity.manifest``; migration
0016), with a version that only moves forward.

* A complete older row put back by the owner (MAC and all), or a row deleted, no longer
  matches the manifest: the program refuses what it would decide on it, holds changes and
  alerts (the reviewer's own attacks are ``tests/hardening_confirm3/test_c3_owner.py``).
* A program change made while the rows differ from the manifest fails: it never signs what
  someone else changed.
* What remains, stated: the whole protected state put back together with an older manifest.
  Only the weekly digest, kept off the server, shows it (``verify-audit --expect-manifest``).
* The way out: ``recover-integrity``, with the master keys, everyone told, 72 hours."""

from __future__ import annotations

import io
import re
from datetime import timedelta
from typing import Any

import pytest

from giving.integrity import manifest
from giving.integrity.policy import LOCKED_POLICY
from giving.ops.cli import main
from giving.ops.jobs import audit_digests
from giving.ops.recover import WAIT, recover_integrity
from tests.fixtures.factories import user_email, user_name
from tests.fixtures.real_stack import ready_church
from tests.hardening_confirm.conftest import (
    open_change,
    propose_new_account,
    stop_links,
    use_stop_link,
)
from tests.hardening_integrity_2.conftest import (
    as_church,
    owner,
    policy_now,
    run_job,
    second_officer,
    site,
    superuser,
    sweep_finds,
)
from tests.ops.conftest import Ops, ops
from tests.web.support import Site, services_of

__all__ = ["ops", "owner", "site", "superuser"]

pytestmark = pytest.mark.db

RAISE = {"threshold": "5", "signoffs": "1", "reviewer": ""}


def _fingerprint(site: Site) -> str:
    with site.tx() as conn:
        return manifest.verify(conn, site.church.tenant_id, vault=site.stack.vault).fingerprint


def test_every_program_change_moves_the_manifest_forward(site: Site) -> None:
    before = _fingerprint(site)
    site.sign_in_officer()
    site.step_up()
    assert site.post(f"{site.base}/church/settings/policy", RAISE).status_code == 303
    after = _fingerprint(site)
    assert int(after.split(":")[0]) > int(before.split(":")[0])
    assert sweep_finds(site) == []


def test_an_older_policy_put_back_whole_is_not_used(site: Site, owner: Any) -> None:
    """The policy row as it was, MAC and all: its own MAC checks; the manifest does not."""
    ((old_policy, old_by, old_mac),) = site.rows(
        "select policy::text, policy_set_by, policy_mac from tenant_settings"
    )
    site.sign_in_officer()
    site.step_up()
    assert site.post(f"{site.base}/church/settings/policy", RAISE).status_code == 303
    as_church(owner, site)
    owner.execute(
        "update tenant_settings set policy = %s::jsonb, policy_set_by = %s, policy_mac = %s",
        (old_policy, old_by, old_mac),
    )
    assert policy_now(site) == LOCKED_POLICY
    assert "manifest" in sweep_finds(site)


def test_a_program_change_never_signs_what_someone_else_changed(site: Site, owner: Any) -> None:
    second = second_officer(site)
    as_church(owner, site)
    owner.execute("alter table users disable trigger user")
    owner.execute("update users set status = 'disabled', row_mac = null where id = %s",
                  (second.user_id,))  # fmt: skip
    owner.execute("alter table users enable trigger user")
    site.sign_in_officer()
    site.step_up()
    # Raising the threshold touches only the policy; the commit finds the user's status
    # changed by nobody the program knows, and fails: nothing is signed.
    answer = site.post(f"{site.base}/church/settings/policy", RAISE)
    assert answer.status_code == 500
    assert policy_now(site).small_group_threshold != 5
    assert "manifest" in sweep_finds(site)


def test_a_revived_change_is_held_and_alerted(site: Site, owner: Any) -> None:
    """CONFIRM-3 Y4 at the job: a change ended (lapsed) and put back is never applied."""
    site.sign_in_officer()
    site.step_up()
    propose_new_account(site)
    change, _, _ = open_change(site)
    run_job(site)
    site.run_mail()
    as_church(owner, site)
    owner.execute("update church_changes set expires_at = expires_at + interval '1 day'"
                  " where id = %s", (change,))  # fmt: skip
    site.later(timedelta(days=8))
    run_job(site)
    assert site.rows("select status from church_changes where id = %s", change) == [("pending",)]
    ((alerts,),) = site.rows(
        "select count(*) from outbox_emails"
        " where dedupe_key like 'officer_alert:integrity_failed:%%'"
    )
    assert alerts > 0


# --- The weekly digest and verify-audit --expect-manifest ----------------------------------


def test_a_whole_state_put_back_with_its_manifest_is_shown_only_by_the_digest(
    ops: Ops,
) -> None:
    """Inherent, stated: the owner keeps a copy of the church's protected rows and its
    manifest, and puts both back later. Every check on the server says ok; the digest's
    ``--expect-manifest`` does not."""
    s = ops.services
    church = ready_church(s)  # type: ignore[arg-type]
    with psycopg_admin(ops) as admin:
        admin.execute("select set_config('app.tenant_id', %s, false)", (str(church.tenant_id),))
        kept = admin.execute(
            "select version, content, row_mac, updated_at from church_manifests"
        ).fetchall()[0]
        kept_users = admin.execute("select id, status, row_mac from users").fetchall()
    with services_tx(ops, church.tenant_id) as conn:  # a program change: a new person
        s.auth.invite_user(conn, name=user_name(501), email=user_email(501), vault=s.vault,
                           at=ops.clock.now())  # fmt: skip
    audit_digests(s, church.tenant_id, ops.clock.now())
    s.delivery.deliver_due(s.pool, church.tenant_id)
    mail = ops.sent.getvalue()
    found = re.search(r"--expect-manifest (\d+:[0-9a-f]{16})", mail)
    assert found is not None, mail
    expected = found.group(1)
    with psycopg_admin(ops) as admin:  # the owner puts the older state back, all of it
        admin.execute("set session_replication_role = replica")
        admin.execute("select set_config('app.tenant_id', %s, false)", (str(church.tenant_id),))
        admin.execute("delete from user_roles where user_id not in (select id from users"
                      " where id = any(%s))", ([u for u, _, _ in kept_users],))  # fmt: skip
        admin.execute("delete from users where id <> all(%s)", ([u for u, _, _ in kept_users],))
        admin.execute("update church_manifests set version = %s, content = %s, row_mac = %s,"
                      " updated_at = %s", kept)  # fmt: skip
    code, said = _cli(ops, "verify-audit", church.slug)
    assert (code, f"{church.slug}: ok" in said) == (0, True), said
    code, said = _cli(ops, "verify-audit", church.slug, "--expect-manifest", expected)
    assert code == 1
    assert "SIGNED LIST: the signed list is older than the digest's" in said


# --- recover-integrity -----------------------------------------------------------------------


def test_recovery_tells_everyone_waits_72_hours_cancels_open_changes_and_signs(
    site: Site, owner: Any
) -> None:
    second = second_officer(site)
    site.sign_in_officer()
    site.step_up()
    propose_new_account(site)
    change, _, _ = open_change(site)
    as_church(owner, site)
    owner.execute("delete from user_roles where user_id = %s and role = 'officer'",
                  (second.user_id,))  # fmt: skip
    assert "manifest" in sweep_finds(site)
    s = services_of(site.stack)
    first = recover_integrity(s, site.church.tenant_id)
    assert first.step == "requested"
    # Told: the officer the rows no longer name, from the last signed manifest, too.
    told = [k for (k,) in site.rows(
        "select dedupe_key from outbox_emails"
        " where dedupe_key like 'officer_alert:integrity_recovery_requested:%%'")]  # fmt: skip
    assert any(k.endswith(str(second.user_id)) for k in told), told
    assert any(k.endswith(":contact") for k in told), told
    site.later(WAIT - timedelta(minutes=1))
    with pytest.raises(Exception, match="can finish from"):
        recover_integrity(s, site.church.tenant_id)
    site.later(timedelta(minutes=2))
    done = recover_integrity(s, site.church.tenant_id)
    assert (done.step, done.cancelled) == ("finished", 1)
    assert site.rows("select status from church_changes where id = %s", change) == [("cancelled",)]
    assert sweep_finds(site) == []
    assert site.rows(
        "select count(*) from outbox_emails"
        " where dedupe_key like 'officer_alert:integrity_recovered:%%'"
    ) != [(0,)]


def test_a_recovery_request_written_by_the_owner_is_no_request(site: Site, owner: Any) -> None:
    as_church(owner, site)
    owner.execute("insert into integrity_recoveries (tenant_id, requested_at, row_mac)"
                  " values (%s, db_now() - interval '100 days', %s)",
                  (site.church.tenant_id, b"\x02" + bytes(36)))  # fmt: skip
    done = recover_integrity(services_of(site.stack), site.church.tenant_id)
    assert done.step == "requested"  # started again, everyone told, the 72 hours from now


def test_the_command_says_what_it_did(ops: Ops) -> None:
    church = ready_church(ops.services)  # type: ignore[arg-type]
    code, said = _cli(ops, "recover-integrity", church.slug)
    assert code == 0
    assert "requested: every officer and the contact address are told now" in said
    ops.clock.set(ops.clock.now() + WAIT + timedelta(minutes=1))
    code, said = _cli(ops, "recover-integrity", church.slug)
    assert code == 0
    assert "finished: 0 open changes cancelled" in said


# --- helpers ---------------------------------------------------------------------------------


def _cli(ops: Ops, *argv: str) -> tuple[int, str]:
    out = io.StringIO()
    code = main(list(argv), env=ops.env(), out=out, clock=ops.clock)
    return code, out.getvalue()


def psycopg_admin(ops: Ops) -> Any:
    import psycopg

    return psycopg.Connection.connect(ops.db.admin_url, autocommit=True)


def services_tx(ops: Ops, tenant_id: Any) -> Any:
    from giving.db import tenant_tx

    return tenant_tx(ops.services.pool, tenant_id)


def test_restore_check_names_a_copy_whose_signed_list_differs(ops: Ops) -> None:
    """``restore-check`` reads a restored copy with the master keys: a copy whose protected
    rows differ from its signed manifest is reported (here, checked on the database itself,
    as ``restore_check`` checks the copy it restored)."""
    from giving.ops.backup import CheckReport, _check_copy

    church = ready_church(ops.services)  # type: ignore[arg-type]
    report = CheckReport(database="copy")
    _check_copy(ops.services.pool, ops.services.vault, ops.clock, report)  # type: ignore[arg-type]
    assert report.problems == []
    with psycopg_admin(ops) as admin:
        admin.execute("set session_replication_role = replica")
        admin.execute("delete from user_roles where tenant_id = %s", (church.tenant_id,))
    report = CheckReport(database="copy")
    _check_copy(ops.services.pool, ops.services.vault, ops.clock, report)  # type: ignore[arg-type]
    assert any("signed list does not match (roles/" in p for p in report.problems), report


# --- Each protection on its own (removal proofs: fix-integrity-2.md section 13) ------------


def test_a_gift_is_never_started_on_an_account_the_church_left(site: Site, owner: Any) -> None:
    """CONFIRM-3 Y1 at the processor factory alone: the old account's activation still
    checks; only the manifest says it is not the account in use. No checkout is started."""
    second = second_officer(site)
    old = str(site.church.account_id)
    site.sign_in_officer()
    site.step_up()
    new = propose_new_account(site)
    change, _, _ = open_change(site)
    second.fresh_code()
    second.post(f"{site.base}/church/changes/{change}/approve")
    run_job(site)
    site.run_mail()
    site.later(timedelta(hours=73))
    run_job(site)
    assert site.rows("select id::text from provider_accounts where status = 'active'") == [(new,)]
    as_church(owner, site)
    with owner.transaction():
        owner.execute("update provider_accounts set status = 'disabled' where status = 'active'")
        owner.execute("update provider_accounts set status = 'active' where id = %s", (old,))
    answer = site.give(41)
    assert answer.status_code != 303  # refused: nothing goes to the processor
    since = site.now() - timedelta(minutes=1)
    assert site.rows(
        "select count(*) from gifts where provider_account_id = %s and created_at >= %s",
        old,
        since,
    ) == [(0,)]


def test_an_officer_disabled_by_a_change_and_replayed_is_refused_at_once(
    site: Site, owner: Any
) -> None:
    """CONFIRM-3 Y3 at sign-in alone: the replayed row's own MAC checks; only the manifest
    says the officer was disabled."""
    second = second_officer(site, 65)
    ((status, mac),) = site.rows("select status, row_mac from users where id = %s", second.user_id)
    site.sign_in_officer()
    site.step_up()
    site.post(f"{site.base}/church/people/{second.user_id}/disable")
    run_job(site)
    site.run_mail()
    site.later(timedelta(hours=25))
    run_job(site)
    as_church(owner, site)
    owner.execute("alter table users disable trigger users_guard")
    owner.execute("update users set status = %s, row_mac = %s where id = %s",
                  (status, mac, second.user_id))  # fmt: skip
    owner.execute("alter table users enable trigger users_guard")
    second.post(f"{site.base}/church/sign-in", {"email": user_email(65)})
    second.use_link(second.last_link())
    second.later(timedelta(seconds=31))
    second.post(f"{site.base}/church/code", {"code": second.code()})
    assert second.client.get(f"{site.base}/church/settings").status_code != 200


def test_an_event_row_written_first_by_the_database_login_silences_nothing(site: Site) -> None:
    """CONFIRM-3 Y7 at ``integrity.events.hostile`` alone."""
    import uuid

    from giving.integrity import events, rows

    bound = rows.user(site.church.officer, status="active")
    told: list[str] = []
    with site.tx() as conn:  # giving_app records the row first, with no MAC of the program's
        conn.execute(
            "insert into integrity_events (tenant_id, id, ref, purpose, seen_at, row_mac)"
            " values (%s, %s, %s, 'user', db_now(), null)",
            (site.church.tenant_id, uuid.uuid4(), bound.ref),
        )
    with site.tx() as conn:
        events.hostile(conn, site.church.tenant_id, bound, vault=site.stack.vault,
                       at=site.now(), alert=lambda c, s: told.append(s))  # fmt: skip
    assert len(told) == 1


def test_the_change_job_reports_a_differing_manifest_before_anything_else(
    site: Site, owner: Any
) -> None:
    """The job verifies first, so even with no change open it records and alerts at once."""
    second = second_officer(site)
    as_church(owner, site)
    owner.execute("delete from user_roles where user_id = %s and role = 'officer'",
                  (second.user_id,))  # fmt: skip
    run_job(site)
    assert ("manifest",) in site.rows("select purpose from integrity_events")


def test_a_stop_alert_reaches_an_officer_whose_role_row_was_deleted(site: Site, owner: Any) -> None:
    """Who must be told of a change is decided only on signed rows: with an officer's role
    row deleted, the stop's alert goes to everyone the last signed manifest names."""
    second = second_officer(site)
    site.sign_in_officer()
    site.step_up()
    propose_new_account(site)
    open_change(site)
    site.run_mail()
    as_church(owner, site)
    owner.execute("delete from user_roles where user_id = %s and role = 'officer'",
                  (second.user_id,))  # fmt: skip
    use_stop_link(site, stop_links(site)["contact"][0])
    told = [k for (k,) in site.rows("select dedupe_key from outbox_emails where dedupe_key like"
                                    " 'officer_alert:change_paused:%%'")]  # fmt: skip
    assert any(k.endswith(str(second.user_id)) for k in told), told


def test_a_damaged_contact_row_still_lets_the_signed_contact_address_be_told(
    site: Site, owner: Any
) -> None:
    """The contact row's MAC is broken: the program never sends to the address the row holds,
    but the integrity alert goes to the address the last signed manifest names."""
    ((signed,),) = site.rows("select profile ->> 'contact_email' from tenant_settings")
    as_church(owner, site)
    owner.execute("update tenant_settings set contact_mac = null")
    sweep_finds(site)
    to_contact = site.rows(
        "select count(*) from outbox_emails"
        " where dedupe_key like 'officer_alert:integrity_failed:%%:contact'"
    )
    assert to_contact != [(0,)]
    assert signed is not None


def test_a_change_proposed_while_a_role_row_is_missing_is_refused_plainly(
    site: Site, owner: Any
) -> None:
    """Who must be told is worked out only from signed rows: the proposal is refused before
    anything is written (``PermissionDenied``, "a record failed its check"), not failed at
    its commit."""
    from giving.core.errors import PermissionDenied

    second = second_officer(site)
    as_church(owner, site)
    owner.execute("delete from user_roles where user_id = %s and role = 'officer'",
                  (second.user_id,))  # fmt: skip
    with pytest.raises(PermissionDenied, match="a_record_failed_its_check"), site.tx() as conn:
        site.stack.church_admin.propose_contact(
            conn, site.church.officer_principal(), "board-new@example.test", at=site.now()
        )
