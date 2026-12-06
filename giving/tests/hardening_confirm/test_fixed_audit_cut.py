# SPDX-License-Identifier: AGPL-3.0-or-later
"""CONFIRM N4 (MEDIUM; R3 F7 only partly fixed), fixed (fix-confirm item 5; migration 0012
``audit_anchors``). Was ``defect_audit_cut.py``.

The database superuser, without the master keys, deleted entries from ``n`` on together with
their MACs: the verifier called the shorter chain good and the next entry re-sealed it. Now
every MAC the program writes also moves the church's anchor (the newest MACed entry, its hash,
how many entries carry a MAC; under a MAC of the church's audit key, and only forward), and
the verifier refuses: an anchor that does not check, a chain without the anchor's entry, fewer
MACs than the anchor counts, an entry the program writes with no MAC, MACs with no anchor.

What stays (inherent, stated in ``security-model.md``): someone with the database who kept an
old anchor row puts it back and cuts everything after it: only the head and count mailed in
the weekly digest show that (``verify-audit --expect-head --expect-count``), tested last."""

from __future__ import annotations

import io
from typing import Any

import psycopg
import pytest

from giving.audit import verify_chain
from giving.audit.verify import Problem
from tests.web.support import Site

pytestmark = pytest.mark.db


def _cut_from(superuser: Any, tenant: object, seq: int, *, anchor: bool = False) -> None:
    with superuser.transaction():
        superuser.execute("set local session_replication_role = replica")
        superuser.execute(
            "delete from audit_macs where tenant_id = %s and seq >= %s", (tenant, seq)
        )
        superuser.execute("delete from audit_log where tenant_id = %s and seq >= %s", (tenant, seq))
        if anchor:
            superuser.execute("delete from audit_anchors where tenant_id = %s", (tenant,))


def _verify(site: Site, **kw: Any) -> Any:
    with site.tx() as conn:
        return verify_chain(conn, tenant_id=site.church.tenant_id, vault=site.stack.vault, **kw)


def _switches(officer: Site) -> tuple[int, int]:
    for value in ("off", "on"):
        officer.post(f"{officer.base}/church/switches", {"mail": value})
    with officer.tx() as conn:
        ((first,),) = conn.execute(
            "select min(seq) from audit_log where action = 'switch.church'"
        ).fetchall()
        ((head,),) = conn.execute("select max(seq) from audit_log").fetchall()
    return int(first), int(head)


def test_entries_cut_with_their_macs_are_caught(officer: Site, superuser: Any) -> None:
    tenant = officer.church.tenant_id
    assert _verify(officer).ok
    first, head = _switches(officer)
    assert head > first
    _cut_from(superuser, tenant, first)
    cut = _verify(officer)
    assert (cut.ok, cut.problem) == (False, Problem.ANCHOR_CUT)
    # The program cannot re-seal the cut: its next entry would move the anchor backwards.
    with pytest.raises(psycopg.errors.RaiseException, match="only moves forward"):
        with officer.tx() as conn:
            officer.stack.audit(
                conn, actor=officer.church.officer_principal(), action="settings.update",
                subject=__import__("giving.contracts.audit", fromlist=["SubjectRef"]).SubjectRef(
                    kind="settings", id=str(tenant)),
                data={"changed": ["profile"]}, occurred_at=officer.now(),
                vault=officer.stack.vault,
            )  # fmt: skip
    assert not _verify(officer).ok


def test_the_anchor_cut_with_the_tail_is_caught(officer: Site, superuser: Any) -> None:
    first, _ = _switches(officer)
    _cut_from(superuser, officer.church.tenant_id, first, anchor=True)
    assert _verify(officer).problem is Problem.ANCHOR_LOST


def test_a_mac_removed_or_an_entry_the_program_never_wrote_is_caught(
    officer: Site, superuser: Any
) -> None:
    first, _ = _switches(officer)
    with superuser.transaction():
        superuser.execute("set local session_replication_role = replica")
        superuser.execute(
            "delete from audit_macs where tenant_id = %s and seq = %s",
            (officer.church.tenant_id, first),
        )
    assert _verify(officer).problem is Problem.MAC_MISSING


def test_an_entry_the_database_login_adds_itself_is_caught(officer: Site) -> None:
    """``giving_app`` may call ``append_audit``: an entry of an action only the program's
    writer writes, with no MAC, is caught (it cannot make the MAC)."""
    with officer.tx() as conn:
        conn.execute(
            "select append_audit(%s, %s, 'user', %s, 'manage_users', 'user', %s, null, null,"
            " '{\"change\":\"invited\"}')",
            (officer.church.tenant_id, officer.now(), str(officer.church.officer),
             str(officer.church.officer)),
        )  # fmt: skip
    assert _verify(officer).problem is Problem.MAC_MISSING


def test_a_forged_anchor_does_not_check(officer: Site) -> None:
    with officer.tx() as conn:
        conn.execute("update audit_anchors set mac_count = mac_count + 1")
    assert _verify(officer).problem is Problem.ANCHOR_BAD


def test_a_rollback_to_a_kept_anchor_is_caught_only_by_the_digest(
    officer: Site, superuser: Any
) -> None:
    """Inherent: the superuser saves the anchor row, later cuts the tail back to it and puts
    the old anchor back. The record checks; the head and count from the weekly digest show
    the cut (``verify-audit --expect-head --expect-count``)."""
    tenant = officer.church.tenant_id
    with officer.tx() as conn:
        ((seq, entry_hash, count, version, mac, at),) = conn.execute(
            "select seq, entry_hash, mac_count, key_version, mac, updated_at from audit_anchors"
        ).fetchall()
    _switches(officer)
    digest = _verify(officer)
    ((sealed,),) = officer.rows("select mac_count from audit_anchors")
    with superuser.transaction():
        superuser.execute("set local session_replication_role = replica")
        superuser.execute("delete from audit_macs where tenant_id = %s and seq > %s", (tenant, seq))
        superuser.execute("delete from audit_log where tenant_id = %s and seq > %s", (tenant, seq))
        superuser.execute(
            "update audit_anchors set seq = %s, entry_hash = %s, mac_count = %s,"
            " key_version = %s, mac = %s, updated_at = %s where tenant_id = %s",
            (seq, entry_hash, count, version, mac, at, tenant),
        )
    assert _verify(officer).ok  # the inherent limit
    assert digest.head is not None
    assert _verify(officer, anchor=digest.head).problem is Problem.ANCHOR_MISSING
    assert _verify(officer, expect_count=int(sealed)).problem is Problem.MACS_FEWER


def test_verify_audit_compares_with_the_digest(ops: Any) -> None:
    """The command: ``verify-audit SLUG --expect-head SEQ:HASH --expect-count N``."""
    from giving.ops import cli
    from tests.fixtures.real_stack import ready_church

    church = ready_church(ops.services)
    out = io.StringIO()

    def run(*extra: str) -> tuple[int, str]:
        buffer = io.StringIO()
        code = cli.main(["verify-audit", church.slug, *extra], env=ops.env(), out=buffer,
                        clock=ops.clock, connector=lambda *a: ops.services)  # fmt: skip
        return code, buffer.getvalue()

    code, said = run()
    assert code == 0, said
    with ops.services.pool.connection() as conn:
        del conn
    head = [line for line in said.splitlines() if line.startswith("head:")][0].split()[1]
    count = [line for line in said.splitlines() if line.startswith("sealed entries:")][0]
    seq, short = head.split(":")
    code, said = run("--expect-head", f"{seq}:{short}", "--expect-count", count.split()[-1])
    assert code == 0, said
    code, said = run("--expect-head", f"{int(seq) + 50}:{short}")
    assert code == 1, said
    code, said = run("--expect-count", "99999")
    assert code == 1, said
    del out
