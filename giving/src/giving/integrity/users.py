# SPDX-License-Identifier: AGPL-3.0-or-later
"""The MACs of a user's status and of the church's contact address, written where the
program (or a database function it just called) set them (fix-integrity item 2)."""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID

from giving.integrity import rows

if TYPE_CHECKING:
    from datetime import datetime

    from giving.contracts.vault import KeyVault
    from giving.core.ids import TenantId
    from giving.db.pool import Conn


def seal_user_status(
    conn: Conn, tenant_id: TenantId, user_id: UUID, status: str, *, vault: KeyVault, at: datetime
) -> None:
    """Write the MAC of the status the program just gave this user."""
    bound = rows.user(user_id, status=status)
    conn.execute(
        "update users set row_mac = %s where tenant_id = %s and id = %s",
        (rows.mac(conn, tenant_id, bound, vault=vault, at=at), tenant_id, user_id),
    )


def seal_contact(
    conn: Conn,
    tenant_id: TenantId,
    address: str | None,
    *,
    set_by_change: UUID | None,
    vault: KeyVault,
    at: datetime,
) -> None:
    """Write the MAC of the contact address the program just set (at the church's making,
    the first time an officer gives one, or when a contact change takes effect), and the
    change that set it."""
    bound = rows.contact(tenant_id, address=address, set_by_change=set_by_change)
    conn.execute(
        "update tenant_settings set contact_change = %s, contact_mac = %s where tenant_id = %s",
        (set_by_change, rows.mac(conn, tenant_id, bound, vault=vault, at=at), tenant_id),
    )
