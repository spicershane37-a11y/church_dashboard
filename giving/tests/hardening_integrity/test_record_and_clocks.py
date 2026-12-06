# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fix-integrity items 3 and 8: no change takes effect while the church's record does not
verify, nor before both clocks (the program's and the database's) say its time has come; a
value sealed before migration 0013 opens only where the migration found it."""

from __future__ import annotations

import secrets
from datetime import timedelta
from typing import Any

import psycopg
import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from giving.contracts.states import DataKeyKind
from giving.contracts.vault import Sealed, SealPurpose, aad_for, place
from giving.ops.upgrade import Upgraded
from giving.ops.upgrade import _lists as upgrade_lists
from giving.vault import SealedValueDoesNotOpen, open_sealed
from giving.vault.keys import load_key
from tests.conftest import TestDatabase
from tests.hardening_confirm.conftest import open_change, propose_new_account
from tests.hardening_integrity.conftest import integrity_alerts, run_job
from tests.web.support import Site

pytestmark = pytest.mark.db


def _waiting_account(site: Site) -> str:
    site.sign_in_officer()
    site.step_up()
    account = propose_new_account(site)
    site.run_mail()
    return account


def _status(site: Site, account: str) -> str:
    ((status,),) = site.rows("select status from provider_accounts where id = %s", account)
    return str(status)


def test_an_entry_written_round_the_program_holds_every_change(site: Site) -> None:
    account = _waiting_account(site)
    with site.tx() as conn:  # the program's login appends an entry itself: it has no MAC
        conn.execute(
            "select append_audit(id, %s, 'system', 'giving', 'settings.update',"
            " 'settings', id::text, null, null, '{\"changed\":[]}') from tenants",
            (site.now(),),
        )
    site.later(timedelta(days=8))
    run_job(site)
    assert _status(site, account) == "pending"
    assert site.rows(
        "select count(*) from outbox_emails where dedupe_key like %s",
        f"officer_alert:integrity_failed:record-{site.church.tenant_id}:%",
    ) != [(0,)]
    assert integrity_alerts(site) > 0


def test_a_database_clock_moved_ahead_does_not_end_a_wait(
    site: Site, test_db: TestDatabase
) -> None:
    """The owner replaces ``db_now()`` (here: the test's own clock table, moved 30 days on);
    the program's clock must agree too."""
    account = _waiting_account(site)
    change, _, _ = open_change(site)
    site.later(timedelta(days=1))
    with psycopg.Connection.connect(test_db.admin_url, autocommit=True) as admin:
        admin.execute("update test_support.clock set at = at + interval '30 days'")
        run_job(site)
        admin.execute("update test_support.clock set at = at - interval '30 days'")
    assert _status(site, account) == "pending"
    assert site.rows("select status from church_changes where id = %s", change) == [("pending",)]


def test_a_value_sealed_before_0013_opens_only_where_it_was_found(
    site: Site, test_db: TestDatabase
) -> None:
    tid, vault = site.church.tenant_id, site.stack.vault
    other = site.person(67).user_id
    with site.tx() as conn:
        key = load_key(conn, tid, DataKeyKind.SEAL, 1, vault=vault)
    nonce = secrets.token_bytes(12)
    aad = aad_for(tid, SealPurpose.USER_IDENTITY, 1)
    old = Sealed(1, nonce, AESGCM(key).encrypt(nonce, b'{"name":"x","email":"y"}', aad))
    with psycopg.Connection.connect(test_db.admin_url, autocommit=True) as admin:
        admin.execute(
            "insert into sealed_before_0013 (tenant_id, tbl, col, row_ref, digest)"
            " values (%s, 'users', 'identity_sealed', %s, sha256(%s))",
            (tid, str(site.church.officer), old.encode()),
        )
    # The listing's MAC, as upgrade-integrity writes it (migration 0015): without it the
    # value opens nowhere (fix-integrity-2, tests/hardening_integrity_2).
    with site.tx() as conn:
        upgrade_lists(conn, tid, vault, site.now(), Upgraded())

    def opens(row: Any) -> bool:
        with site.tx() as conn:
            try:
                open_sealed(old, tenant_id=tid, purpose=SealPurpose.USER_IDENTITY, vault=vault,
                            conn=conn, bind=place(SealPurpose.USER_IDENTITY, row))  # fmt: skip
            except SealedValueDoesNotOpen:
                return False
        return True

    assert opens(site.church.officer)
    assert not opens(other)  # the same bytes, said to be another user's


@pytest.mark.parametrize("kind", ["contact_email", "processor_account"])
def test_a_change_cancelled_after_the_job_looked_is_not_applied(
    site: Site, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """Item 3: the transaction that applies a change checks it all again; one cancelled
    between the job's look and that transaction is held, not applied."""
    from uuid import UUID

    from giving.tenancy.changes import ChangeApplier

    site.sign_in_officer()
    site.step_up()
    if kind == "processor_account":
        target = propose_new_account(site)
        change, _, _ = open_change(site)
    else:
        with site.tx() as conn:
            change = str(
                site.stack.church_admin.propose_contact(
                    conn, site.church.officer_principal(), "board-new@example.test",
                    at=site.now(),
                ).id
            )  # fmt: skip
    site.run_mail()
    site.later(timedelta(days=8))
    original = ChangeApplier._one

    def cancelled_first(self: ChangeApplier, *args: Any, **kwargs: Any) -> Any:
        with site.tx() as conn:
            site.stack.church_admin.cancel_change(
                conn, site.church.officer_principal(), UUID(change), at=site.now()
            )
        return original(self, *args, **kwargs)

    monkeypatch.setattr(ChangeApplier, "_one", cancelled_first)
    run_job(site)
    assert site.rows("select status from church_changes where id = %s", change) == [("cancelled",)]
    if kind == "processor_account":
        assert _status(site, target) == "pending"
