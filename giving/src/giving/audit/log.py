# SPDX-License-Identifier: AGPL-3.0-or-later
"""Reading a church's audit log: the row shape shared by the reader, the verifier and the
export, and the redaction of a row for someone who may not see giver ids.

Every function takes the church's ``tenant_tx``; row-level security shows only that
church's rows. Nothing here opens a sealed reason note: it stays sealed in every view and
in the export.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any, Final

from giving.contracts.audit import audit_payload
from giving.contracts.authz import Decision, Field, PrincipalKind
from giving.core.errors import InvalidInput
from giving.core.ids import TenantId

if TYPE_CHECKING:
    from giving.db.pool import Conn

MAX_READ: Final = 200
GIVER_SUBJECT_KINDS: Final = frozenset(
    {"giver", "giver_record", "gift", "schedule", "statement", "payment_method"}
)
"""Subjects that belong to one giver: their id is withheld from anyone who may not see
giver ids (a gift's id leads to its giver as surely as the giver's own)."""
GIVER_DATA_KEYS: Final = frozenset(
    {"giver_id", "gift_id", "schedule_id", "statement_id", "payment_method_id"}
)
"""``data`` keys whose values lead to one giver; an entry carrying any of them has its data
withheld from anyone who may not see giver ids."""
HIDDEN: Final = "hidden"
DENIED_SUBJECT: Final = "denied"
"""The subject kind of a refusal written **before migration 0004** (review F14): under the
refused action's own name, with subject id ``<deny reason>:<resource kind>:<our id>``. The id
part is withheld like any other subject when it is a giver's. Refusals are now
``access.denied`` entries whose subject is the thing asked for (``contracts.audit``), withheld
by its kind like any other; such old rows stay in a chain for good, so they are still read."""

_SELECT_AFTER = (
    "select tenant_id, seq, occurred_at, actor_kind, actor_id, action, subject_kind,"
    " subject_id, reason_code, reason_sealed, data, prev_hash, hash, recorded_at"
    " from audit_log where seq > %s order by seq limit %s"
)


@dataclass(frozen=True, slots=True)
class AuditRow:
    """One row of ``audit_log`` exactly as stored. ``reason_sealed`` is the sealed note's
    bytes (``Sealed.encode()``) and is never opened here; ``data`` is the canonical JSON
    text the hash covers. ``recorded_at`` is the database's own time of the insert
    (migration 0002); it is not hashed (the 0001 chain stays valid) and not exported, so it
    is ``None`` for a row read back from an export."""

    tenant_id: TenantId
    seq: int
    occurred_at: datetime
    actor_kind: str
    actor_id: str
    action: str
    subject_kind: str
    subject_id: str
    reason_code: str | None
    reason_sealed: bytes | None
    data: str
    prev_hash: bytes
    hash: bytes
    recorded_at: datetime | None = field(default=None, compare=False)

    def payload(self) -> bytes:
        """The bytes this row's hash covers (``contracts.audit.audit_payload``)."""
        return audit_payload(
            tenant_id=self.tenant_id,
            seq=self.seq,
            occurred_at=self.occurred_at,
            actor_kind=self.actor_kind,
            actor_id=self.actor_id,
            action=self.action,
            subject_kind=self.subject_kind,
            subject_id=self.subject_id,
            reason_code=self.reason_code,
            reason_sealed=self.reason_sealed,
            data_json=self.data,
        )

    def __repr__(self) -> str:
        return f"AuditRow(seq={self.seq}, action={self.action!r})"


def _row(values: tuple[Any, ...]) -> AuditRow:
    (tid, seq, at, a_kind, a_id, action, s_kind, s_id, code, sealed, data, prev, digest, rec) = (
        values
    )
    return AuditRow(
        tenant_id=TenantId(tid),
        seq=int(seq),
        occurred_at=at,
        actor_kind=str(a_kind),
        actor_id=str(a_id),
        action=str(action),
        subject_kind=str(s_kind),
        subject_id=str(s_id),
        reason_code=None if code is None else str(code),
        reason_sealed=None if sealed is None else bytes(sealed),
        data=str(data),
        prev_hash=bytes(prev),
        hash=bytes(digest),
        recorded_at=rec,
    )


def read_rows(conn: Conn, *, after_seq: int = 0, limit: int = 50) -> list[AuditRow]:
    """Up to ``limit`` (at most 200) rows with ``seq > after_seq``, oldest first."""
    if isinstance(limit, bool) or not 1 <= limit <= MAX_READ:
        raise InvalidInput("read 1 to 200 audit entries at a time")
    if isinstance(after_seq, bool) or after_seq < 0:
        raise InvalidInput("after_seq cannot be negative")
    rows = conn.execute(_SELECT_AFTER, (after_seq, limit)).fetchall()
    return [_row(tuple(r)) for r in rows]


def iter_rows(conn: Conn, *, after_seq: int = 0, batch: int = MAX_READ) -> Iterator[AuditRow]:
    """Every row with ``seq > after_seq``, oldest first, read ``batch`` at a time."""
    while True:
        rows = read_rows(conn, after_seq=after_seq, limit=batch)
        yield from rows
        if len(rows) < batch:
            return
        after_seq = rows[-1].seq


@dataclass(frozen=True, slots=True)
class AuditEntry:
    """A row as shown on the log screen: no hashes, no sealed bytes (only whether a note was
    given), and ``hidden`` in place of ids the viewer may not see."""

    seq: int
    occurred_at: datetime
    actor_kind: str
    actor_id: str
    action: str
    subject_kind: str
    subject_id: str
    reason_code: str | None
    has_note: bool
    data: str


def entry_for(row: AuditRow, decision: Decision) -> AuditEntry:
    """``row`` as ``decision`` lets its viewer see it. Without the right to see giver ids,
    a giver's id is withheld wherever it can appear: as the actor, as the subject (or a
    subject that belongs to one giver), and in ``data``."""
    if not decision.allowed:
        raise InvalidInput("an entry is shown only under an allowing decision")
    entry = AuditEntry(
        seq=row.seq,
        occurred_at=row.occurred_at,
        actor_kind=row.actor_kind,
        actor_id=row.actor_id,
        action=row.action,
        subject_kind=row.subject_kind,
        subject_id=row.subject_id,
        reason_code=row.reason_code,
        has_note=row.reason_sealed is not None,
        data=row.data,
    )
    if Field.GIVER_ID not in decision.redact:
        return entry
    if entry.actor_kind == PrincipalKind.GIVER.value:
        entry = replace(entry, actor_id=HIDDEN)
    if entry.subject_kind in GIVER_SUBJECT_KINDS:
        entry = replace(entry, subject_id=HIDDEN)
    if entry.subject_kind == DENIED_SUBJECT:
        reason, _, rest = entry.subject_id.partition(":")
        kind, _, _ = rest.partition(":")
        if kind in GIVER_SUBJECT_KINDS:
            entry = replace(entry, subject_id=f"{reason}:{kind}:{HIDDEN}")
    if GIVER_DATA_KEYS & set(json.loads(entry.data)):
        entry = replace(entry, data="{}")
    return entry
