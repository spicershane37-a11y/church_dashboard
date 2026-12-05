# SPDX-License-Identifier: AGPL-3.0-or-later
"""Strict shared stand-ins for audit, email and decide (DECISIONS-AFTER-REVIEW R6).

A stand-in that accepts anything (any audit action, any decision) is how the Phase 1 builds
passed their own tests and then broke against each other (reviews tenancy T1, providers
P04-3, vault-givers F1). These refuse exactly what the real ones refuse:

* ``StrictAudit`` enforces ``contracts.audit.AUDIT_ACTIONS`` (the one registry, decision 39),
  ``canonical_json``, the actor's church and an aware time, and records each entry so a test
  can assert on it. Use the real ``giving.audit.audit`` with a database wherever one is to hand;
  use this only where no database is.
* ``StrictOutbox`` is ``EnqueueEmail`` without a database: exactly the kind's parameters
  (``check_params``), a de-duplication key the database would accept (``dedupe_key_for``),
  an officers' alert only to ``OFFICERS``, an aware time; a repeat of a key queues nothing.
  Use the real ``notify.Outbox`` wherever a database is to hand.
* ``allowed_decision`` makes an allowing ``Decision`` the only way one can be made: minted and
  bound to a church, a principal, an action and a resource (decision 14). Tests that need a
  decision should prefer the real, pure ``giving.authz.decide``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime

from giving.contracts.audit import AUDIT_ACTIONS, JsonValue, SubjectRef, canonical_json
from giving.contracts.authz import (
    Action,
    Decision,
    Field,
    Principal,
    PrincipalKind,
    Resource,
    ResourceKind,
    mint_decision,
)
from giving.contracts.email import (
    Recipient,
    RecipientKind,
    TemplateKind,
    check_params,
    dedupe_key_for,
)
from giving.contracts.vault import KeyVault
from giving.core.errors import InvalidInput
from giving.core.ids import GiverId, OutboxEmailId, TenantId, new_uuid
from giving.db.pool import Conn


@dataclass(frozen=True, slots=True)
class AuditEntry:
    tenant_id: TenantId
    actor: Principal
    action: str
    subject: SubjectRef
    data: Mapping[str, JsonValue]
    occurred_at: datetime


@dataclass
class StrictAudit:
    """An ``AuditFunction`` that refuses what the real writer refuses and keeps the entries."""

    entries: list[AuditEntry] = field(default_factory=list)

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
        if actor.tenant_id is None:
            raise InvalidInput("an audit entry needs the church it belongs to")
        if occurred_at.tzinfo is None or occurred_at.utcoffset() is None:
            raise InvalidInput("occurred_at must be timezone-aware")
        spec = AUDIT_ACTIONS.get(action)
        if spec is None:
            raise InvalidInput("not an action the audit log knows")
        extra = set(data) - spec.keys
        if extra:
            raise InvalidInput(f"audit data keys not allowed for this action: {sorted(extra)}")
        canonical_json(data)
        self.entries.append(AuditEntry(actor.tenant_id, actor, action, subject, data, occurred_at))
        return len(self.entries)

    def actions(self) -> list[str]:
        return [entry.action for entry in self.entries]


@dataclass(frozen=True, slots=True)
class QueuedEmail:
    kind: TemplateKind
    recipient: Recipient
    params: Mapping[str, JsonValue]
    key: str


@dataclass
class StrictOutbox:
    """``contracts.email.EnqueueEmail`` as its docstring says (module docstring)."""

    queued: list[QueuedEmail] = field(default_factory=list)

    def __call__(
        self,
        conn: Conn,
        *,
        kind: TemplateKind,
        recipient: Recipient,
        params: Mapping[str, JsonValue],
        vault: KeyVault,
        at: datetime,
        send_after: datetime | None = None,
    ) -> OutboxEmailId | None:
        check_params(kind, params)
        key = dedupe_key_for(kind, params)
        if kind is TemplateKind.OFFICER_ALERT and recipient.kind is not RecipientKind.OFFICERS:
            raise InvalidInput("an officers' alert goes to the officers")
        if at.tzinfo is None or (send_after is not None and send_after.tzinfo is None):
            raise InvalidInput("times are aware")
        if any(q.key == key for q in self.queued):
            return None
        self.queued.append(QueuedEmail(kind, recipient, dict(params), key))
        return OutboxEmailId(new_uuid())

    def alerts(self) -> list[tuple[str, str]]:
        return [
            (str(q.params["alert"]), str(q.params["subject_id"]))
            for q in self.queued
            if q.kind is TemplateKind.OFFICER_ALERT
        ]


def system_principal(tenant_id: TenantId, label: str = "tests") -> Principal:
    return Principal(kind=PrincipalKind.SYSTEM, tenant_id=tenant_id, label=label)


def allowed_decision(
    action: Action = Action.SEND_MESSAGE,
    *,
    tenant_id: TenantId | None = None,
    owner_giver_id: GiverId | None = None,
    kind: ResourceKind = ResourceKind.GIVER_RECORD,
    redact: frozenset[Field] = frozenset(),
    must_audit: bool = False,
    principal: Principal | None = None,
    resource: Resource | None = None,
) -> Decision:
    """An allowing decision bound to ``resource`` (by default a giver record in ``tenant_id``,
    a fresh church if none) for ``principal`` (by default a system principal there)."""
    church = (
        resource.tenant_id
        if resource is not None
        else tenant_id
        if tenant_id is not None
        else TenantId(new_uuid())
    )
    bound = resource or Resource(
        kind,
        church,
        owner_giver_id=owner_giver_id,
        ref=None if owner_giver_id is None else str(owner_giver_id),
    )
    who = principal or system_principal(church)
    return mint_decision(who, action, bound, redact=redact, must_audit=must_audit)
