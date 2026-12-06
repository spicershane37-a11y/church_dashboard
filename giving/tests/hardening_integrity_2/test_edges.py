# SPDX-License-Identifier: AGPL-3.0-or-later
"""The integrity leftovers (``fix-integrity-2.md``): the signed manifest's own edges (its MAC
failing, missing, a program change finding a row it did not change), the refusals that
follow from them, and the change job holding a change when another change's step fails."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from giving.contracts.authz import Role
from giving.core.errors import PermissionDenied
from giving.integrity import manifest
from giving.integrity.policy import LOCKED_POLICY
from giving.ops import commands
from giving.tenancy import Tenancy
from giving.vault import first_church_keys
from tests.hardening_integrity_2.conftest import (
    as_church,
    events,
    owner,
    refused,
    run_job,
    site,
    superuser,
    sweep_finds,
)
from tests.web.support import Site, services_of

__all__ = ["owner", "site", "superuser"]

pytestmark = pytest.mark.db

WAITS = {"threshold": "3", "signoffs": "1", "reviewer": "yes"}


def _spoil_manifest_mac(site: Site, superuser: Any) -> None:
    superuser.execute("set session_replication_role = replica")  # past its guard
    superuser.execute(
        "update church_manifests set row_mac = %s where tenant_id = %s",
        (b"\x02" + bytes(36), site.church.tenant_id),
    )
    superuser.execute("set session_replication_role = origin")


def test_a_manifest_whose_mac_fails_is_no_manifest(site: Site, superuser: Any) -> None:
    _spoil_manifest_mac(site, superuser)
    tid, vault = site.church.tenant_id, site.stack.vault
    with site.tx() as conn:
        with pytest.raises(manifest.Broken) as found:
            manifest.load(conn, tid, vault=vault)
        assert found.value.parts == ["manifest"]
        assert manifest.last_known(conn, tid, vault=vault) is None
    check = commands.verify_audit(services_of(site.stack), tid)
    assert check.manifest is None
    assert check.manifest_problem == "the signed list does not match (manifest)"


def test_a_manifest_taken_away_fails_every_check(site: Site, superuser: Any) -> None:
    superuser.execute("set session_replication_role = replica")
    superuser.execute("delete from church_manifests where tenant_id = %s", (site.church.tenant_id,))
    superuser.execute("set session_replication_role = origin")
    with site.tx() as conn, pytest.raises(manifest.Broken):
        manifest.check(conn, site.church.tenant_id, ("policy",), vault=site.stack.vault)
    with pytest.raises(manifest.Broken), site.tx() as conn:  # and no change is signed
        manifest.touch(conn, site.church.tenant_id, "policy",
                       vault=site.stack.vault, at=site.now())  # fmt: skip


def test_a_part_touched_but_unchanged_writes_no_new_version(site: Site) -> None:
    before = site.rows("select version, row_mac from church_manifests")
    with site.tx() as conn:
        manifest.touch(conn, site.church.tenant_id, "policy",
                       vault=site.stack.vault, at=site.now())  # fmt: skip
    assert site.rows("select version, row_mac from church_manifests") == before


def test_a_program_change_finding_a_row_it_did_not_change_signs_nothing(
    site: Site, owner: Any
) -> None:
    """The commit's own comparison: the program changes the policy part only; a user's status
    changed by the owner is unexplained, and the transaction fails (nothing is signed)."""
    clerk = site.person(65, Role.BOOKKEEPER)
    before = site.rows("select version from church_manifests")
    as_church(owner, site)
    owner.execute("alter table users disable trigger user")
    owner.execute("update users set status = 'disabled' where id = %s", (clerk.user_id,))
    owner.execute("alter table users enable trigger user")
    with pytest.raises(manifest.Broken) as found, site.tx() as conn:
        manifest.touch(conn, site.church.tenant_id, "policy",
                       vault=site.stack.vault, at=site.now())  # fmt: skip
    assert found.value.parts == [f"users/{clerk.user_id}"]
    assert site.rows("select version from church_manifests") == before


def test_a_role_is_not_removed_while_the_rows_differ_from_the_manifest(
    site: Site, owner: Any
) -> None:
    clerk = site.person(66, Role.BOOKKEEPER)
    as_church(owner, site)
    owner.execute("alter table users disable trigger user")
    owner.execute("update users set status = 'invited' where id = %s", (site.church.officer,))
    owner.execute("alter table users enable trigger user")
    with pytest.raises(PermissionDenied, match="a record failed its check"), site.tx() as conn:
        site.stack.roles.remove_role(conn, clerk.user_id, Role.BOOKKEEPER,
                                     by=site.church.officer_principal(), at=site.now())  # fmt: skip
    assert site.rows("select count(*) from user_roles where user_id = %s", clerk.user_id) == [(1,)]


def test_verify_audit_names_a_signed_list_that_is_not_the_digests(site: Site) -> None:
    tid = site.church.tenant_id
    with site.tx() as conn:
        signed = manifest.verify(conn, tid, vault=site.stack.vault)
    check = commands.verify_audit(
        services_of(site.stack), tid, expect_manifest=(signed.version, "0" * 16)
    )
    assert check.manifest == signed.fingerprint
    assert check.manifest_problem == "the signed list differs from the digest's"
    prefix = signed.fingerprint.split(":")[1]
    for expected in ((signed.version, prefix), (signed.version - 1, "0" * 16)):
        # the digest's own list, or an older digest's: nothing to say
        check = commands.verify_audit(services_of(site.stack), tid, expect_manifest=expected)
        assert check.manifest_problem is None


def test_a_damaged_policy_with_no_one_to_report_to_is_still_the_locked_policy(
    site: Site, owner: Any
) -> None:
    as_church(owner, site)
    owner.execute("update tenant_settings set policy_mac = %s", (b"\x02" + bytes(36),))
    quiet = Tenancy(first_church_keys(site.stack.vault), vault=site.stack.vault)
    with site.tx() as conn:
        assert quiet.get_policy(conn) == LOCKED_POLICY


def test_the_daily_check_reads_every_step_of_a_privacy_change_that_took_effect(
    site: Site,
) -> None:
    site.sign_in_officer()
    site.step_up()
    site.post(f"{site.base}/church/settings/policy", WAITS)
    site.run_mail()
    site.later(timedelta(days=7, minutes=1))
    run_job(site)
    assert site.rows("select count(*) from policy_proposals where applied_at is not null") == [(1,)]
    assert sweep_finds(site) == []


def test_a_change_is_held_when_another_changes_step_fails_its_check(
    site: Site, superuser: Any
) -> None:
    """The church's first account change took effect; its "applied" MAC is spoiled (a MAC
    column, not in the manifest). A contact change whose time has come is held: who must be
    told is worked out from changes that all check."""
    with site.tx() as conn:
        change = site.stack.church_admin.propose_contact(
            conn, site.church.officer_principal(), "board-new@example.test", at=site.now()
        )
    site.run_mail()
    superuser.execute("set session_replication_role = replica")
    superuser.execute(
        "update church_changes set applied_mac = %s where tenant_id = %s and status = 'applied'",
        (b"\x02" + bytes(36), site.church.tenant_id),
    )
    superuser.execute("set session_replication_role = origin")
    site.later(timedelta(days=7, hours=1))
    run_job(site)
    assert site.rows("select status from church_changes where id = %s", change.id) == [("pending",)]
    refused(site, "change.applied")
    assert "manifest" not in {p for _, p in events(site)}
