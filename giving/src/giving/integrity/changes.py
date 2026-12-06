# SPDX-License-Identifier: AGPL-3.0-or-later
"""A change (``church_changes``) and the MAC of each of its steps (fix-integrity item 2).

A change comes into being only through the program acting for a signed-in, stepped-up
officer: right after the database function makes the row, in the same transaction, the
program writes the proposal's MAC (``seal_proposal``), binding what it changes, how it is
decided, the officer and their session, the time, and who had to be told then. An approval
gets its own MAC (``seal_approval``: who, in which session, when), and so does taking effect
(``seal_applied``). A row the database login writes, or changes, has no MAC that checks:
it is no proposal, no approval and nothing that took effect (``trust``). The MACs are
written through ``church_change_seal`` (migration 0013), once each.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any, Final
from uuid import UUID

from giving.integrity import rows

if TYPE_CHECKING:
    from giving.contracts.vault import KeyVault
    from giving.core.ids import TenantId
    from giving.db.pool import Conn

_COLUMNS: Final = (
    "id, kind, mode, status, proposed_by, proposed_session, proposed_at, account_id,"
    " account_ref, from_account_id, payload ->> 'contact_email', subject_user, removal,"
    " expires_at, recipients, proposal_mac, approved_by, approved_session, approved_at,"
    " approval_mac, applied_at, applied_mac, cancelled_at, cancelled_by, seq, stopped_by,"
    " override_from"
)
_ONE: Final = "select " + _COLUMNS + " from church_changes where id = %s"  # noqa: S608
_ALL: Final = "select " + _COLUMNS + " from church_changes order by proposed_at, seq"  # noqa: S608
_SEAL: Final = "select church_change_seal(%s, %s, %s, %s, %s)"


@dataclass(frozen=True, slots=True)
class ChangeRow:
    """One ``church_changes`` row with every column a MAC binds."""

    id: UUID
    kind: str
    mode: str
    status: str
    proposed_by: UUID | None
    proposed_session: UUID | None
    proposed_at: datetime
    account_id: UUID | None
    account_ref: str | None
    from_account_id: UUID | None
    contact_email: str | None
    subject_user: UUID | None
    removal: str | None
    expires_at: datetime
    recipients: str | None
    proposal_mac: bytes | None
    approved_by: UUID | None
    approved_session: UUID | None
    approved_at: datetime | None
    approval_mac: bytes | None
    applied_at: datetime | None
    applied_mac: bytes | None
    cancelled_at: datetime | None
    cancelled_by: UUID | None
    seq: int
    stopped_by: str | None = None
    override_from: datetime | None = None

    @property
    def told_then(self) -> tuple[frozenset[UUID], str | None]:
        """The officers and the contact address bound into the proposal (who had to be told
        when it was proposed)."""
        found = json.loads(self.recipients or '{"contact": null, "officers": []}')
        return frozenset(UUID(o) for o in found["officers"]), found["contact"]


def _bytes(value: Any) -> bytes | None:
    return None if value is None else bytes(value)


def _row(found: tuple[Any, ...]) -> ChangeRow:
    values = list(found)
    for i in (15, 19, 21):
        values[i] = _bytes(values[i])
    values[24] = int(values[24])
    return ChangeRow(*values)


def read_change(conn: Conn, change_id: UUID) -> ChangeRow | None:
    row = conn.execute(_ONE, (change_id,)).fetchone()
    return None if row is None else _row(row)


def all_changes(conn: Conn) -> list[ChangeRow]:
    return [_row(r) for r in conn.execute(_ALL)]


def proposal(row: ChangeRow) -> rows.Bound:
    return rows.change_proposed(
        row.id, kind=row.kind, mode=row.mode, proposed_by=row.proposed_by,
        proposed_session=row.proposed_session, proposed_at=row.proposed_at,
        account_id=row.account_id, account_ref=row.account_ref,
        from_account_id=row.from_account_id, contact_email=row.contact_email,
        subject_user=row.subject_user, removal=row.removal, expires_at=row.expires_at,
        recipients=row.recipients or "",
    )  # fmt: skip


def approval(row: ChangeRow) -> rows.Bound:
    return rows.change_approved(
        row.id, approved_by=row.approved_by or UUID(int=0),
        approved_session=row.approved_session, approved_at=row.approved_at or row.proposed_at,
    )  # fmt: skip


def applied(row: ChangeRow) -> rows.Bound:
    return rows.change_applied(row.id, kind=row.kind, applied_at=row.applied_at or row.proposed_at)


def seal_proposal(
    conn: Conn,
    tenant_id: TenantId,
    change_id: UUID,
    *,
    session: UUID | None,
    recipients: str,
    vault: KeyVault,
    at: datetime,
) -> None:
    """Write the proposal's MAC, with the session it was made in and who had to be told."""
    row = read_change(conn, change_id)
    assert row is not None  # noqa: S101 - the caller just made it, in this transaction
    sealed = replace(row, proposed_session=session, recipients=recipients)
    mac = rows.mac(conn, tenant_id, proposal(sealed), vault=vault, at=at)
    conn.execute(_SEAL, (change_id, "proposed", session, recipients, mac))


def seal_approval(
    conn: Conn,
    tenant_id: TenantId,
    change_id: UUID,
    *,
    session: UUID | None,
    vault: KeyVault,
    at: datetime,
) -> None:
    """Write the approval's MAC, with the session it was given in."""
    row = read_change(conn, change_id)
    assert row is not None  # noqa: S101 - the caller just approved it, in this transaction
    sealed = replace(row, approved_session=session)
    mac = rows.mac(conn, tenant_id, approval(sealed), vault=vault, at=at)
    conn.execute(_SEAL, (change_id, "approved", session, None, mac))


def seal_applied(
    conn: Conn, tenant_id: TenantId, change_id: UUID, *, vault: KeyVault, at: datetime
) -> None:
    """Write the MAC of a change that just took effect."""
    row = read_change(conn, change_id)
    assert row is not None  # noqa: S101 - the caller just applied it, in this transaction
    mac = rows.mac(conn, tenant_id, applied(row), vault=vault, at=at)
    conn.execute(_SEAL, (change_id, "applied", None, None, mac))


@dataclass(frozen=True, slots=True)
class Trust:
    """Which of a change's steps carry a MAC that checks. ``approved`` and ``applied`` are
    ``None`` when the row does not claim that step."""

    proposed: bool
    approved: bool | None
    applied: bool | None

    @property
    def whole(self) -> bool:
        """Every step the row claims checks."""
        return self.proposed and self.approved is not False and self.applied is not False


def trust(conn: Conn, tenant_id: TenantId, row: ChangeRow, *, vault: KeyVault) -> Trust:
    def ok(bound: rows.Bound, stored: bytes | None) -> bool:
        return rows.checks(conn, tenant_id, bound, stored, vault=vault)

    return Trust(
        proposed=ok(proposal(row), row.proposal_mac),
        approved=None if row.approved_by is None else ok(approval(row), row.approval_mac),
        applied=None if row.applied_at is None else ok(applied(row), row.applied_mac),
    )
