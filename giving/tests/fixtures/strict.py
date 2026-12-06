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
* ``StrictStuck`` is ``contracts.stuck.StuckItemsApi`` without a database, with the real
  writer's rules (``giving.db.stuck``): an error code is a code, a subject fits the column,
  times are aware; counted, set aside at ``SET_ASIDE_AFTER_TRIES``, set aside at once,
  resolved, and asked about again by ``due_again``. Use the real ``stuck_items`` wherever a
  database is to hand (follow-ups note, item 6).
* ``allowed_decision`` makes an allowing ``Decision`` the only way one can be made: minted and
  bound to a church, a principal, an action and a resource (decision 14). Tests that need a
  decision should prefer the real, pure ``giving.authz.decide``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final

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
from giving.contracts.stuck import SET_ASIDE_AFTER_TRIES, StuckKind, StuckState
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
        if kind is TemplateKind.OFFICER_ALERT and recipient.kind not in {
            RecipientKind.OFFICERS,
            RecipientKind.OFFICERS_AND_CONTACT,  # hardening fix A
        }:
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

    def of(self, kind: TemplateKind) -> list[QueuedEmail]:
        return [q for q in self.queued if q.kind is kind]


_STUCK_CODE: Final = re.compile(r"^[a-z][a-z0-9_.]{0,99}$")  # giving.db.stuck, the column
_STUCK_SUBJECT: Final = re.compile(r"^[A-Za-z0-9_.:-]{1,200}$")  # stuck_items.subject_id


@dataclass
class StrictStuck:
    """``contracts.stuck.StuckItemsApi`` as ``giving.db.stuck`` behaves (module docstring).
    ``items`` maps ``(kind, subject)`` to ``tries``, ``status``, ``code`` and
    ``last_failed_at``, for a test to read."""

    items: dict[tuple[StuckKind, str], dict[str, Any]] = field(default_factory=dict)

    @staticmethod
    def _check(kind: StuckKind, subject_id: str, at: datetime, code: str | None = None) -> None:
        if not isinstance(kind, StuckKind):
            raise InvalidInput("a stuck item has one of the known kinds")
        if not _STUCK_SUBJECT.match(subject_id):
            raise InvalidInput("a stuck item's subject is an id")
        if code is not None and not _STUCK_CODE.match(code):
            raise InvalidInput("an error code is lower-case words, never a message")
        if at.tzinfo is None or at.utcoffset() is None:
            raise InvalidInput("times are aware")

    def record_failure(
        self, conn: object, *, kind: StuckKind, subject_id: str, error_code: str, at: datetime
    ) -> StuckState:
        self._check(kind, subject_id, at, error_code)
        item = self.items.get((kind, subject_id))
        if item is None or item["status"] == "resolved":
            item = {"tries": 0, "status": "failing"}
            self.items[(kind, subject_id)] = item
        item["tries"] += 1
        item["code"] = error_code
        item["last_failed_at"] = at
        if item["status"] == "failing" and item["tries"] >= SET_ASIDE_AFTER_TRIES:
            item["status"] = "set_aside"
            return StuckState(tries=item["tries"], set_aside=True, newly_set_aside=True)
        return StuckState(
            tries=item["tries"], set_aside=item["status"] == "set_aside", newly_set_aside=False
        )

    def is_set_aside(self, conn: object, *, kind: StuckKind, subject_id: str) -> bool:
        item = self.items.get((kind, subject_id))
        return item is not None and item["status"] == "set_aside"

    def resolve(self, conn: object, *, kind: StuckKind, subject_id: str, at: datetime) -> None:
        self._check(kind, subject_id, at)
        item = self.items.get((kind, subject_id))
        if item is not None:
            item["status"] = "resolved"

    def set_aside_now(
        self, conn: object, *, kind: StuckKind, subject_id: str, error_code: str, at: datetime
    ) -> bool:
        self._check(kind, subject_id, at, error_code)
        item = self.items.get((kind, subject_id))
        newly = item is None or item["status"] != "set_aside"
        tries = 0 if item is None or item["status"] == "resolved" else item["tries"]
        last = at if item is None else max(at, item.get("last_failed_at", at))
        self.items[(kind, subject_id)] = {
            "tries": tries + 1,
            "status": "set_aside",
            "code": error_code,
            "last_failed_at": last,
        }
        return newly

    def set_aside_items(self, conn: object) -> list[Any]:
        return []

    def due_again(
        self, conn: object, *, kind: StuckKind, retried_code: str, retried_before: datetime
    ) -> list[str]:
        self._check(kind, "due_again", retried_before, retried_code)
        return [
            subject
            for (found, subject), item in self.items.items()
            if found is kind
            and item["status"] == "set_aside"
            and (item["code"] != retried_code or item["last_failed_at"] <= retried_before)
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
