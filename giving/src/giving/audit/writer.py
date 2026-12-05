# SPDX-License-Identifier: AGPL-3.0-or-later
"""The audit writer: ``audit(conn, actor=..., action=..., ...) -> seq``
(``contracts.audit.AuditFunction``, ENGINEERING-STANDARDS S14, decision D27).

It appends one entry to the actor's church's chain inside the caller's transaction, so the
entry and the change it records commit or roll back together. The database computes
``seq``, ``prev_hash`` and ``hash`` under a per-church lock; the writer then recomputes the
hash from what it wrote and refuses (rolling the caller back) if the two disagree, so a
changed trigger cannot quietly write a chain the verifier would later reject.

What it refuses, before anything reaches the database:

* an actor with no church (the entry has to go in some church's log);
* an action not in ``audit.actions.ACTION_DATA_KEYS``, or a ``data`` key the action does
  not list; ``data`` that ``canonical_json`` refuses (free text, names, emails, floats);
* an action ``decide`` only allows with a reason (``REASON_REQUIRED``) logged without one;
  the reason ``other`` without the person's own words.

The person's own words (``actor.reason_note``) are sealed under the church's key with
``SealPurpose.AUDIT_REASON_NOTE`` and stored as ``reason_sealed``; they never appear in
plain text, in the database, in an error or in a log line.
"""

from __future__ import annotations

import importlib
from collections.abc import Mapping
from datetime import datetime
from typing import TYPE_CHECKING, Final, cast

from giving.audit.actions import ACTION_DATA_KEYS
from giving.contracts.audit import (
    JsonValue,
    SubjectRef,
    audit_hash,
    audit_payload,
    canonical_json,
    format_instant,
)
from giving.contracts.authz import REASON_REQUIRED, Principal
from giving.contracts.reasons import REASON_NOTE_REQUIRED
from giving.contracts.vault import SealFunction, SealPurpose
from giving.core.errors import DatabaseError, InvalidInput
from giving.core.ids import TenantId

if TYPE_CHECKING:
    from giving.contracts.vault import KeyVault
    from giving.db.pool import Conn

_REASON_REQUIRED_NAMES: Final = frozenset(a.value for a in REASON_REQUIRED)

_INSERT = (
    # Migration 0002: the program may only append through append_audit(), which takes the
    # church from the transaction, refuses a backdated entry and stamps recorded_at
    # (decision 17). The church is still checked below against the actor's.
    "select seq, prev_hash, hash from append_audit(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
)


class AuditChainError(DatabaseError):
    """The database wrote an entry whose hash is not the one the contract defines."""


def vault_seal() -> SealFunction:
    """P02's ``giving.vault.seal``, looked up when a note must be sealed.

    CONTRACT GAP: ``AuditFunction`` receives the ``KeyVault`` but sealing needs P02's
    ``seal`` (which finds the church's current data key); the contract names no way to pass
    it. P10 may call it (``package-contracts.md``), so it is looked up by name here, only
    when there is a note to seal. ``AuditWriter(seal=...)`` takes it directly instead.
    """
    module = importlib.import_module("giving.vault")
    found = getattr(module, "seal", None)
    if found is None:
        raise InvalidInput("the key vault package does not provide seal() yet")
    return cast("SealFunction", found)


def _check(
    actor: Principal, action: str, data: Mapping[str, JsonValue], occurred_at: datetime
) -> tuple[TenantId, str]:
    if actor.tenant_id is None:
        raise InvalidInput("an audit entry needs the church it belongs to")
    format_instant(occurred_at)  # refuses a time without a zone before the database guesses
    allowed = ACTION_DATA_KEYS.get(action)
    if allowed is None:
        raise InvalidInput("not an action the audit log knows")
    extra = set(data) - allowed
    if extra:
        raise InvalidInput(f"audit data keys not allowed for this action: {sorted(extra)}")
    if action in _REASON_REQUIRED_NAMES and actor.reason_code is None:
        raise InvalidInput("this action is logged only with the reason for it")
    if actor.reason_code in REASON_NOTE_REQUIRED and not (actor.reason_note or "").strip():
        raise InvalidInput("this reason needs the person's own words")
    return actor.tenant_id, canonical_json(data)


class AuditWriter:
    """``audit.audit``, with the sealing function given (``seal=None``: P02's, looked up
    when needed)."""

    def __init__(self, seal: SealFunction | None = None) -> None:
        self._seal = seal

    def __call__(
        self,
        conn: Conn,
        *,
        actor: Principal,
        action: str,
        subject: SubjectRef,
        data: Mapping[str, JsonValue],
        occurred_at: datetime,
        vault: KeyVault,
    ) -> int:
        tenant_id, data_json = _check(actor, action, data, occurred_at)
        sealed: bytes | None = None
        if actor.reason_note is not None:
            seal = self._seal or vault_seal()
            sealed = seal(
                actor.reason_note.encode("utf-8"),
                tenant_id=tenant_id,
                purpose=SealPurpose.AUDIT_REASON_NOTE,
                vault=vault,
                conn=conn,
            ).encode()
        reason_code = None if actor.reason_code is None else actor.reason_code.value
        [(seq, prev_hash, digest)] = conn.execute(
            _INSERT,
            (
                tenant_id,
                occurred_at,
                actor.kind.value,
                actor.actor_id,
                action,
                subject.kind,
                subject.id,
                reason_code,
                sealed,
                data_json,
            ),
        ).fetchall()
        prev_hash, digest = bytes(prev_hash), bytes(digest)
        payload = audit_payload(
            tenant_id=tenant_id,
            seq=seq,
            occurred_at=occurred_at,
            actor_kind=actor.kind.value,
            actor_id=actor.actor_id,
            action=action,
            subject_kind=subject.kind,
            subject_id=subject.id,
            reason_code=reason_code,
            reason_sealed=sealed,
            data_json=data_json,
        )
        if audit_hash(prev_hash, payload) != digest:
            raise AuditChainError("the database's audit hash is not the contract's")
        return int(seq)


audit = AuditWriter()
"""``giving.audit.audit``: the writer every package calls (``contracts.audit.AuditFunction``)."""
