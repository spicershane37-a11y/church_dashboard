# SPDX-License-Identifier: AGPL-3.0-or-later
"""The audit log's hash chain: the database computes exactly what contracts.audit defines
(ENGINEERING-STANDARDS S14). P10 builds the writer and verifier on this."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta

import psycopg
import pytest
from psycopg import errors

from giving.contracts.audit import ZERO_HASH, audit_hash, audit_payload, canonical_json
from giving.core.clock import FakeClock
from giving.core.ids import TenantId
from giving.db import tenant_tx
from giving.db.pool import Conn, Pool
from tests.conftest import TestDatabase
from tests.fixtures.factories import fake_sealed, make_church

# Migration 0002: the program appends only through append_audit() (decision 17).
INSERT = "select seq, prev_hash, hash from append_audit(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"


@contextmanager
def owner_church_tx(test_db: TestDatabase, tenant_id: TenantId) -> Iterator[Conn]:
    """A transaction as giving_owner for one church: the trigger's own rules, proved even for
    a writer that goes round append_audit()."""
    with psycopg.Connection.connect(test_db.owner_url) as conn, conn.transaction():
        conn.execute("select set_config('app.tenant_id', %s, true)", (str(tenant_id),))
        yield conn


Reason = tuple[str, bytes | None] | None


def write(
    conn: Conn,
    tenant_id: TenantId,
    occurred_at: datetime,
    *,
    reason: Reason = None,
    data: str = "{}",
    action: str = "look_up_giver",
) -> tuple[int, bytes, bytes]:
    code, sealed = reason or (None, None)
    row = conn.execute(
        INSERT,
        (tenant_id, occurred_at, "user", "u-1", action, "giver", "g-1", code, sealed, data),
    ).fetchone()
    assert row is not None
    return row[0], bytes(row[1]), bytes(row[2])


def expected_hash(
    tenant_id: TenantId,
    seq: int,
    prev: bytes,
    occurred_at: datetime,
    reason: Reason,
    data: str,
    action: str = "look_up_giver",
) -> bytes:
    code, sealed = reason or (None, None)
    payload = audit_payload(
        tenant_id=tenant_id,
        seq=seq,
        occurred_at=occurred_at,
        actor_kind="user",
        actor_id="u-1",
        action=action,
        subject_kind="giver",
        subject_id="g-1",
        reason_code=code,
        reason_sealed=sealed,
        data_json=data,
    )
    return audit_hash(prev, payload)


def test_the_database_chain_matches_the_contract_and_has_no_gaps(
    app_pool: Pool, clock: FakeClock
) -> None:
    a, b = make_church(app_pool, clock), make_church(app_pool, clock)
    entries: list[tuple[Reason, str]] = [
        (None, canonical_json({})),
        (("giver_asked", None), canonical_json({"year": 2026})),
        (("other", fake_sealed()), canonical_json({"code": "café✓", "list": [1, True, None]})),
    ]
    for church in (a, b):
        prev = ZERO_HASH
        for number, (reason, data) in enumerate(entries, start=1):
            when = clock.advance(timedelta(microseconds=123_457))
            with tenant_tx(app_pool, church.tenant_id) as conn:
                seq, prev_hash, digest = write(
                    conn, church.tenant_id, when, reason=reason, data=data
                )
            assert seq == number
            assert prev_hash == prev
            assert digest == expected_hash(church.tenant_id, seq, prev, when, reason, data)
            prev = digest


def test_a_wrong_seq_prev_hash_or_hash_is_refused(
    app_pool: Pool, clock: FakeClock, test_db: TestDatabase
) -> None:
    church = make_church(app_pool, clock)
    tid = church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        write(conn, tid, clock.now())
    bad_values = [
        ("seq", 5, "audit seq must be 2"),
        ("prev_hash", b"\x01" * 32, "prev_hash does not match"),
        ("hash", b"\x02" * 32, "hash does not match"),
    ]
    for column, value, message in bad_values:
        with (
            pytest.raises(errors.RaiseException, match=message),
            owner_church_tx(test_db, tid) as conn,
        ):
            conn.execute(
                f"insert into audit_log (tenant_id, occurred_at, recorded_at, actor_kind,"  # noqa: S608 - fixed names
                f" actor_id, action, subject_kind, subject_id, data, {column})"
                " values (%s, %s, %s, 'system', 'tests', 'test.bad', 'church', 'c', '{}', %s)",
                (tid, clock.now(), clock.now(), value),
            )


def test_supplying_the_right_values_is_accepted(
    app_pool: Pool, clock: FakeClock, test_db: TestDatabase
) -> None:
    church = make_church(app_pool, clock)
    tid = church.tenant_id
    when = clock.now()
    digest = expected_hash(tid, 1, ZERO_HASH, when, None, "{}")
    with owner_church_tx(test_db, tid) as conn:
        row = conn.execute(
            "insert into audit_log (tenant_id, seq, occurred_at, recorded_at, actor_kind,"
            " actor_id, action, subject_kind, subject_id, data, prev_hash, hash)"
            " values (%s, 1, %s, %s, 'user', 'u-1', 'look_up_giver', 'giver', 'g-1', '{}', %s,"
            " %s) returning hash",
            (tid, when, when, ZERO_HASH, digest),
        ).fetchone()
    assert row is not None
    assert bytes(row[0]) == digest


def test_audit_data_must_be_a_json_object(app_pool: Pool, clock: FakeClock) -> None:
    church = make_church(app_pool, clock)
    for data in ("[1]", "not json"):
        with (
            pytest.raises((errors.CheckViolation, errors.InvalidTextRepresentation)),
            tenant_tx(app_pool, church.tenant_id) as conn,
        ):
            write(conn, church.tenant_id, clock.now(), data=data)


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("actor_id", "Test Officer 001"),
        ("subject_id", "Test Giver 001"),
        ("data", '{"note":"Test Giver 001"}'),
        ("data", '{"email":"giver001@example.test"}'),
        ("reason_code", "because"),
    ],
)
def test_the_audit_log_refuses_free_text(
    app_pool: Pool, clock: FakeClock, column: str, value: str
) -> None:
    """Review B4: the log is append-only and hashed, so a name written there could never be
    removed. Everything but the sealed note is an id, a code or canonical JSON of codes."""
    church = make_church(app_pool, clock)
    values = {
        "actor_id": "u-1",
        "subject_id": "g-1",
        "data": "{}",
        "reason_code": None,
        column: value,
    }
    with (
        pytest.raises((errors.CheckViolation, errors.InvalidTextRepresentation)),
        tenant_tx(app_pool, church.tenant_id) as conn,
    ):
        conn.execute(
            "select append_audit(%s, %s, 'user', %s, 'look_up_giver', 'giver', %s, %s, null, %s)",
            (
                church.tenant_id,
                clock.now(),
                values["actor_id"],
                values["subject_id"],
                values["reason_code"],
                values["data"],
            ),
        )


def test_other_needs_a_sealed_note_and_a_note_needs_a_code(
    app_pool: Pool, clock: FakeClock
) -> None:
    church = make_church(app_pool, clock)
    for code, sealed in (("other", None), (None, fake_sealed())):
        with pytest.raises(errors.CheckViolation), tenant_tx(app_pool, church.tenant_id) as conn:
            write(conn, church.tenant_id, clock.now(), reason=(code, sealed))  # type: ignore[arg-type]
