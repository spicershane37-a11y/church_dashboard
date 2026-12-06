# SPDX-License-Identifier: AGPL-3.0-or-later
"""CONFIRM N4 (MEDIUM; R3 F7 only partly fixed): the database superuser, WITHOUT the master
keys, cuts or rewrites a church's record from any entry on, unseen.

The keyed MACs catch a changed entry and entries cut off the end **while their MACs stay**.
But an entry with no MAC is accepted (entries written inside the database's functions have
none), so whoever deletes the entries from ``n`` on **and their MACs** leaves a chain that
``verify-audit``, the daily ``audit_chain`` check and ``restore-check`` all call good, "keyed
MACs right through entry n-1". The program's next ordinary entry then gets a MAC that, through
the chain, vouches for the cut record. Entries the program writes always carry a MAC, so an
entry the program writes (``AuditWriter``: not one of the database functions' own actions)
with no MAC, or a MAC count that falls, is the trace the verifier could look for.

``security-model.md`` says "Change the record of who did what, but not unseen ... Someone with
both the database and the master key could still rebuild it": the database alone is enough.

Not collected (``defect_*``): fails while the defect stands."""

from __future__ import annotations

from typing import Any

import pytest

from giving.audit import verify_chain
from tests.web.support import Site

pytestmark = pytest.mark.db


def _cut_from(superuser: Any, tenant: object, seq: int) -> None:
    with superuser.transaction():
        superuser.execute("set local session_replication_role = replica")
        superuser.execute(
            "delete from audit_macs where tenant_id = %s and seq >= %s", (tenant, seq)
        )
        superuser.execute("delete from audit_log where tenant_id = %s and seq >= %s", (tenant, seq))


def test_entries_cut_with_their_macs_are_caught(officer: Site, superuser: Any) -> None:
    tenant = officer.church.tenant_id
    # Something worth hiding: the officer turns the church's mail off and on again.
    for value in ("off", "on"):
        officer.post(f"{officer.base}/church/switches", {"mail": value})
    with officer.tx() as conn:
        ((first,),) = conn.execute(
            "select min(seq) from audit_log where action = 'switch.church'"
        ).fetchall()
        ((head,),) = conn.execute("select max(seq) from audit_log").fetchall()
    assert first is not None
    assert head > first
    _cut_from(superuser, tenant, first)
    with officer.tx() as conn:
        cut = verify_chain(conn, tenant_id=tenant, vault=officer.stack.vault)
    # One more ordinary entry by the program (the officer signs in again) re-seals the cut.
    officer.sign_in_officer()
    with officer.tx() as conn:
        later = verify_chain(conn, tenant_id=tenant, vault=officer.stack.vault)
    assert not (cut.ok and later.ok and later.sealed_through == later.checked), (
        f"entries {first}..{head} and their MACs were deleted by the superuser without the"
        f" master keys; the verifier called it good, and the next entry sealed it"
        f" ({later.checked} entries, keyed MACs right through {later.sealed_through})"
    )
