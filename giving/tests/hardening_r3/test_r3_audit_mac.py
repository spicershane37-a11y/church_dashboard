# SPDX-License-Identifier: AGPL-3.0-or-later
"""R3 F7 (hardening fix A item 7): a keyed MAC on audit entries under the church's own
``audit`` key, held only wrapped by the key vault. Someone with the database alone can no
longer rebuild the chain with good hashes unseen, cut entries off the end unseen, or add a
MAC of their own; the record's page shows the newest entry and the one the last weekly
email named, to compare with that email."""

from __future__ import annotations

import html
from dataclasses import replace

import pytest

from giving.audit import (
    AuditRow,
    MacChecker,
    Problem,
    chain_head,
    iter_rows,
    last_digest_head,
    verify_chain,
    verify_rows,
)
from giving.contracts.audit import audit_hash, audit_mac
from giving.contracts.states import DataKeyKind
from giving.core.errors import InvalidInput
from giving.notify.summary import queue_weekly_digest
from giving.ops.jobs import StepFailed, verify_audit_chain
from giving.vault.keys import list_keys
from tests.web.support import Site, services_of


def _rebuilt(rows: list[AuditRow], seq: int, data: str) -> list[AuditRow]:
    """The chain as a database owner without the vault would rebuild it after changing entry
    ``seq``: every hash recomputed, so the chain alone looks right."""
    out: list[AuditRow] = []
    prev = rows[0].prev_hash
    for row in rows:
        changed = replace(row, data=data) if row.seq == seq else row
        changed = replace(changed, prev_hash=prev, hash=b"")
        digest = audit_hash(prev, changed.payload())
        out.append(replace(changed, hash=digest))
        prev = digest
    return out


def test_every_entry_the_program_writes_gets_a_mac_that_checks(officer: Site) -> None:
    stack = officer.stack
    with officer.tx() as conn:
        result = verify_chain(conn, tenant_id=officer.church.tenant_id, vault=stack.vault)
        head = chain_head(conn)
        kinds = {key.kind for key in list_keys(conn, officer.church.tenant_id)}
        ((macs,),) = conn.execute("select count(*) from audit_macs").fetchall()
    assert result.ok
    assert head is not None
    assert result.sealed_through == head.seq  # the newest entry is the program's own
    assert DataKeyKind.AUDIT in kinds
    # The integrity round (X6): entries written inside the database's own functions (the
    # role grant) get the program's MAC in the same transaction too, so every entry has one.
    assert macs == head.seq


def _bare_entry(officer: Site, conn: object) -> int:
    """An entry the program's login appended itself (it may call ``append_audit``): no MAC."""
    ((seq,),) = conn.execute(  # type: ignore[attr-defined]
        "select seq from append_audit(app_tenant_id(), %s, 'system', 'giving',"
        " 'settings.update', 'settings', app_tenant_id()::text, null, null, '{\"changed\":[]}')",
        (officer.now(),),
    ).fetchall()
    return int(seq)


def test_a_chain_rebuilt_without_the_vault_is_caught(officer: Site) -> None:
    tenant = officer.church.tenant_id
    with officer.tx() as conn:
        rows = list(iter_rows(conn))
        macs = MacChecker(conn, tenant, vault=officer.stack.vault)
        assert verify_rows(rows, tenant_id=tenant).ok  # no MACs: the hashes alone
        rebuilt = _rebuilt(rows, 2, '{"changed":["forged"]}')
        assert verify_rows(rebuilt, tenant_id=tenant).ok  # the chain alone is fooled
        caught = verify_rows(rebuilt, tenant_id=tenant, macs=macs)
    assert caught.problem is Problem.MAC
    assert caught.bad_seq is not None
    assert caught.bad_seq >= 2


def test_entries_cut_off_the_end_are_caught(officer: Site) -> None:
    tenant = officer.church.tenant_id
    with officer.tx() as conn:
        rows = list(iter_rows(conn))
        macs = MacChecker(conn, tenant, vault=officer.stack.vault)
        cut = verify_rows(rows[:-1], tenant_id=tenant, macs=macs)
    assert cut.problem is Problem.MAC_BEYOND_END
    assert cut.bad_seq == rows[-1].seq


def test_a_mac_made_without_the_churchs_key_does_not_check(officer: Site) -> None:
    """The program's own login may insert into ``audit_macs`` (append-only), so it can add a
    MAC for an entry that has none; without the key it cannot make one that checks, and the
    daily self-check alerts the officers."""
    tenant = officer.church.tenant_id
    with officer.tx() as conn:
        bare = _bare_entry(officer, conn)
        ((entry_hash,),) = conn.execute("select hash from audit_log where seq = %s", (bare,))
        forged = audit_mac(bytes(32), tenant_id=tenant, seq=bare, entry_hash=bytes(entry_hash))
        conn.execute(
            "insert into audit_macs (tenant_id, seq, key_version, mac) values (%s, %s, 1, %s)",
            (tenant, bare, forged),
        )
    with officer.tx() as conn:
        result = verify_chain(conn, tenant_id=tenant, vault=officer.stack.vault)
    assert (result.problem, result.bad_seq) == (Problem.MAC, bare)
    services = services_of(officer.stack)
    with pytest.raises(StepFailed, match="audit_chain_broken"):
        verify_audit_chain(services, tenant, officer.now())


def test_a_mac_under_a_key_the_church_never_had_does_not_check(officer: Site) -> None:
    tenant = officer.church.tenant_id
    with officer.tx() as conn:
        bare = _bare_entry(officer, conn)
        conn.execute(
            "insert into audit_macs (tenant_id, seq, key_version, mac) values (%s, %s, 9, %s)",
            (tenant, bare, bytes(32)),
        )
    with officer.tx() as conn:
        result = verify_chain(conn, tenant_id=tenant, vault=officer.stack.vault)
    assert (result.problem, result.bad_seq) == (Problem.MAC, bare)


def test_the_records_page_shows_the_newest_entry_and_the_last_emails(officer: Site) -> None:
    before = html.unescape(officer.client.get(f"{officer.base}/church/audit").text)
    assert "No weekly email about the record has been sent yet." in before
    stack = officer.stack
    with officer.tx() as conn:
        queue_weekly_digest(
            stack.outbox, conn, "2026-W49", audit=stack.audit, vault=stack.vault,
            at=officer.now(),
        )  # fmt: skip
        sent = last_digest_head(conn)
    assert sent is not None
    page = html.unescape(officer.client.get(f"{officer.base}/church/audit").text)
    with officer.tx() as conn:
        head = chain_head(conn)
    assert head is not None
    # The page's own viewing is written first, so the newest entry is that viewing.
    assert f"The newest entry is number {head.seq}, code {head.short_hash}." in page
    assert f"entry number {sent.seq} had code {sent.short_hash}" in page


def test_a_mac_needs_a_whole_entry_hash(officer: Site) -> None:
    with pytest.raises(InvalidInput):
        audit_mac(bytes(32), tenant_id=officer.church.tenant_id, seq=1, entry_hash=b"short")


def test_an_audit_key_made_meanwhile_by_another_worker_is_used(
    officer: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two workers both find no key: the second, once it holds the key lock, finds the
    first one's key and makes no other."""
    import giving.vault.keys as keys

    real = keys.current_key
    calls: list[int] = []

    def first_misses(*args: object, **kwargs: object) -> tuple[int, bytes]:
        calls.append(1)
        if len(calls) == 1:
            raise keys.NoDataKey("not yet")
        return real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(keys, "current_key", first_misses)
    tenant = officer.church.tenant_id
    with officer.tx() as conn:
        version, _ = keys.audit_key(conn, tenant, vault=officer.stack.vault, at=officer.now())
        assert version == 1
        audit_keys = [k.version for k in list_keys(conn, tenant) if k.kind is DataKeyKind.AUDIT]
    assert audit_keys == [1]
