# SPDX-License-Identifier: AGPL-3.0-or-later
"""``giving upgrade-integrity`` (fix-integrity item 1, "Migration 0013"): a church's rows as
a program before migration 0013 left them, made usable again, and every value sealed before
it bound to its row where it can be rewritten.

The church is set up by the program as now, then put back into the shape an older program
left it in, by the database's superuser: every row MAC removed, the sealed values of the
users and the outbox re-sealed in format 1 (church and purpose only) and listed where the
migration would have found them, and the activation, delivery and anchor MACs written in
migration 0012's form (``vault.church_mac``)."""

from __future__ import annotations

import io
import secrets
from datetime import timedelta
from typing import Any

import psycopg
import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from giving.contracts.states import DataKeyKind
from giving.contracts.vault import Sealed, SealPurpose, aad_for
from giving.integrity.sweep import sweep
from giving.ops.cli import main
from giving.ops.upgrade import AlreadyUpgraded, upgrade_integrity
from giving.vault import open_sealed
from giving.vault.church_mac import MacPurpose, _mac
from giving.vault.keys import load_key
from tests.conftest import TestDatabase
from tests.fixtures.factories import user_email
from tests.fixtures.real_stack import ready_church
from tests.hardening_confirm.conftest import open_change, propose_new_account, stop_links
from tests.hardening_confirm.conftest import site as site
from tests.hardening_integrity.conftest import run_job, second_officer
from tests.ops.conftest import Ops
from tests.ops.conftest import ops as ops
from tests.web.support import Site, services_of

pytestmark = pytest.mark.db

_OLD = (
    ("users", "identity_sealed", "id", SealPurpose.USER_IDENTITY),
    ("users", "totp_secret_sealed", "id", SealPurpose.USER_TOTP_SEED),
    ("outbox_emails", "recipient_sealed", "id", SealPurpose.OUTBOX_RECIPIENT),
    ("outbox_emails", "params_sealed", "id", SealPurpose.OUTBOX_PARAMS),
)


def _format_one(site: Site, admin: Any) -> int:
    """Every value of ``_OLD`` sealed again as before migration 0013, and listed."""
    tid, vault = site.church.tenant_id, site.stack.vault
    done = 0
    admin.execute("set session_replication_role = replica")
    with site.tx() as conn:
        for table, column, key, purpose in _OLD:
            for row_id, value in conn.execute(
                f"select {key}, {column} from {table} where {column} is not null"  # noqa: S608
            ).fetchall():
                sealed = Sealed.decode(bytes(value))
                plain = open_sealed(
                    sealed, tenant_id=tid, purpose=purpose, vault=vault, conn=conn,
                    bind=_place(table, column, row_id),
                )  # fmt: skip
                data_key = load_key(conn, tid, DataKeyKind.SEAL, sealed.key_version, vault=vault)
                nonce = secrets.token_bytes(12)
                aad = aad_for(tid, purpose, sealed.key_version)
                old = Sealed(sealed.key_version, nonce, AESGCM(data_key).encrypt(nonce, plain, aad))
                admin.execute(
                    f"update {table} set {column} = %s where {key} = %s",  # noqa: S608
                    (old.encode(), row_id),
                )
                admin.execute(
                    "insert into sealed_before_0013 (tenant_id, tbl, col, row_ref, digest)"
                    " values (%s, %s, %s, %s, sha256(%s))",
                    (tid, table, column, str(row_id), old.encode()),
                )
                done += 1
    admin.execute("set session_replication_role = origin")
    return done


def _place(table: str, column: str, row: object) -> Any:
    from giving.contracts.vault import bind

    return bind(table, column, row)


def _as_before_0013(site: Site, admin: Any) -> None:
    tid, vault = site.church.tenant_id, site.stack.vault
    admin.execute("set session_replication_role = replica")  # past the append-only guards
    # A church that existed when 0013 ran, before 0015 and 0016: listed by 0013, with no
    # manifest and no policy MAC (fix-integrity-2).
    admin.execute("delete from church_manifests where tenant_id = %s", (tid,))
    admin.execute(
        "insert into audit_all_macs_from (tenant_id, from_seq) select %s, coalesce(max(seq), 0)"
        " + 1 from audit_log where tenant_id = %s on conflict do nothing",
        (tid, tid),
    )
    admin.execute(
        "update tenant_settings set policy_mac = null, policy_set_by = null where tenant_id = %s",
        (tid,),
    )
    for table, column in (
        ("users", "row_mac"), ("user_roles", "row_mac"), ("stop_tokens", "row_mac"),
        ("outbox_emails", "row_mac"), ("tenant_settings", "contact_mac"),
        ("church_changes", "proposal_mac"), ("church_changes", "approval_mac"),
        ("church_changes", "applied_mac"), ("policy_proposals", "proposal_mac"),
        ("policy_proposals", "decision_mac"), ("policy_proposals", "applied_mac"),
        ("policy_proposals", "proposed_session"), ("policy_proposals", "decided_session"),
    ):  # fmt: skip
        admin.execute(f"update {table} set {column} = null where tenant_id = %s", (tid,))  # noqa: S608
    with site.tx() as conn:
        key = load_key(conn, tid, DataKeyKind.AUDIT, 1, vault=vault)
        activations = conn.execute(
            "select id, account_id, account_ref, change_id, activated_at from account_activations"
        ).fetchall()
        deliveries = conn.execute(
            "select d.outbox_id, o.dedupe_key, d.sent_at from outbox_deliveries d"
            " join outbox_emails o on o.id = d.outbox_id"
        ).fetchall()
        anchor = conn.execute("select seq, entry_hash, mac_count from audit_anchors").fetchone()
    for row_id, account, ref, change, when in activations:
        mac = _mac(key, MacPurpose.ACTIVATION, (tid, account, ref, change, when))
        admin.execute(
            "update account_activations set row_mac = null, key_version = 1, mac = %s"
            " where id = %s",
            (mac, row_id),
        )
    for outbox_id, dedupe, sent_at in deliveries:
        mac = _mac(key, MacPurpose.DELIVERY, (tid, outbox_id, dedupe, sent_at))
        admin.execute(
            "update outbox_deliveries set row_mac = null, key_version = 1, mac = %s"
            " where outbox_id = %s",
            (mac, outbox_id),
        )
    seq, entry_hash, count = anchor
    mac = _mac(key, MacPurpose.ANCHOR, (tid, seq, bytes(entry_hash), count))
    admin.execute(
        "update audit_anchors set row_mac = null, key_version = 1, mac = %s where tenant_id = %s",
        (mac, tid),
    )
    admin.execute("set session_replication_role = origin")


def _failing(site: Site) -> int:
    with site.tx() as conn:
        return sweep(conn, site.church.tenant_id, vault=site.stack.vault,
                     report=lambda conn, bound: None)  # fmt: skip


def test_an_older_churchs_rows_are_given_their_macs_and_its_values_bound(
    site: Site, test_db: TestDatabase
) -> None:
    site.sign_in_officer()
    site.step_up()
    propose_new_account(site)
    change, _, _ = open_change(site)
    site.run_mail()
    with psycopg.Connection.connect(test_db.admin_url, autocommit=True) as admin:
        _as_before_0013(site, admin)
        old = _format_one(site, admin)
    assert old > 0
    assert _failing(site) > 0  # an older church's rows are refused until the step is run
    done = upgrade_integrity(services_of(site.stack), site.church.tenant_id)
    assert done.refused == []
    assert {"users", "user_roles", "church_changes", "outbox_emails", "account_activations",
            "outbox_deliveries", "stop_tokens", "audit_anchors",
            "tenant_settings"} <= set(done.sealed)  # fmt: skip
    assert _failing(site) == 0
    assert site.rows(
        "select count(*) from users where get_byte(identity_sealed, 0) = 1"
        " or get_byte(totp_secret_sealed, 0) = 1"
    ) == [(0,)]
    assert site.rows(
        "select count(*) from outbox_emails where get_byte(recipient_sealed, 0) = 1"
    ) == [(0,)]
    # The church works as before: the officer signs in; the contact address stops the change.
    site.sign_in_officer()
    assert site.client.get(f"{site.base}/church/settings").status_code == 200
    link = stop_links(site)["contact"][0]
    from tests.hardening_confirm.conftest import use_stop_link

    use_stop_link(site, link)
    assert site.rows("select status from church_changes where id = %s", change) == [("cancelled",)]
    # Strictly once (CONFIRM-3 Y6): run again, it refuses and seals nothing.
    with pytest.raises(AlreadyUpgraded):
        upgrade_integrity(services_of(site.stack), site.church.tenant_id)


def test_a_change_that_took_effect_and_unused_links_are_trusted_as_they_stand(
    site: Site, test_db: TestDatabase
) -> None:
    """A contact change approved by a second officer that took effect, an unused sign-in
    link: the sweep checks them; the step gives each of the change's steps its MAC."""
    # Two privacy changes: one that waited its 7 days (no second officer yet), one approved
    # by a second officer.
    site.sign_in_officer()
    site.step_up()
    form = {"threshold": "5", "signoffs": "1", "reviewer": ""}
    site.post(f"{site.base}/church/settings/policy", form)  # raised: at once
    site.post(f"{site.base}/church/settings/policy", {**form, "reviewer": "yes"})  # waits
    site.run_mail()
    site.later(timedelta(days=7, minutes=1))
    run_job(site)
    second = second_officer(site)
    site.sign_in_officer()
    site.step_up()
    site.post(f"{site.base}/church/settings/policy", {**form, "threshold": "3",
                                                      "reviewer": "yes"})  # fmt: skip
    ((seq,),) = site.rows("select seq from policy_proposals where status = 'pending'")
    second.fresh_code()
    second.post(f"{site.base}/church/settings/proposals/{seq}/approve")
    with site.tx() as conn:
        change = site.stack.church_admin.propose_contact(
            conn, site.church.officer_principal(), "board-new@example.test", at=site.now()
        )
    second.fresh_code()
    second.post(f"{site.base}/church/changes/{change.id}/approve")
    run_job(site)
    site.run_mail()
    site.later(timedelta(days=7, hours=1))
    run_job(site)
    assert site.rows("select status, approved_by is not null from church_changes"
                     " where id = %s", change.id) == [("applied", True)]  # fmt: skip
    slug = int(site.church.slug.rsplit("-", 1)[1])
    site.post(f"{site.base}/church/sign-in", {"email": user_email(slug)})
    assert site.last_link()  # sent, and not used
    assert site.rows("select count(*) from login_tokens where used_at is null") != [(0,)]
    assert _failing(site) == 0
    ((seq, session, mac),) = site.rows(  # the approved one's proposal step keeps its MAC
        "select seq, proposed_session, proposal_mac from policy_proposals"
        " where decided_by is not null"
    )
    with psycopg.Connection.connect(test_db.admin_url, autocommit=True) as admin:
        _as_before_0013(site, admin)
        admin.execute("set session_replication_role = replica")
        admin.execute(
            "update policy_proposals set proposed_session = %s, proposal_mac = %s"
            " where tenant_id = %s and seq = %s",
            (session, mac, site.church.tenant_id, seq),
        )
        admin.execute("set session_replication_role = origin")
    assert _failing(site) > 0
    done = upgrade_integrity(services_of(site.stack), site.church.tenant_id)
    assert done.refused == []
    assert done.sealed["policy_proposals"] == 1  # the other one
    assert site.rows(
        "select count(*) from policy_proposals where decided_by is not null"
        " and decision_mac is not null"
    ) == [(1,)]
    assert site.rows(
        "select count(*) from policy_proposals where applied_at is not null"
        " and applied_mac is not null"
    ) == [(1,)]
    assert _failing(site) == 0


def test_a_row_whose_older_mac_does_not_check_stays_refused(
    site: Site, test_db: TestDatabase
) -> None:
    ((policy_by, policy_mac),) = site.rows("select policy_set_by, policy_mac from tenant_settings")
    with psycopg.Connection.connect(test_db.admin_url, autocommit=True) as admin:
        _as_before_0013(site, admin)
        admin.execute(  # a policy whose MAC the program wrote stays as it is
            "update tenant_settings set policy_set_by = %s, policy_mac = %s where tenant_id = %s",
            (policy_by, policy_mac, site.church.tenant_id),
        )
        admin.execute("set session_replication_role = replica")
        admin.execute("update account_activations set mac = %s", (bytes(32),))
        admin.execute(  # a delivery record whose older MAC does not check
            "update outbox_deliveries set mac = %s where outbox_id ="
            " (select outbox_id from outbox_deliveries where tenant_id = %s limit 1)",
            (bytes(32), site.church.tenant_id),
        )
        admin.execute(  # an email row whose sealed address no longer opens
            "update outbox_emails set recipient_sealed = %s where id ="
            " (select id from outbox_emails where tenant_id = %s limit 1)",
            (b"\x00", site.church.tenant_id),
        )
        admin.execute("set session_replication_role = origin")
    done = upgrade_integrity(services_of(site.stack), site.church.tenant_id)
    assert "tenant_settings.policy" not in done.sealed
    assert sorted({ref.split(".")[0] for ref in done.refused}) == [
        "account_activations",
        "outbox_deliveries",
        "outbox_emails",
    ]


def test_the_command_says_what_it_did(ops: Ops) -> None:
    church = ready_church(ops.services)  # type: ignore[arg-type]
    with psycopg.Connection.connect(ops.db.admin_url, autocommit=True) as admin:
        admin.execute("set session_replication_role = replica")
        tid = church.tenant_id
        admin.execute("delete from church_manifests where tenant_id = %s", (tid,))
        admin.execute("insert into audit_all_macs_from (tenant_id, from_seq) values (%s, 1)",
                      (tid,))  # fmt: skip
        admin.execute("update users set row_mac = null where tenant_id = %s", (tid,))
        admin.execute("update audit_anchors set row_mac = null, key_version = 1, mac = %s"
                      " where tenant_id = %s", (bytes(32), tid))  # fmt: skip
    out = io.StringIO()
    code = main(["upgrade-integrity", church.slug], env=ops.env(), out=out, clock=ops.clock)
    assert "given a MAC: users: 1" in out.getvalue()
    assert "REFUSED, its older MAC does not check: audit_anchors" in out.getvalue()
    assert (code, out.getvalue().splitlines()[-1]) == (
        1,
        "rows trusted as they stand now; sessions and sign-in links end (people sign in again)",
    )
    # Strictly once (CONFIRM-3 Y6).
    out = io.StringIO()
    code = main(["upgrade-integrity", church.slug], env=ops.env(), out=out, clock=ops.clock)
    assert code == 3
    assert "refused: this church was upgraded already" in out.getvalue()
    # A church made since needs none.
    later = ready_church(ops.services)  # type: ignore[arg-type]
    with psycopg.Connection.connect(ops.db.admin_url, autocommit=True) as admin:
        admin.execute("set session_replication_role = replica")
        admin.execute("delete from church_manifests where tenant_id = %s", (later.tenant_id,))
    out = io.StringIO()
    code = main(["upgrade-integrity", later.slug], env=ops.env(), out=out, clock=ops.clock)
    assert (code, "made after migration 0013" in out.getvalue()) == (3, True)
