# SPDX-License-Identifier: AGPL-3.0-or-later
"""The church's download of its own audit log (ENGINEERING-STANDARDS S14: "The church can
download it"), and the check anyone can run on a download.

Format: JSON Lines, UTF-8 (ASCII in practice). The first line is the header::

    {"format": "giving-audit-export-v1", "tenant_id": "...", "entries": 3,
     "head_seq": 3, "head_hash": "<hex>"}

then one line per entry, oldest first, every column of ``audit_log``: bytes as lower-case
hex, ``occurred_at`` exactly as it enters the hash, ``data`` as the canonical JSON text the
hash covers (a string, so it round-trips byte for byte). ``reason_sealed`` stays sealed.

``verify_export`` recomputes the chain from the lines alone, with no database and no key,
so a church (or its auditor) can check a download with this code or their own reading of
``contracts.audit``. Who may download, with what reason, and the entry recording it, are
``authz.guard.export_audit_log``'s.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from datetime import datetime
from typing import TYPE_CHECKING, Final

from giving.audit.log import AuditRow, iter_rows
from giving.audit.verify import ChainHead, Verification, chain_head, verify_rows
from giving.contracts.audit import format_instant
from giving.core.errors import InvalidInput
from giving.core.ids import TenantId, parse_id

if TYPE_CHECKING:
    from giving.db.pool import Conn

FORMAT: Final = "giving-audit-export-v1"
_ROW_KEYS: Final = (
    "seq",
    "occurred_at",
    "actor_kind",
    "actor_id",
    "action",
    "subject_kind",
    "subject_id",
    "reason_code",
    "reason_sealed",
    "data",
    "prev_hash",
    "hash",
)


def _line(value: dict[str, object]) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=True) + "\n"


def row_line(row: AuditRow) -> str:
    """One entry as an export line."""
    return _line(
        {
            "seq": row.seq,
            "occurred_at": format_instant(row.occurred_at),
            "actor_kind": row.actor_kind,
            "actor_id": row.actor_id,
            "action": row.action,
            "subject_kind": row.subject_kind,
            "subject_id": row.subject_id,
            "reason_code": row.reason_code,
            "reason_sealed": None if row.reason_sealed is None else row.reason_sealed.hex(),
            "data": row.data,
            "prev_hash": row.prev_hash.hex(),
            "hash": row.hash.hex(),
        }
    )


def export_lines(conn: Conn, *, tenant_id: TenantId) -> Iterator[str]:
    """The church's whole log as export lines (``conn`` is its ``tenant_tx``). The header
    names the head as it was when the export began; entries are read up to it only, so a
    concurrent writer cannot make the header and the body disagree."""
    head = chain_head(conn)
    yield _line(
        {
            "format": FORMAT,
            "tenant_id": str(tenant_id),
            "entries": 0 if head is None else head.seq,
            "head_seq": None if head is None else head.seq,
            "head_hash": None if head is None else head.hash.hex(),
        }
    )
    if head is None:
        return
    for row in iter_rows(conn):
        if row.seq > head.seq:
            return
        yield row_line(row)


def _text(value: object, name: str, *, nullable: bool = False) -> str | None:
    if value is None and nullable:
        return None
    if not isinstance(value, str):
        raise InvalidInput(f"export field {name} must be text")
    return value


def _hex(value: object, name: str, *, nullable: bool = False) -> bytes | None:
    text = _text(value, name, nullable=nullable)
    if text is None:
        return None
    try:
        return bytes.fromhex(text)
    except ValueError as exc:
        raise InvalidInput(f"export field {name} must be hex") from exc


def _object(line: str) -> dict[str, object]:
    try:
        value = json.loads(line)
    except json.JSONDecodeError as exc:
        raise InvalidInput("an export line is not JSON") from exc
    if not isinstance(value, dict):
        raise InvalidInput("an export line must be an object")
    return value


def parse_row(line: str, tenant_id: TenantId) -> AuditRow:
    """Read one entry line back (refusing anything malformed)."""
    value = _object(line)
    if set(value) != set(_ROW_KEYS):
        raise InvalidInput("an export entry has the wrong fields")
    seq = value["seq"]
    if isinstance(seq, bool) or not isinstance(seq, int):
        raise InvalidInput("export field seq must be a whole number")
    occurred = _text(value["occurred_at"], "occurred_at") or ""
    try:
        occurred_at = datetime.fromisoformat(occurred)
    except ValueError as exc:
        raise InvalidInput("export field occurred_at must be a time") from exc
    if format_instant(occurred_at) != occurred:
        raise InvalidInput("export field occurred_at must be in the hashed form")
    prev_hash = _hex(value["prev_hash"], "prev_hash") or b""
    digest = _hex(value["hash"], "hash") or b""
    return AuditRow(
        tenant_id=tenant_id,
        seq=seq,
        occurred_at=occurred_at,
        actor_kind=_text(value["actor_kind"], "actor_kind") or "",
        actor_id=_text(value["actor_id"], "actor_id") or "",
        action=_text(value["action"], "action") or "",
        subject_kind=_text(value["subject_kind"], "subject_kind") or "",
        subject_id=_text(value["subject_id"], "subject_id") or "",
        reason_code=_text(value["reason_code"], "reason_code", nullable=True),
        reason_sealed=_hex(value["reason_sealed"], "reason_sealed", nullable=True),
        data=_text(value["data"], "data") or "",
        prev_hash=prev_hash,
        hash=digest,
    )


def verify_export(lines: Iterable[str], *, anchor: ChainHead | None = None) -> Verification:
    """Check a downloaded export: the header, every entry's hash and link, and that the
    entries end exactly at the head the header names. ``anchor`` as in ``verify_rows``."""
    it = iter(lines)
    header = _object(next(it, "null"))
    if header.get("format") != FORMAT:
        raise InvalidInput("not an audit export")
    tenant_id = TenantId(parse_id(_text(header.get("tenant_id"), "tenant_id") or ""))
    rows = [parse_row(line, tenant_id) for line in it if line.strip()]
    result = verify_rows(rows, tenant_id=tenant_id, anchor=anchor)
    if not result.ok:
        return result
    head_hash = _hex(header.get("head_hash"), "head_hash", nullable=True)
    claimed = None if head_hash is None else (header.get("head_seq"), head_hash)
    actual = None if result.head is None else (result.head.seq, result.head.hash)
    if claimed != actual or header.get("entries") != result.checked:
        raise InvalidInput("the export's header does not match its entries")
    return result
