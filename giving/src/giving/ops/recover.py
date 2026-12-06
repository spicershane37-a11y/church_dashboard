# SPDX-License-Identifier: AGPL-3.0-or-later
"""``giving recover-integrity``: the way out for a church whose records no longer match its
signed manifest (CONFIRM-3 Y9; ``fix-integrity-2.md``).

While a church's manifest does not match its rows (``integrity.manifest``), every change of
the church is held and the officers and contact address are alerted. Most of the time the
right answer is to find out who changed the database, and put the rows back from a backup.
When that cannot be done, the operator, **with the master keys**, accepts the rows as they
stand, in two runs:

1. **request**: recorded (``operator.access``) and stored under a MAC; every officer and the
   contact address, as the rows name them **and** as the last signed manifest names them, are
   told at once (``INTEGRITY_RECOVERY_REQUESTED``), so whoever was taken out of the rows is
   told too;
2. **finish**, at least 72 hours later by both the program's and the database's clock: every
   open change is cancelled (one revived or re-opened by hand never takes effect: proposed
   again, it is announced again and waits its full time), the rows as they stand are signed
   as the church's next manifest, recorded, and everyone is told (``INTEGRITY_RECOVERED``).

What it trusts: the rows as they stand when it finishes, after 72 hours in which every
officer and the contact address could object. It is the operator's decision; nothing else
signs rows the program did not write.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Final

from giving.audit.macs import sealing_database_entries
from giving.contracts.audit import SubjectRef
from giving.contracts.authz import Principal, PrincipalKind
from giving.contracts.email import AlertCode, Recipient, RecipientKind, TemplateKind
from giving.core.clock import local_date
from giving.core.errors import Conflict
from giving.db.tx import tenant_tx
from giving.integrity import manifest, rows
from giving.vault.integrity import RowPurpose

if TYPE_CHECKING:
    from giving.core.ids import TenantId
    from giving.db.pool import Conn
    from giving.ops.compose import Services

WAIT: Final = timedelta(hours=72)
"""How long everyone has, after they were told, before the rows are accepted."""

_READ: Final = "select requested_at, row_mac from integrity_recoveries"
_OPEN: Final = "select id from church_changes where status in ('pending', 'approved')"
_DROP: Final = "select church_change_drop(%s, %s, %s)"


def _bound(tenant_id: TenantId, requested_at: datetime) -> rows.Bound:
    return rows.Bound(RowPurpose.RECOVERY, "integrity_recoveries", tenant_id, (requested_at,))


@dataclass(frozen=True, slots=True)
class Recovery:
    """What one run did: ``requested`` (told everyone; may finish at ``ready_at``) or
    ``finished`` (open changes cancelled; the manifest's new fingerprint)."""

    step: str
    ready_at: datetime | None = None
    cancelled: int = 0
    fingerprint: str | None = None


def recover_integrity(s: Services, tenant_id: TenantId) -> Recovery:
    """One run (module docstring)."""
    at = s.clock.now()
    with tenant_tx(s.pool, tenant_id) as conn:
        found = conn.execute(_READ).fetchone()
        if found is None or not rows.checks(
            conn, tenant_id, _bound(tenant_id, found[0]), found[1], vault=s.vault
        ):
            return _request(s, conn, tenant_id, at, replace=found is not None)
        ((db_now,),) = conn.execute("select db_now()").fetchall()
        ready = found[0] + WAIT
        if min(at, db_now) < ready:
            raise Conflict(
                f"everyone was told at {found[0].isoformat()}: this can finish from"
                f" {ready.isoformat()}"
            )
        return _finish(s, conn, tenant_id, at)


def _request(
    s: Services, conn: Conn, tenant_id: TenantId, at: datetime, *, replace: bool
) -> Recovery:
    if replace:  # a request whose MAC does not check is no request: start again
        conn.execute("delete from integrity_recoveries")
    ((db_now,),) = conn.execute("select db_now()").fetchall()
    requested = max(at, db_now)  # the later clock: the wait is never shortened
    conn.execute(
        "insert into integrity_recoveries (tenant_id, requested_at, row_mac) values (%s, %s, %s)",
        (tenant_id, requested,
         rows.mac(conn, tenant_id, _bound(tenant_id, requested), vault=s.vault, at=at)),
    )  # fmt: skip
    _record(s, conn, tenant_id, "requested", at)
    _tell(s, conn, AlertCode.INTEGRITY_RECOVERY_REQUESTED, at)
    return Recovery("requested", ready_at=requested + WAIT)


def _finish(s: Services, conn: Conn, tenant_id: TenantId, at: datetime) -> Recovery:
    cancelled = 0
    for (change_id,) in conn.execute(_OPEN).fetchall():
        with sealing_database_entries(conn, tenant_id, vault=s.vault, at=at):
            conn.execute(_DROP, (change_id, "integrity", at))
        cancelled += 1
    conn.execute("delete from integrity_recoveries")
    _record(s, conn, tenant_id, "finished", at)
    _tell(s, conn, AlertCode.INTEGRITY_RECOVERED, at)
    signed = manifest.accept(conn, tenant_id, vault=s.vault, at=at)
    return Recovery("finished", cancelled=cancelled, fingerprint=signed)


def _record(s: Services, conn: Conn, tenant_id: TenantId, step: str, at: datetime) -> None:
    s.audit(
        conn,
        actor=Principal(kind=PrincipalKind.OPERATOR, tenant_id=tenant_id, label="operator"),
        action="operator.access",
        subject=SubjectRef(kind="church", id=str(tenant_id)),
        data={"command": f"recover_integrity_{step}"},
        occurred_at=at,
        vault=s.vault,
    )


def _tell(s: Services, conn: Conn, code: AlertCode, at: datetime) -> None:
    zone = s.tenancy.get_settings(conn).time_zone
    s.outbox(
        conn,
        kind=TemplateKind.OFFICER_ALERT,
        recipient=Recipient(RecipientKind.OFFICERS_AND_CONTACT),
        params={
            "alert": code.value,
            "subject_id": str(uuid.uuid4()),
            "day": local_date(at, zone).isoformat(),
        },
        vault=s.vault,
        at=at,
    )
