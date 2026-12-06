# SPDX-License-Identifier: AGPL-3.0-or-later
"""Item 2 of the integrity leftovers (``fix-integrity-2.md``): what migrations listed
(accounts in use before 0012, values sealed before 0013, where a church's record starts to
need MACs) carries a MAC ``upgrade-integrity`` writes (migration 0015). The owner, WITHOUT the
master keys, could add to these lists, so a listing without a MAC that checks is not used:
an account listed by the owner takes no gift, a value listed by the owner does not open, and
a moved starting point exempts no entry."""

from __future__ import annotations

import secrets
from typing import Any
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from giving.audit.verify import Problem, verify_chain
from giving.contracts.states import DataKeyKind
from giving.contracts.vault import Sealed, SealPurpose, aad_for, place
from giving.core.ids import ProviderAccountId
from giving.ops.upgrade import Upgraded
from giving.ops.upgrade import _lists as upgrade_lists
from giving.providers.activation import activation_confirmed
from giving.vault import open_sealed
from giving.vault.crypto import SealedValueDoesNotOpen
from giving.vault.keys import load_key
from tests.hardening_confirm.conftest import open_change, propose_new_account
from tests.hardening_integrity_2.conftest import as_church, owner, site, superuser, sweep_finds
from tests.web.support import Site

__all__ = ["owner", "site", "superuser"]

pytestmark = pytest.mark.db


def _upgrade_lists(site: Site) -> None:
    """``upgrade-integrity``'s first part: every listing as it stands gets its MAC."""
    with site.tx() as conn:
        upgrade_lists(conn, site.church.tenant_id, site.stack.vault, site.now(), Upgraded())


def _confirmed(site: Site, account: object) -> bool:
    with site.tx() as conn:
        return activation_confirmed(
            conn, site.church.tenant_id, ProviderAccountId(account),  # type: ignore[arg-type]
            vault=site.stack.vault,
        )  # fmt: skip


# --- Accounts in use before 0012 -------------------------------------------------------------


@pytest.mark.parametrize("mac", ["none", "another listing's"])
def test_an_account_the_owner_lists_as_in_use_before_0012_takes_no_gift(
    site: Site, superuser: Any, mac: str
) -> None:
    """An officer proposed an account (its key sealed by the program) and the change was
    stopped. The owner makes that account the church's and lists it as in use before 0012."""
    site.sign_in_officer()
    site.step_up()
    theirs = propose_new_account(site)
    change, _, _ = open_change(site)
    ours = site.church.account_id
    with site.tx() as conn:
        site.stack.church_admin.cancel_change(
            conn, site.church.officer_principal(), UUID(change), at=site.now()
        )
    as_church(superuser, site)
    superuser.execute("set session_replication_role = replica")  # past the activation guard
    superuser.execute(
        "insert into accounts_before_0012 (tenant_id, account_id, account_ref)"
        " select tenant_id, id, account_ref from provider_accounts where id = %s",
        (ours,),
    )
    superuser.execute("set session_replication_role = origin")
    _upgrade_lists(site)  # the church's own account, listed and given its MAC
    superuser.execute("set session_replication_role = replica")
    superuser.execute("update provider_accounts set status = 'disabled' where id = %s", (ours,))
    superuser.execute(
        "update provider_accounts set status = 'active', activated_at = now() where id = %s",
        (theirs,),
    )
    superuser.execute(
        "insert into accounts_before_0012 (tenant_id, account_id, account_ref, row_mac)"
        " select tenant_id, id, account_ref, %s from provider_accounts where id = %s",
        (
            None
            if mac == "none"
            else superuser.execute(
                "select row_mac from accounts_before_0012 where account_id = %s", (ours,)
            ).fetchall()[0][0],
            theirs,
        ),
    )
    superuser.execute("set session_replication_role = origin")
    assert not _confirmed(site, theirs)
    assert "listed.account" in sweep_finds(site)


def test_an_account_listed_by_0014_and_given_its_mac_stays_in_use(
    site: Site, superuser: Any
) -> None:
    """The way that works (the upgrade tier runs it end to end): an account in use before
    0012 (no activation of its own), listed, then given its MAC by the upgrade."""
    as_church(superuser, site)
    superuser.execute("set session_replication_role = replica")
    superuser.execute(
        "delete from account_activations where account_id = %s", (site.church.account_id,)
    )
    superuser.execute("set session_replication_role = origin")
    superuser.execute(
        "insert into accounts_before_0012 (tenant_id, account_id, account_ref)"
        " select tenant_id, id, account_ref from provider_accounts where id = %s",
        (site.church.account_id,),
    )
    assert not _confirmed(site, site.church.account_id)
    _upgrade_lists(site)
    assert _confirmed(site, site.church.account_id)


# --- Values sealed before 0013 ---------------------------------------------------------------


def _old_value(site: Site) -> Sealed:
    tid = site.church.tenant_id
    with site.tx() as conn:
        key = load_key(conn, tid, DataKeyKind.SEAL, 1, vault=site.stack.vault)
    nonce = secrets.token_bytes(12)
    aad = aad_for(tid, SealPurpose.USER_IDENTITY, 1)
    return Sealed(1, nonce, AESGCM(key).encrypt(nonce, b'{"name":"x","email":"y"}', aad))


def _opens(site: Site, old: Sealed, row: object) -> bool:
    with site.tx() as conn:
        try:
            open_sealed(
                old, tenant_id=site.church.tenant_id, purpose=SealPurpose.USER_IDENTITY,
                vault=site.stack.vault, conn=conn, bind=place(SealPurpose.USER_IDENTITY, row),
            )  # fmt: skip
        except SealedValueDoesNotOpen:
            return False
    return True


@pytest.mark.parametrize("mac", ["none", "another listing's"])
def test_a_value_the_owner_lists_as_sealed_before_0013_does_not_open(
    site: Site, owner: Any, mac: str
) -> None:
    old = _old_value(site)
    other = site.person(67).user_id
    as_church(owner, site)
    owner.execute(
        "insert into sealed_before_0013 (tenant_id, tbl, col, row_ref, digest)"
        " values (%s, 'users', 'identity_sealed', %s, sha256(%s))",
        (site.church.tenant_id, str(site.church.officer), old.encode()),
    )
    _upgrade_lists(site)
    assert _opens(site, old, site.church.officer)  # listed by the migration, with its MAC
    owner.execute(
        "insert into sealed_before_0013 (tenant_id, tbl, col, row_ref, digest, row_mac)"
        " values (%s, 'users', 'identity_sealed', %s, sha256(%s), %s)",
        (
            site.church.tenant_id, str(other), old.encode(),
            None if mac == "none" else owner.execute(
                "select row_mac from sealed_before_0013 where row_ref = %s",
                (str(site.church.officer),),
            ).fetchall()[0][0],
        ),
    )  # fmt: skip
    assert not _opens(site, old, other)
    assert "listed.sealed" in sweep_finds(site)


# --- Where a church's record starts to need MACs ---------------------------------------------


@pytest.mark.parametrize("table", ["audit_rules_from", "audit_all_macs_from"])
def test_a_starting_point_the_owner_writes_exempts_no_entry(
    site: Site, owner: Any, table: str
) -> None:
    """A church made since 0013 needs a MAC on every entry. The owner writes a starting point
    beyond its record, then an entry is written round the program: it is still caught."""
    tid = site.church.tenant_id
    as_church(owner, site)
    owner.execute(
        f"insert into {table} (tenant_id, from_seq) values (%s, 1000000)",  # noqa: S608
        (tid,),
    )
    with site.tx() as conn:
        conn.execute(
            "select append_audit(%s, %s, 'system', 'giving', 'church.policy_changed', 'church',"
            " %s, null, null, '{}')",
            (tid, site.now(), str(tid)),
        )
    with site.tx() as conn:
        found = verify_chain(conn, tenant_id=tid, vault=site.stack.vault)
    assert found.problem is Problem.MAC_MISSING
    assert "record.rules" in sweep_finds(site)


def test_a_starting_point_given_its_mac_is_used(site: Site, owner: Any) -> None:
    """The way that works: an older church's starting point, given its MAC by the upgrade,
    exempts the older entries before it (the upgrade tier runs it end to end)."""
    tid = site.church.tenant_id
    with site.tx() as conn:
        ((head,),) = conn.execute("select max(seq) from audit_log").fetchall()
    as_church(owner, site)
    owner.execute("insert into audit_rules_from (tenant_id, from_seq) values (%s, %s)",
                  (tid, int(head) + 1))  # fmt: skip
    assert "record.rules" in sweep_finds(site)
    _upgrade_lists(site)
    assert sweep_finds(site) == []
    with site.tx() as conn:
        assert verify_chain(conn, tenant_id=tid, vault=site.stack.vault).ok
