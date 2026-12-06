# SPDX-License-Identifier: AGPL-3.0-or-later
"""A protected row that fails its check is hostile (fix-integrity item 2).

The caller refuses it (a session that is no session, a role that is no role, a proposal that
is no proposal, a delivery that proves nothing) and calls ``hostile``: the row is recorded
once in ``integrity_events`` (by its table and key, ids only, never a value) and every
officer and the contact address are alerted (``AlertCode.INTEGRITY_FAILED``), through
the caller's ``alert``, which must not depend on the row that failed. The daily sweep
(``giving.integrity.sweep``) checks every protected row again, so a row nobody used is
still found and alerted.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING, Final

from giving.db.tx import tx_state
from giving.integrity import rows

if TYPE_CHECKING:
    from giving.contracts.vault import KeyVault
    from giving.core.ids import TenantId
    from giving.db.pool import Conn

log = logging.getLogger(__name__)

Alert = Callable[["Conn", str], None]
"""Queue the integrity alert with this subject id (the event's id)."""

_EARLIER: Final = "select id, purpose, seen_at, row_mac from integrity_events where ref = %s"
_INSERT: Final = (
    "insert into integrity_events (tenant_id, id, ref, purpose, seen_at, row_mac)"
    " values (%s, %s, %s, %s, %s, %s) on conflict (tenant_id, ref) do nothing returning id"
)


def hostile(
    conn: Conn,
    tenant_id: TenantId,
    bound: rows.Bound,
    *,
    vault: KeyVault,
    at: datetime,
    alert: Alert,
) -> bool:
    """Record ``bound``'s row as failing its check and alert, the first time only. Returns
    whether this was the first time."""
    event_id = uuid.uuid4()
    ref = bound.ref
    earlier = conn.execute(_EARLIER, (ref,)).fetchone()
    if earlier is not None:
        # Recorded before: alerted then only if that row is one the program wrote, for this
        # same purpose (CONFIRM-3 Y7: a row the program's login put there first, or one of
        # another purpose, silences nothing).
        old_id, old_purpose, seen_at, old_mac = earlier
        if old_purpose == bound.purpose.value and rows.checks(
            conn, tenant_id,
            rows.set_aside(old_id, ref=ref, purpose=str(old_purpose), seen_at=seen_at),
            old_mac, vault=vault,
        ):  # fmt: skip
            return False
        told: set[str] = tx_state(conn).setdefault("integrity_told", set())
        if ref in told:
            return False  # alerted in this transaction already
        told.add(ref)
        log.warning("integrity: a %s row failed its check (recorded before)", bound.purpose.value)
        alert(conn, str(event_id))
        return True
    stored = rows.mac(
        conn, tenant_id, rows.set_aside(event_id, ref=ref, purpose=bound.purpose.value,
                                        seen_at=at), vault=vault, at=at,
    )  # fmt: skip
    made = conn.execute(
        _INSERT, (tenant_id, event_id, ref, bound.purpose.value, at, stored)
    ).fetchone()
    if made is None:  # pragma: no cover - another transaction recorded it since the look-up
        return False
    log.warning("integrity: a %s row failed its check (event %s)", bound.purpose.value, event_id)
    alert(conn, str(event_id))
    return True
