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

**Entries dated away from when they were written (review F7).** Since migration 0002 the
database stamps each entry's ``recorded_at`` from its own clock and refuses an entry dated
more than ``audit_backdate_allowance()`` (5 minutes) before the church's latest. The program
still chooses ``occurred_at`` (the hashed time, from its injected clock), so the verifier lists
in ``Verification.time_skewed`` every checked entry whose ``occurred_at`` is more than
``TIME_ALLOWANCE`` away from its ``recorded_at``, either way. That list is a report for a
person, not a broken chain: ``ok`` stays about the chain alone (tests move a fake clock, so
their entries are all "skewed"). An export carries no ``recorded_at``, so it reports none.

**What the program's own login can still forge.** ``giving_app`` may call ``append_audit``:
it can add an entry naming any actor of its church, with any action and data the registry
allows, dated within the allowance of now. It cannot change, remove or reorder an entry, date
one far into the past without showing up here, or write a role change without its entry.
Only an anchor kept outside the database (the chain head in every officer email and the
weekly digest, decision 17) shows a chain cut or rebuilt by the database owner.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Final

from giving.audit.log import AuditRow, iter_rows
from giving.audit.macs import MacChecker
from giving.contracts.audit import ZERO_HASH, audit_hash
from giving.core.errors import InvalidInput
from giving.core.ids import TenantId

if TYPE_CHECKING:
    from giving.contracts.vault import KeyVault
    from giving.db.pool import Conn


TIME_ALLOWANCE: Final = timedelta(minutes=5)
"""The database's ``audit_backdate_allowance()``: how far ``occurred_at`` may sit from
``recorded_at`` before the verifier lists the entry."""


class Problem(StrEnum):
    WRONG_CHURCH = "wrong_church"
    GAP = "gap"
    LINK = "link"
    HASH = "hash"
    ANCHOR_MISSING = "anchor_missing"
    ANCHOR_DIFFERS = "anchor_differs"
    MAC = "mac"  # an entry's keyed MAC does not check (fix A item 7)
    MAC_BEYOND_END = "mac_beyond_end"  # a MAC names an entry the chain no longer has


@dataclass(frozen=True, slots=True)
class ChainHead:
    """The latest entry's number and hash: what every officer email and the weekly
    ``AUDIT_DIGEST`` carry (decision 17; P11 renders ``seq`` and ``short_hash``)."""

    seq: int
    hash: bytes

    def __post_init__(self) -> None:
        if isinstance(self.seq, bool) or self.seq < 1:
            raise InvalidInput("a chain head's seq starts at 1")
        if len(self.hash) != 32:
            raise InvalidInput("a chain head's hash is 32 bytes")

    @property
    def short_hash(self) -> str:
        """The first 16 hex characters of the hash, as officer emails print it."""
        return self.hash.hex()[:16]


@dataclass(frozen=True, slots=True)
class Verification:
    """The verifier's answer. ``checked``: entries whose hash was recomputed and found
    right. ``head``: the last good entry (``None`` for an empty chain). ``problem`` and
    ``bad_seq``: the first fault, if any. ``time_skewed``: the checked entries dated more
    than ``TIME_ALLOWANCE`` away from when the database recorded them (module notes).
    ``sealed_through``: the highest checked entry whose keyed MAC was checked and right, so
    entries 1 to it are vouched for by the key vault (``None``: MACs not checked, or none)."""

    checked: int
    head: ChainHead | None
    problem: Problem | None = None
    bad_seq: int | None = None
    time_skewed: tuple[int, ...] = ()
    sealed_through: int | None = None

    @property
    def ok(self) -> bool:
        return self.problem is None


def verify_rows(
    rows: Iterable[AuditRow],
    *,
    tenant_id: TenantId,
    anchor: ChainHead | None = None,
    macs: MacChecker | None = None,
) -> Verification:
    """Verify a whole chain from ``seq`` 1, given its rows in ``seq`` order; with ``macs``,
    every stored keyed MAC too (``audit.macs``)."""
    expected_seq, prev = 1, ZERO_HASH
    head: ChainHead | None = None
    anchor_seen = False
    skewed: list[int] = []
    sealed: int | None = None

    def fail(problem: Problem, seq: int) -> Verification:
        return Verification(
            checked=expected_seq - 1,
            head=head,
            problem=problem,
            bad_seq=seq,
            time_skewed=tuple(skewed),
            sealed_through=sealed,
        )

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
        if macs is not None:
            right = macs.check(row.seq, row.hash)
            if right is False:
                return fail(Problem.MAC, row.seq)
            if right:
                sealed = row.seq
        if row.recorded_at is not None and abs(row.recorded_at - row.occurred_at) > (
            TIME_ALLOWANCE
        ):
            skewed.append(row.seq)
        prev, head = row.hash, ChainHead(seq=row.seq, hash=row.hash)
        expected_seq += 1
    if anchor is not None and not anchor_seen:
        return fail(Problem.ANCHOR_MISSING, anchor.seq)
    beyond = None if macs is None else macs.highest()
    if beyond is not None and beyond >= expected_seq:
        return fail(Problem.MAC_BEYOND_END, beyond)
    return Verification(
        checked=expected_seq - 1, head=head, time_skewed=tuple(skewed), sealed_through=sealed
    )


def verify_chain(
    conn: Conn,
    *,
    tenant_id: TenantId,
    anchor: ChainHead | None = None,
    vault: KeyVault | None = None,
) -> Verification:
    """Verify the church's whole chain in the database (``conn`` is its ``tenant_tx``); with
    ``vault``, every keyed MAC as well (hardening fix A item 7: ``verify-audit``, the daily
    self-check)."""
    macs = None if vault is None else MacChecker(conn, tenant_id, vault=vault)
    return verify_rows(iter_rows(conn), tenant_id=tenant_id, anchor=anchor, macs=macs)


def last_digest_head(conn: Conn) -> ChainHead | None:
    """The chain head as the latest weekly digest sent it (``audit.head_sent``), read back
    from the chain itself (``None``: no digest yet, or it named no entry). Shown on the
    record's page beside the current head, so an officer can compare it with the email."""
    row = conn.execute(
        "select a.seq, a.hash from audit_log a where a.seq = ("
        " select (d.data::jsonb ->> 'head_seq')::bigint from audit_log d"
        " where d.action = 'audit.head_sent' order by d.seq desc limit 1)"
    ).fetchone()
    if row is None:
        return None
    return ChainHead(seq=int(row[0]), hash=bytes(row[1]))


def chain_head(conn: Conn) -> ChainHead | None:
    """The church's latest entry (``None``: no entries yet). P11 reads it when it renders
    every officer email and the weekly ``AUDIT_DIGEST`` (decision 17, review F8), so a copy
    of the head is kept outside the database at least weekly."""
    row = conn.execute("select seq, hash from audit_log order by seq desc limit 1").fetchone()
    if row is None:
        return None
    return ChainHead(seq=int(row[0]), hash=bytes(row[1]))
