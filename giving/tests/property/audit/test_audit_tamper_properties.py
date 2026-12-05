# SPDX-License-Identifier: AGPL-3.0-or-later
"""Any change to any entry of a chain is found, at that entry (S14). In memory, so that
Hypothesis can try many chains, entries and changes; the database version of the same
check is ``tests/integration/audit/test_audit_verify.py``."""

from __future__ import annotations

import dataclasses
import uuid
from datetime import UTC, datetime, timedelta

from hypothesis import given
from hypothesis import strategies as st

from giving.audit import AuditRow, Problem, verify_rows
from giving.contracts.audit import ZERO_HASH, audit_hash
from giving.core.ids import TenantId

CHURCH = TenantId(uuid.UUID("00000000-0000-4000-8000-000000000001"))
OTHER = TenantId(uuid.UUID("00000000-0000-4000-8000-000000000002"))
START = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)

words = st.from_regex(r"[a-z][a-z0-9_.]{0,10}", fullmatch=True)
entries = st.tuples(
    words,
    words,
    st.sampled_from(["user", "system", "giver"]),
    st.none() | st.sampled_from(["giver_asked", "other"]),
    st.none() | st.binary(min_size=33, max_size=40),
    st.from_regex(r"\{(\"[a-z]{1,4}\":[0-9]{1,3})?\}", fullmatch=True),
)


def make_chain(raw: list[tuple[str, str, str, str | None, bytes | None, str]]) -> list[AuditRow]:
    rows, prev = [], ZERO_HASH
    for seq, (action, subject, actor_kind, code, sealed, data) in enumerate(raw, start=1):
        row = AuditRow(
            tenant_id=CHURCH,
            seq=seq,
            occurred_at=START + timedelta(seconds=seq, microseconds=seq),
            actor_kind=actor_kind,
            actor_id="u-1",
            action=action,
            subject_kind="giver",
            subject_id=subject,
            reason_code=code,
            reason_sealed=sealed,
            data=data,
            prev_hash=prev,
            hash=b"",
        )
        row = dataclasses.replace(row, hash=audit_hash(prev, row.payload()))
        rows.append(row)
        prev = row.hash
    return rows


def changed(row: AuditRow, field: str) -> AuditRow:
    value = getattr(row, field)
    if field == "occurred_at":
        new: object = value + timedelta(microseconds=1)
    elif field == "tenant_id":
        new = OTHER
    elif field == "seq":
        new = value + 1
    elif field in {"prev_hash", "hash"}:
        new = bytes([value[0] ^ 1]) + value[1:]
    elif field == "reason_sealed":
        new = b"\x01" * 33 if value is None else None
    elif field == "reason_code":
        new = "board_review" if value != "board_review" else None
    else:
        new = value + "x"
    return dataclasses.replace(row, **{field: new})


FIELDS = [f.name for f in dataclasses.fields(AuditRow)]
EXPECTED = {"tenant_id": Problem.WRONG_CHURCH, "seq": Problem.GAP, "prev_hash": Problem.LINK}


@given(st.lists(entries, min_size=1, max_size=8), st.data())
def test_any_change_to_any_entry_is_found_at_that_entry(raw: list, data: st.DataObject) -> None:  # type: ignore[type-arg]
    rows = make_chain(raw)
    assert verify_rows(rows, tenant_id=CHURCH).ok
    at = data.draw(st.integers(0, len(rows) - 1))
    field = data.draw(st.sampled_from(FIELDS))
    tampered = [*rows[:at], changed(rows[at], field), *rows[at + 1 :]]
    result = verify_rows(tampered, tenant_id=CHURCH)
    assert result.problem is EXPECTED.get(field, Problem.HASH)
    assert result.bad_seq == at + 1
    assert result.checked == at


@given(st.lists(entries, min_size=2, max_size=8), st.data())
def test_removing_or_reordering_entries_is_found(raw: list, data: st.DataObject) -> None:  # type: ignore[type-arg]
    rows = make_chain(raw)
    at = data.draw(st.integers(0, len(rows) - 2))
    removed = rows[:at] + rows[at + 1 :]
    assert verify_rows(removed, tenant_id=CHURCH).problem is Problem.GAP
    swapped = [*rows[:at], rows[at + 1], rows[at], *rows[at + 2 :]]
    assert verify_rows(swapped, tenant_id=CHURCH).problem is Problem.GAP
