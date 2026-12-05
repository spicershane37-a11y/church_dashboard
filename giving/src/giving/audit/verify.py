# SPDX-License-Identifier: AGPL-3.0-or-later
"""The chain verifier (ENGINEERING-STANDARDS S14): walk a church's entries in ``seq``
order and recompute every hash.

What it catches, and how:

* a changed field in any entry: that entry's recomputed hash differs (``hash``);
* a changed ``hash`` or ``prev_hash``: the link to the previous entry breaks (``link``),
  or the recomputed hash differs;
* a removed, added or reordered entry: ``seq`` is not the next number (``gap``), or the
  link breaks;
* an entry from another church copied in: ``wrong_church`` (and its hash would differ);
* entries removed from the end, or the whole chain rebuilt from scratch with good hashes:
  only an anchor kept somewhere else can show this. The officers' monthly summary carries
  the chain head (``head_seq``, ``head_hash``, ``contracts.email``); pass it as ``anchor``
  and the verifier checks that the chain still has that entry with that hash
  (``anchor_missing``, ``anchor_differs``).

The first problem found is reported with its ``seq``; the walk stops there.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

from giving.audit.log import AuditRow, iter_rows
from giving.contracts.audit import ZERO_HASH, audit_hash
from giving.core.errors import InvalidInput
from giving.core.ids import TenantId

if TYPE_CHECKING:
    from giving.db.pool import Conn


class Problem(StrEnum):
    WRONG_CHURCH = "wrong_church"
    GAP = "gap"
    LINK = "link"
    HASH = "hash"
    ANCHOR_MISSING = "anchor_missing"
    ANCHOR_DIFFERS = "anchor_differs"


@dataclass(frozen=True, slots=True)
class ChainHead:
    """The latest entry's number and hash: what the monthly summary carries."""

    seq: int
    hash: bytes

    def __post_init__(self) -> None:
        if isinstance(self.seq, bool) or self.seq < 1:
            raise InvalidInput("a chain head's seq starts at 1")
        if len(self.hash) != 32:
            raise InvalidInput("a chain head's hash is 32 bytes")


@dataclass(frozen=True, slots=True)
class Verification:
    """The verifier's answer. ``checked``: entries whose hash was recomputed and found
    right. ``head``: the last good entry (``None`` for an empty chain). ``problem`` and
    ``bad_seq``: the first fault, if any."""

    checked: int
    head: ChainHead | None
    problem: Problem | None = None
    bad_seq: int | None = None

    @property
    def ok(self) -> bool:
        return self.problem is None


def verify_rows(
    rows: Iterable[AuditRow], *, tenant_id: TenantId, anchor: ChainHead | None = None
) -> Verification:
    """Verify a whole chain from ``seq`` 1, given its rows in ``seq`` order."""
    expected_seq, prev = 1, ZERO_HASH
    head: ChainHead | None = None
    anchor_seen = False

    def fail(problem: Problem, seq: int) -> Verification:
        return Verification(checked=expected_seq - 1, head=head, problem=problem, bad_seq=seq)

    for row in rows:
        if row.tenant_id != tenant_id:
            return fail(Problem.WRONG_CHURCH, row.seq)
        if row.seq != expected_seq:
            return fail(Problem.GAP, expected_seq)
        if row.prev_hash != prev:
            return fail(Problem.LINK, row.seq)
        if audit_hash(prev, row.payload()) != row.hash:
            return fail(Problem.HASH, row.seq)
        if anchor is not None and row.seq == anchor.seq:
            if row.hash != anchor.hash:
                return fail(Problem.ANCHOR_DIFFERS, row.seq)
            anchor_seen = True
        prev, head = row.hash, ChainHead(seq=row.seq, hash=row.hash)
        expected_seq += 1
    if anchor is not None and not anchor_seen:
        return fail(Problem.ANCHOR_MISSING, anchor.seq)
    return Verification(checked=expected_seq - 1, head=head)


def verify_chain(
    conn: Conn, *, tenant_id: TenantId, anchor: ChainHead | None = None
) -> Verification:
    """Verify the church's whole chain in the database (``conn`` is its ``tenant_tx``)."""
    return verify_rows(iter_rows(conn), tenant_id=tenant_id, anchor=anchor)


def chain_head(conn: Conn) -> ChainHead | None:
    """The church's latest entry, for the monthly summary (``None``: no entries yet)."""
    row = conn.execute("select seq, hash from audit_log order by seq desc limit 1").fetchone()
    if row is None:
        return None
    return ChainHead(seq=int(row[0]), hash=bytes(row[1]))
