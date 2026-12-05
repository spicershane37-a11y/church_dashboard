# SPDX-License-Identifier: AGPL-3.0-or-later
"""``decide`` and the audit entry it asks for, in one call, and the flows built on it.

``require`` is how package and web code should ask: it decides, turns a denial into the
right error, and when the decision says ``must_audit`` writes the entry in the caller's
transaction before anything is returned (``contracts.authz.Decision``). A caller cannot
forget the entry, and a failure later in the transaction removes it together with the
change, so the log never says something happened that did not.

The flows take ``tenant_id``: the church whose ``tenant_tx`` ``conn`` is, as the address
named it (I1), never the principal's own idea of its church; ``decide`` then refuses a
principal of another church before anything is read or written.

Errors: another church's or another giver's record is ``NotFound`` (so its existence is not
revealed); every other denial is ``PermissionDenied`` whose message is the
``DenyReason`` code (the screen turns the code into words).

The steward's flow (PLAN 5.3: "Must type a reason. Every look is logged."):

1. the steward picks a reason code and, for ``other``, types their own words:
   ``with_reason(principal, code, note)``;
2. ``look_up_giver`` asks ``decide`` (steward role, reason, fresh authenticator code),
   writes the entry (the code in plain, the words sealed), then opens the giver's identity
   through ``GiversApi.read_identity`` with the allowing decision.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from datetime import datetime
from typing import TYPE_CHECKING

from giving.audit.export import export_lines
from giving.audit.log import AuditEntry, entry_for, read_rows
from giving.audit.verify import chain_head
from giving.authz.decide import decide
from giving.authz.totals import ProtectedTotals, TotalsNode, protect_totals
from giving.contracts.audit import AuditFunction, JsonValue, SubjectRef
from giving.contracts.authz import (
    Action,
    ChurchPolicy,
    Decision,
    DenyReason,
    Field,
    Principal,
    Resource,
    ResourceKind,
)
from giving.contracts.reasons import AccessReason
from giving.core.errors import NotFound, PermissionDenied
from giving.core.ids import GiverId, TenantId

if TYPE_CHECKING:
    from giving.contracts.givers import GiverIdentity, GiversApi
    from giving.contracts.vault import KeyVault
    from giving.db.pool import Conn

_HIDDEN_AS_NOT_FOUND = frozenset({DenyReason.WRONG_CHURCH, DenyReason.NOT_OWNER})


def with_reason(principal: Principal, code: AccessReason, note: str | None = None) -> Principal:
    """The same principal, now giving ``code`` (and their own words) as the reason for what
    they are about to do. Words are kept only in the principal (hidden from ``repr``) and
    sealed when the audit entry is written."""
    return dataclasses.replace(principal, reason_code=code, reason_note=note)


def raise_for(decision: Decision) -> None:
    """Raise the error for a denial; return quietly for an allowing decision."""
    if decision.deny_reason is None:
        return
    if decision.deny_reason in _HIDDEN_AS_NOT_FOUND:
        raise NotFound("not found")
    raise PermissionDenied(decision.deny_reason.value)


def require(
    conn: Conn,
    principal: Principal,
    action: Action,
    resource: Resource,
    policy: ChurchPolicy,
    *,
    audit: AuditFunction,
    vault: KeyVault,
    at: datetime,
    subject: SubjectRef | None = None,
    data: Mapping[str, JsonValue] | None = None,
) -> Decision:
    """Decide, raise on a denial, and write the audit entry an allowed decision asks for.
    ``subject`` defaults to the resource (its ``ref``, or the church). Returns the decision,
    whose ``redact`` the caller must honour."""
    decision = decide(principal, action, resource, policy)
    raise_for(decision)
    if decision.must_audit:
        audit(
            conn,
            actor=principal,
            action=action.value,
            subject=subject
            or SubjectRef(kind=resource.kind.value, id=resource.ref or str(resource.tenant_id)),
            data=data or {},
            occurred_at=at,
            vault=vault,
        )
    return decision


def look_up_giver(
    conn: Conn,
    principal: Principal,
    giver_id: GiverId,
    policy: ChurchPolicy,
    *,
    tenant_id: TenantId,
    givers: GiversApi,
    audit: AuditFunction,
    vault: KeyVault,
    at: datetime,
) -> GiverIdentity:
    """The steward opens one giver's name and email (module docstring). Refused unless the
    decision shows identity; the entry is written before the identity is opened."""
    resource = Resource(
        kind=ResourceKind.GIVER_RECORD,
        tenant_id=tenant_id,
        owner_giver_id=giver_id,
        ref=str(giver_id),
    )
    decision = decide(principal, Action.LOOK_UP_GIVER, resource, policy)
    raise_for(decision)
    if decision.redact & {Field.GIVER_NAME, Field.GIVER_EMAIL}:
        raise PermissionDenied(DenyReason.NOT_PERMITTED.value)
    shown: list[JsonValue] = [Field.GIVER_NAME.value, Field.GIVER_EMAIL.value]
    require(
        conn,
        principal,
        Action.LOOK_UP_GIVER,
        resource,
        policy,
        audit=audit,
        vault=vault,
        at=at,
        subject=SubjectRef(kind="giver", id=str(giver_id)),
        data={"shown_fields": shown},
    )
    return givers.read_identity(conn, giver_id, decision=decision, vault=vault)


def view_totals(
    conn: Conn,
    principal: Principal,
    root: TotalsNode,
    policy: ChurchPolicy,
    *,
    tenant_id: TenantId,
    audit: AuditFunction,
    vault: KeyVault,
    at: datetime,
    data: Mapping[str, JsonValue] | None = None,
) -> ProtectedTotals:
    """A table of totals as ``principal`` may see it: allowed by ``decide`` for
    ``view_totals``, small groups and anything that would let one be subtracted out hidden
    (``authz.totals``), at the church's threshold."""
    resource = Resource(kind=ResourceKind.TOTALS, tenant_id=tenant_id, group_size=root.giver_count)
    require(
        conn,
        principal,
        Action.VIEW_TOTALS,
        resource,
        policy,
        audit=audit,
        vault=vault,
        at=at,
        data=data,
    )
    return protect_totals(root, threshold=policy.small_group_threshold)


def view_audit_log(
    conn: Conn,
    principal: Principal,
    policy: ChurchPolicy,
    *,
    tenant_id: TenantId,
    audit: AuditFunction,
    vault: KeyVault,
    at: datetime,
    after_seq: int = 0,
    limit: int = 50,
) -> list[AuditEntry]:
    """One page of the church's log for its screen, redacted for the viewer. The viewing is
    itself logged (``view_audit_log`` is audited) before the page is read."""
    resource = Resource(kind=ResourceKind.AUDIT_LOG, tenant_id=tenant_id, ref=str(tenant_id))
    rows_after = {"after_seq": after_seq, "limit": limit}
    decision = require(
        conn,
        principal,
        Action.VIEW_AUDIT_LOG,
        resource,
        policy,
        audit=audit,
        vault=vault,
        at=at,
        data=rows_after,
    )
    return [entry_for(row, decision) for row in read_rows(conn, after_seq=after_seq, limit=limit)]


def export_audit_log(
    conn: Conn,
    principal: Principal,
    policy: ChurchPolicy,
    *,
    tenant_id: TenantId,
    audit: AuditFunction,
    vault: KeyVault,
    at: datetime,
) -> list[str]:
    """The church's whole log as export lines (``audit.export``), for someone ``decide``
    allows ``export_audit_log`` (reason and fresh code required). The export's own entry is
    written first, so the download includes the record of itself."""
    resource = Resource(kind=ResourceKind.AUDIT_LOG, tenant_id=tenant_id, ref=str(tenant_id))
    head = chain_head(conn)
    data: dict[str, JsonValue] = {
        "head_seq": None if head is None else head.seq,
        "head_hash": None if head is None else head.hash.hex(),
    }
    require(
        conn,
        principal,
        Action.EXPORT_AUDIT_LOG,
        resource,
        policy,
        audit=audit,
        vault=vault,
        at=at,
        data=data,
    )
    return list(export_lines(conn, tenant_id=tenant_id))
