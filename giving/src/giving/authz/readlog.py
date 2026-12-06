# SPDX-License-Identifier: AGPL-3.0-or-later
"""Audit entries that must survive the caller's transaction (decision 15; review F4, F14).

A read that shows something (a giver's name, deposit lines, the log, an export, totals) is
logged **in its own transaction, committed before the data is read**, so nothing the caller
does afterwards (an error while rendering, a dropped connection, a rollback) can remove the
record of what was shown. A refusal is logged the same way, so probing leaves a trace even
though the caller's transaction is rolled back by the error.

The entry goes through the ordinary writer (``append_audit``), in a ``tenant_tx`` of its own
on a second connection from the pool. If the caller's transaction already holds the church's
audit lock (it wrote an audit entry earlier and has not committed), the second transaction
would wait for it forever; it waits at most ``LOCK_WAIT`` and then refuses (``Conflict``)
without showing anything. **I1 must therefore run a showing read before writing any audit
entry in the same transaction** (or in a transaction of its own), and size the pool for two
connections per such request.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime
from typing import TYPE_CHECKING, Final

from psycopg import errors

from giving.contracts.audit import AuditFunction, JsonValue, SubjectRef
from giving.contracts.authz import AUDITED, Action, Decision, Principal, Resource
from giving.contracts.reasons import REASON_NOTE_REQUIRED
from giving.core.errors import Conflict, InvalidInput
from giving.core.ids import TenantId
from giving.db import tenant_tx

if TYPE_CHECKING:
    from giving.contracts.vault import KeyVault
    from giving.db.pool import Conn, Pool

LOCK_WAIT: Final = "5s"
ACCESS_DENIED: Final = "access.denied"
"""The action of every refusal entry (``contracts.audit.AUDIT_ACTIONS``)."""
_SET_LOCK_WAIT: Final = f"set local lock_timeout = '{LOCK_WAIT}'"


def church_of(conn: Conn) -> TenantId:
    """The church whose ``tenant_tx`` ``conn`` is: the one ``tenants`` row it can see."""
    rows = conn.execute("select id from tenants").fetchall()
    if len(rows) != 1:
        raise InvalidInput("this runs only inside one church's transaction")
    return TenantId(rows[0][0])


class CommittedLog:
    """Writes one audit entry in its own committed transaction (module docstring)."""

    def __init__(self, *, pool: Pool, audit: AuditFunction, vault: KeyVault) -> None:
        self._pool = pool
        self._audit = audit
        self._vault = vault

    def write(
        self,
        tenant_id: TenantId,
        *,
        actor: Principal,
        action: Action,
        subject: SubjectRef,
        data: Mapping[str, JsonValue],
        at: datetime,
    ) -> int:
        """Append and commit the entry for the decided ``action``; return its ``seq``."""
        with self._committed(tenant_id) as conn:
            return self._audit(
                conn,
                actor=actor,
                action=action.value,
                subject=subject,
                data=data,
                occurred_at=at,
                vault=self._vault,
            )

    @contextmanager
    def _committed(self, tenant_id: TenantId) -> Iterator[Conn]:
        """A ``tenant_tx`` of its own that waits at most ``LOCK_WAIT`` for the church's audit
        lock (module docstring)."""
        try:
            with tenant_tx(self._pool, tenant_id) as conn:
                conn.execute(_SET_LOCK_WAIT)
                yield conn
        except errors.LockNotAvailable as exc:
            raise Conflict(
                "a read that is logged first cannot run after this transaction wrote to the log"
            ) from exc

    def refused(
        self,
        tenant_id: TenantId,
        principal: Principal,
        action: Action,
        resource: Resource,
        decision: Decision,
        *,
        at: datetime,
    ) -> None:
        """Log that ``decide`` refused ``action`` on ``resource`` (a resource of
        ``tenant_id``; review F14): only for audited actions (the registry names no others),
        and only when the principal belongs to this church (an outsider's entry has no
        church of its own here to go in)."""
        if decision.deny_reason is None or action not in AUDITED:
            return
        if principal.tenant_id != tenant_id:
            return
        ref = resource.ref or str(tenant_id)
        if (
            principal.reason_code in REASON_NOTE_REQUIRED
            and not (principal.reason_note or "").strip()
        ):
            # A reason that needs words and came without them is no reason: the attempt is
            # logged without it (the log never holds the code without its sealed words).
            principal = dataclasses.replace(principal, reason_code=None, reason_note=None)
        with self._committed(tenant_id) as conn:
            self._audit(
                conn,
                actor=principal,
                action=ACCESS_DENIED,
                subject=SubjectRef(kind=resource.kind.value, id=ref),
                data={"action": action.value, "deny_reason": decision.deny_reason.value},
                occurred_at=at,
                vault=self._vault,
            )
