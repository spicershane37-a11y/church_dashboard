# SPDX-License-Identifier: AGPL-3.0-or-later
"""Who must be told of a change, re-derived from rows the program wrote (fix-integrity item 3).

Nothing here trusts a row because it is there. ``officers_now`` counts only role rows and
user rows whose MACs check: every user holding the officer role in effect who is not
disabled, whatever their status otherwise (an officer whose authenticator was reset, or who
was invited again, is still told: CONFIRM-2 X3), and every officer removed, disabled or reset
by a change that took effect in the last 30 days (that change's proposal and its taking
effect both check). ``contact_now`` is the contact address only if its MAC checks and names
the newest contact change that took effect (with its MACs). ``required`` is the union of
those and of who was bound into the change's proposal when it was made. A row that fails its
check raises ``Hostile``: the caller refuses to act and alerts.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Final
from uuid import UUID

from giving.integrity import manifest, rows
from giving.integrity.changes import ChangeRow, all_changes, trust

if TYPE_CHECKING:
    from giving.contracts.vault import KeyVault
    from giving.core.ids import TenantId
    from giving.db.pool import Conn

RECENT: Final = timedelta(days=30)
"""How long an officer removed, disabled or reset by a change is still told of changes."""

CONTACT: Final = "contact"
CONTACT_THEN: Final = "contactp"
"""The recipient keys of the contact address now and, when it differs, the address bound into
the proposal (the last part of an alert's key and a stop link's ``recipient``)."""

_OFFICER_ROWS: Final = (
    "select r.user_id, r.granted_at, r.granted_by, r.effective_at, r.row_mac, u.status,"
    " u.row_mac from user_roles r join users u on u.tenant_id = r.tenant_id and u.id = r.user_id"
    " where r.role = 'officer' and r.effective_at <= db_now() order by r.user_id"
)
_CONTACT: Final = (
    "select profile ->> 'contact_email', contact_change, contact_mac from tenant_settings"
)
_NOW: Final = "select db_now()"
_REMOVALS: Final = frozenset({"officer_removal", "officer_reset"})


class Hostile(Exception):  # noqa: N818 - "raise Hostile" reads as a sentence
    """A row a security decision depends on failed its MAC."""

    def __init__(self, bound: rows.Bound) -> None:
        super().__init__(bound.ref)
        self.bound = bound


@dataclass(frozen=True, slots=True)
class Told:
    """Who must be told: officers by id, contact addresses by recipient key."""

    officers: frozenset[UUID]
    contacts: tuple[tuple[str, str], ...]


def _check(
    conn: Conn,
    tenant_id: TenantId,
    bound: rows.Bound,
    stored: bytes | memoryview | None,
    vault: KeyVault,
) -> None:
    if not rows.checks(conn, tenant_id, bound, stored, vault=vault):
        raise Hostile(bound)


def trusted_changes(
    conn: Conn, tenant_id: TenantId, *, vault: KeyVault, strict: bool = True
) -> list[ChangeRow]:
    """Every change whose proposal (and each step it claims) checks; a change that claims a
    step that does not check raises ``Hostile`` (``strict``) or is left out. A proposal that
    does not check is skipped here (it is no change); the job sets it aside
    (``tenancy.changes``).

    Who an alert goes to uses ``strict=False``: a row someone damaged must never stop the
    alerts (that would let anyone with the database login silence the contact address by
    damaging an unrelated change); the job and the sweep still find and report it."""
    found = []
    for row in all_changes(conn):
        checked = trust(conn, tenant_id, row, vault=vault)
        if not checked.proposed or (not checked.whole and not strict):
            continue
        if not checked.whole:
            from giving.integrity.changes import applied, approval

            raise Hostile(approval(row) if checked.approved is False else applied(row))
        found.append(row)
    return found


def officers_now(
    conn: Conn, tenant_id: TenantId, *, vault: KeyVault, changes: list[ChangeRow]
) -> frozenset[UUID]:
    """Every officer who must be told of a change now (module docstring); ``changes``: the
    trusted changes (``trusted_changes``)."""
    ((now,),) = conn.execute(_NOW).fetchall()
    officers: set[UUID] = set()
    for user_id, granted_at, granted_by, effective_at, role_mac, status, user_mac in conn.execute(
        _OFFICER_ROWS
    ).fetchall():
        _check(conn, tenant_id, rows.role(user_id, "officer", granted_at=granted_at,
                                          granted_by=granted_by, effective_at=effective_at),
               role_mac, vault)  # fmt: skip
        _check(conn, tenant_id, rows.user(user_id, status=str(status)), user_mac, vault)
        if status != "disabled":
            officers.add(user_id)
    for change in changes:
        if (
            change.kind in _REMOVALS
            and change.status == "applied"
            and change.applied_at is not None
            and change.applied_at >= now - RECENT
            and change.subject_user is not None
        ):
            officers.add(change.subject_user)
    return frozenset(officers)


def contact_now(
    conn: Conn, tenant_id: TenantId, *, vault: KeyVault, changes: list[ChangeRow] | None = None
) -> str | None:
    """The church's contact address, if its MAC checks and names the newest contact change
    that took effect (``None``: the church has none, and that too is what the program
    wrote). Without ``changes``, the changes whose every step checks (``trusted_changes``,
    not strict)."""
    ((address, set_by, stored),) = conn.execute(_CONTACT).fetchall()
    bound = rows.contact(tenant_id, address=address, set_by_change=set_by)
    _check(conn, tenant_id, bound, stored, vault)
    if changes is None:
        changes = trusted_changes(conn, tenant_id, vault=vault, strict=False)
    applied = [c for c in changes if c.kind == "contact_email" and c.status == "applied"]
    newest = max(applied, key=lambda c: (c.applied_at, c.seq)).id if applied else None
    if newest != set_by:
        raise Hostile(bound)
    return None if address is None else str(address)


def _signed(conn: Conn, tenant_id: TenantId, vault: KeyVault) -> None:
    """The rows hold exactly what the church's manifest signed (fix-integrity-2 item 5;
    CONFIRM-3 Y2 to Y4): no officer's role deleted, no earlier status or contact change put
    back, no change lapsed or revived by hand. ``Hostile`` otherwise."""
    try:
        manifest.verify(conn, tenant_id, vault=vault)
    except manifest.Broken as broken:
        raise Hostile(broken.bound) from broken


def snapshot(conn: Conn, tenant_id: TenantId, *, vault: KeyVault) -> str:
    """Who must be told of a change proposed now, as bound into its proposal."""
    _signed(conn, tenant_id, vault)
    changes = trusted_changes(conn, tenant_id, vault=vault)
    return rows.recipients_json(
        officers_now(conn, tenant_id, vault=vault, changes=changes),
        contact_now(conn, tenant_id, vault=vault, changes=changes),
    )


def required(conn: Conn, tenant_id: TenantId, change: ChangeRow, *, vault: KeyVault) -> Told:
    """Who must be told of ``change``: as it stood when proposed and as it stands now."""
    _signed(conn, tenant_id, vault)
    changes = trusted_changes(conn, tenant_id, vault=vault)
    then_officers, then_contact = change.told_then
    officers = then_officers | officers_now(conn, tenant_id, vault=vault, changes=changes)
    contact = contact_now(conn, tenant_id, vault=vault, changes=changes)
    contacts = [] if contact is None else [(CONTACT, contact)]
    if then_contact is not None and then_contact != contact:
        contacts.append((CONTACT_THEN if contact is not None else CONTACT, then_contact))
    return Told(frozenset(officers), tuple(contacts))
