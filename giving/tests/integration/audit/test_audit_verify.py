# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tampering with any audit row is detected (BUILD.md P10; S14).

The program cannot change the log (``test_audit_writer``). These tests play someone who
can: an administrator of the database server who switches the append-only triggers off
for one transaction and edits rows directly. The verifier must notice every edit."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import psycopg
import pytest

from giving.audit import (
    AuditWriter,
    ChainHead,
    Problem,
    audit,
    chain_head,
    iter_rows,
    verify_chain,
)
from giving.audit.log import read_rows
from giving.contracts.audit import SubjectRef, audit_hash
from giving.contracts.authz import Role
from giving.contracts.reasons import AccessReason
from giving.core.clock import FakeClock
from giving.core.errors import InvalidInput
from giving.db import tenant_tx
from giving.db.pool import Pool
from giving.vault import LocalKeyVault
from tests.conftest import TestDatabase
from tests.fixtures.factories import Church, make_church
from tests.integration.audit.fakes import NOTE, FakeSeal, church_user

# A real vault: ``giving.audit.audit`` makes the church's ``audit`` key and MACs each entry
# (hardening fix A item 7), so it wraps and unwraps that one key.
VAULT = LocalKeyVault.from_spec(LocalKeyVault.generate_spec())


def chain_of_four(app_pool: Pool, clock: FakeClock) -> Church:
    church = make_church(app_pool, clock)
    officer = church_user(church.tenant_id, Role.OFFICER)
    steward = church_user(church.tenant_id, Role.STEWARD, code=AccessReason.OTHER, note=NOTE)

    writer = AuditWriter(seal=FakeSeal())
    entries = [
        (officer, "manage_funds", SubjectRef("fund", "f-1"), {"change": "created"}),
        (steward, "look_up_giver", SubjectRef("giver", "g-1"), {"shown_fields": ["giver_name"]}),
        (officer, "operate_switches", SubjectRef("switch", "giving"), {"is_off": True}),
        (officer, "manage_settings", SubjectRef("settings", "church"), {"changed": ["limits"]}),
    ]
    for actor, action, subject, data in entries:
        with tenant_tx(app_pool, church.tenant_id) as conn:
            writer(
                conn,
                actor=actor,
                action=action,
                subject=subject,
                data=data,  # type: ignore[arg-type]
                occurred_at=clock.advance(timedelta(minutes=3)),
                vault=VAULT,
            )
    return church


def as_admin(test_db: TestDatabase, sql: str, params: tuple[Any, ...]) -> None:
    """Run ``sql`` past every trigger, as an administrator could (never the program)."""
    with psycopg.Connection.connect(test_db.admin_url) as admin, admin.transaction():
        admin.execute("set local session_replication_role = replica")
        admin.execute(sql, params)  # type: ignore[arg-type]


def test_officer_emails_print_the_first_sixteen_hex_characters_of_the_head() -> None:
    """Decision 17, review F8: the head every officer email and the weekly digest carry."""
    head = ChainHead(seq=7, hash=bytes(range(32)))
    assert head.short_hash == "0001020304050607"


def verify(app_pool: Pool, church: Church, anchor: ChainHead | None = None) -> Any:
    with tenant_tx(app_pool, church.tenant_id) as conn:
        return verify_chain(conn, tenant_id=church.tenant_id, anchor=anchor)


def test_an_untouched_chain_verifies(app_pool: Pool, clock: FakeClock) -> None:
    church = chain_of_four(app_pool, clock)
    with tenant_tx(app_pool, church.tenant_id) as conn:
        head = chain_head(conn)
        rows = list(iter_rows(conn, batch=3))  # several pages
    assert head is not None
    assert head.seq == 4
    assert [r.seq for r in rows] == [1, 2, 3, 4]
    result = verify(app_pool, church, anchor=head)
    assert result.ok
    assert result.checked == 4
    assert result.head == head


def test_an_empty_chain_verifies_and_has_no_head(app_pool: Pool, clock: FakeClock) -> None:
    church = make_church(app_pool, clock)
    with tenant_tx(app_pool, church.tenant_id) as conn:
        assert chain_head(conn) is None
    result = verify(app_pool, church)
    assert result.ok
    assert result.head is None
    missing = verify(app_pool, church, anchor=ChainHead(seq=1, hash=bytes(32)))
    assert missing.problem is Problem.ANCHOR_MISSING


@pytest.mark.parametrize(
    ("column_change", "problem"),
    [
        ("occurred_at = occurred_at + interval '1 microsecond'", Problem.HASH),
        ("actor_kind = 'system'", Problem.HASH),
        ("actor_id = 'scheduler'", Problem.HASH),
        ("action = 'resend_statement'", Problem.HASH),
        ("subject_kind = 'gift'", Problem.HASH),
        ("subject_id = 'g-2'", Problem.HASH),
        ("reason_code = 'giver_asked'", Problem.HASH),
        ("reason_sealed = overlay(reason_sealed placing '\\x00'::bytea from 20)", Problem.HASH),
        ('data = \'{"shown_fields":["giver_email"]}\'', Problem.HASH),
        ("prev_hash = hash", Problem.LINK),
        ("hash = prev_hash", Problem.HASH),
        ("seq = 7", Problem.GAP),
    ],
)
def test_changing_any_field_of_any_entry_is_detected(
    app_pool: Pool, clock: FakeClock, test_db: TestDatabase, column_change: str, problem: Problem
) -> None:
    church = chain_of_four(app_pool, clock)
    as_admin(
        test_db,
        f"update audit_log set {column_change} where tenant_id = %s and seq = 2",  # noqa: S608 - test text
        (church.tenant_id,),
    )
    result = verify(app_pool, church)
    assert result.problem is problem
    assert result.bad_seq == 2
    assert result.checked == 1


def test_removing_an_entry_from_the_middle_is_detected(
    app_pool: Pool, clock: FakeClock, test_db: TestDatabase
) -> None:
    church = chain_of_four(app_pool, clock)
    as_admin(test_db, "delete from audit_log where tenant_id = %s and seq = 3", (church.tenant_id,))
    result = verify(app_pool, church)
    assert (result.problem, result.bad_seq) == (Problem.GAP, 3)


def test_removing_the_newest_entries_is_caught_by_the_anchor(
    app_pool: Pool, clock: FakeClock, test_db: TestDatabase
) -> None:
    church = chain_of_four(app_pool, clock)
    with tenant_tx(app_pool, church.tenant_id) as conn:
        anchor = chain_head(conn)
    as_admin(
        test_db, "delete from audit_log where tenant_id = %s and seq >= 3", (church.tenant_id,)
    )
    assert verify(app_pool, church).ok  # without an outside anchor a shorter chain looks fine
    result = verify(app_pool, church, anchor=anchor)
    assert (result.problem, result.bad_seq) == (Problem.ANCHOR_MISSING, 4)


def test_rewriting_history_with_fresh_hashes_is_caught_by_the_anchor(
    app_pool: Pool, clock: FakeClock, test_db: TestDatabase
) -> None:
    """Someone who changes an entry and recomputes every hash after it makes a chain that
    is consistent in itself; the head the officers were sent no longer matches."""
    church = chain_of_four(app_pool, clock)
    with tenant_tx(app_pool, church.tenant_id) as conn:
        anchor = chain_head(conn)
        rows = read_rows(conn)
    prev = rows[1].hash
    as_admin(
        test_db,
        "update audit_log set subject_id = 'other' where tenant_id = %s and seq = 3",
        (church.tenant_id,),
    )
    with tenant_tx(app_pool, church.tenant_id) as conn:
        rows = read_rows(conn)
    for row in rows[2:]:
        digest = audit_hash(prev, row.payload())
        as_admin(
            test_db,
            "update audit_log set prev_hash = %s, hash = %s where tenant_id = %s and seq = %s",
            (prev, digest, church.tenant_id, row.seq),
        )
        prev = digest
    assert verify(app_pool, church).ok
    result = verify(app_pool, church, anchor=anchor)
    assert (result.problem, result.bad_seq) == (Problem.ANCHOR_DIFFERS, 4)


def test_a_chain_head_is_a_real_head() -> None:
    for seq, digest in ((0, bytes(32)), (True, bytes(32)), (1, bytes(31))):
        with pytest.raises(InvalidInput):
            ChainHead(seq=seq, hash=digest)


def test_reading_is_bounded(app_pool: Pool, clock: FakeClock) -> None:
    church = make_church(app_pool, clock)
    with tenant_tx(app_pool, church.tenant_id) as conn:
        for kwargs in (
            {"limit": 0},
            {"limit": 201},
            {"limit": True},
            {"after_seq": -1},
            {"after_seq": False},
        ):
            with pytest.raises(InvalidInput):
                read_rows(conn, **kwargs)  # type: ignore[arg-type]
        audit(
            conn,
            actor=church_user(church.tenant_id, Role.OFFICER),
            action="manage_funds",
            subject=SubjectRef("fund", "f-1"),
            data={},
            occurred_at=clock.now(),
            vault=VAULT,
        )
        assert repr(read_rows(conn)[0]) == "AuditRow(seq=1, action='manage_funds')"
