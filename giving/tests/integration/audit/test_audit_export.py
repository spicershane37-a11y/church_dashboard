# SPDX-License-Identifier: AGPL-3.0-or-later
"""The church's download of its log, and checking a download with nothing but the file
(S14: "The church can download it")."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest

from giving.audit import AuditWriter, Problem, export_lines, read_rows, verify_export
from giving.audit.export import FORMAT, parse_row
from giving.audit.verify import chain_head
from giving.contracts.audit import SubjectRef
from giving.contracts.authz import Role
from giving.contracts.reasons import AccessReason
from giving.core.clock import FakeClock
from giving.core.errors import InvalidInput
from giving.db import tenant_tx
from giving.db.pool import Pool
from tests.fixtures.factories import Church, make_church
from tests.integration.audit.fakes import NOTE, FakeSeal, FakeVault, church_user

VAULT = FakeVault()


def church_with_entries(app_pool: Pool, clock: FakeClock, n: int = 3) -> Church:
    church = make_church(app_pool, clock)
    steward = church_user(church.tenant_id, Role.STEWARD, code=AccessReason.OTHER, note=NOTE)
    officer = church_user(church.tenant_id, Role.OFFICER)
    writer = AuditWriter(seal=FakeSeal())
    for i in range(n):
        actor, action = (steward, "look_up_giver") if i % 2 else (officer, "manage_funds")
        with tenant_tx(app_pool, church.tenant_id) as conn:
            writer(
                conn,
                actor=actor,
                action=action,
                subject=SubjectRef("giver", f"g-{i}"),
                data={},
                occurred_at=clock.advance(timedelta(hours=1)),
                vault=VAULT,
            )
    return church


def export(app_pool: Pool, church: Church) -> list[str]:
    with tenant_tx(app_pool, church.tenant_id) as conn:
        return list(export_lines(conn, tenant_id=church.tenant_id))


def test_an_export_holds_every_entry_and_verifies_from_the_file_alone(
    app_pool: Pool, clock: FakeClock
) -> None:
    church = church_with_entries(app_pool, clock)
    lines = export(app_pool, church)
    header = json.loads(lines[0])
    assert header["format"] == FORMAT
    assert header["entries"] == 3
    with tenant_tx(app_pool, church.tenant_id) as conn:
        rows = read_rows(conn)
        head = chain_head(conn)
    assert [parse_row(line, church.tenant_id) for line in lines[1:]] == rows
    result = verify_export(lines, anchor=head)
    assert result.ok
    assert result.head == head
    for word in ("phoned", "failed"):
        assert all(word not in line for line in lines)  # the sealed note stays sealed


def test_an_empty_log_exports_and_verifies(app_pool: Pool, clock: FakeClock) -> None:
    lines = export(app_pool, make_church(app_pool, clock))
    assert len(lines) == 1
    assert verify_export(lines).checked == 0


def test_the_export_stops_at_the_head_its_header_names(app_pool: Pool, clock: FakeClock) -> None:
    """An entry written while the export is being read is not half-included."""
    church = church_with_entries(app_pool, clock, n=2)
    officer = church_user(church.tenant_id, Role.OFFICER)
    with tenant_tx(app_pool, church.tenant_id) as conn:
        lines = export_lines(conn, tenant_id=church.tenant_id)
        first = next(lines)
        AuditWriter(seal=FakeSeal())(
            conn,
            actor=officer,
            action="manage_funds",
            subject=SubjectRef("fund", "f-1"),
            data={},
            occurred_at=clock.now(),
            vault=VAULT,
        )
        rest = list(lines)
    assert len(rest) == 2
    assert verify_export([first, *rest]).ok


def test_a_changed_export_line_is_detected(app_pool: Pool, clock: FakeClock) -> None:
    lines = export(app_pool, church_with_entries(app_pool, clock))
    entry = json.loads(lines[2])
    entry["subject_id"] = "g-99"
    tampered = [*lines[:2], json.dumps(entry) + "\n", *lines[3:]]
    result = verify_export(tampered)
    assert (result.problem, result.bad_seq) == (Problem.HASH, 2)


def test_an_export_with_entries_cut_off_or_added_does_not_match_its_header(
    app_pool: Pool, clock: FakeClock
) -> None:
    lines = export(app_pool, church_with_entries(app_pool, clock))
    with pytest.raises(InvalidInput, match="header"):
        verify_export(lines[:-1])
    header = json.loads(lines[0])
    header["entries"] = 2
    with pytest.raises(InvalidInput, match="header"):
        verify_export([json.dumps(header), *lines[1:]])
    assert verify_export([*lines, "\n"]).ok  # a blank line at the end is harmless


@pytest.mark.parametrize(
    "bad",
    [
        lambda e: "not json",
        lambda e: "[1]",
        lambda e: json.dumps({**e, "extra": 1}),
        lambda e: json.dumps({**e, "seq": "1"}),
        lambda e: json.dumps({**e, "seq": True}),
        lambda e: json.dumps({**e, "occurred_at": "yesterday"}),
        lambda e: json.dumps({**e, "occurred_at": "2026-12-01T12:00:00+00:00"}),
        lambda e: json.dumps({**e, "hash": "zz"}),
        lambda e: json.dumps({**e, "hash": 7}),
        lambda e: json.dumps({**e, "actor_id": None}),
    ],
    ids=[
        "not-json",
        "not-an-object",
        "extra-field",
        "seq-as-text",
        "seq-as-bool",
        "not-a-time",
        "time-not-in-hashed-form",
        "hash-not-hex",
        "hash-not-text",
        "missing-text",
    ],
)
def test_a_malformed_export_is_refused(app_pool: Pool, clock: FakeClock, bad: object) -> None:
    lines = export(app_pool, church_with_entries(app_pool, clock, n=1))
    entry = json.loads(lines[1])
    with pytest.raises(InvalidInput):
        verify_export([lines[0], bad(entry)])  # type: ignore[operator]


def test_something_that_is_not_an_export_is_refused() -> None:
    for lines in ([], ['{"format":"something-else"}'], [json.dumps({"format": FORMAT})]):
        with pytest.raises(InvalidInput):
            verify_export(lines)
