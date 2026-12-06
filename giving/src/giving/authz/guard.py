# SPDX-License-Identifier: AGPL-3.0-or-later
"""``decide`` and the audit entry it asks for, in one call, and the flows built on it.

``Guard`` is built once with the pool, the audit writer, the key vault and P02's
``GiversApi``. Every method takes ``conn``, the ``tenant_tx`` of the church the address
named (I1); the church is read from ``conn`` itself, never from the principal, and ``decide``
then refuses a principal of another church before anything is read or written.

Two kinds of entry:

* **a change** (``require``): the entry is written in the caller's transaction, so it
  commits or rolls back together with the change it records;
* **a read that shows something** (``look_up_giver``, ``view_audit_log``,
  ``export_audit_log``): the entry is written **in its own transaction and committed before
  anything is read** (decision 15; review F4), through ``authz.readlog``. A failure later in
  the caller's transaction cannot remove the record of what was shown, and an allowed
  look-up of a giver who does not exist still leaves its entry (review F14).

**Every refusal of an audited action is logged** the same way, committed, before the error
is raised (review F14, contract-gaps 52): an ``access.denied`` entry naming the principal,
the reason code if any, the thing asked for as its subject, and the refused action and the
deny reason as its data (``contracts.audit.AUDIT_ACTIONS``).

Errors: another church's or another giver's record is ``NotFound`` (so its existence is not
revealed); every other denial is ``PermissionDenied`` whose message is the
``DenyReason`` code (the screen turns the code into words).

The steward's flow (PLAN 5.3: "Must type a reason. Every look is logged."):

1. the steward picks a reason code and, for ``other``, types their own words:
   ``with_reason(principal, code, note)``;
2. ``look_up_giver`` asks ``decide`` (steward role, reason, fresh authenticator code),
   commits the entry (the code in plain, the words sealed), then opens the giver's identity
   through ``GiversApi.read_identity`` with the allowing decision, which is bound to that
   one giver (decision 14).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from datetime import datetime
from typing import TYPE_CHECKING, Final

from giving.audit.export import export_lines
from giving.audit.log import AuditEntry, entry_for, read_rows
from giving.audit.verify import chain_head
from giving.authz.decide import decide
from giving.authz.readlog import CommittedLog, church_of
from giving.contracts.audit import AuditFunction, JsonValue, SubjectRef
from giving.contracts.authz import (
    Action,
    ChurchPolicy,
    Decision,
    DenyReason,
    Effect,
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
    from giving.db.pool import Conn, Pool

_HIDDEN_AS_NOT_FOUND: Final = frozenset({DenyReason.WRONG_CHURCH, DenyReason.NOT_OWNER})
_IDENTITY: Final = frozenset({Field.GIVER_NAME, Field.GIVER_EMAIL})

EXPORT_TABLES: Final[tuple[str, ...]] = ("church", "funds", "totals", "deposits")
"""The files every holder of ``export_church_data`` gets: no giver, no one person's gift."""
EXPORT_NAMED_TABLES: Final[tuple[str, ...]] = ("gifts", "givers")
"""The files only the steward's export adds (decision 19): gift by gift, with names."""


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


class Guard:
    """The guarded flows (module docstring)."""

    def __init__(
        self, *, pool: Pool, audit: AuditFunction, vault: KeyVault, givers: GiversApi
    ) -> None:
        self._audit = audit
        self._vault = vault
        self._givers = givers
        self._log = CommittedLog(pool=pool, audit=audit, vault=vault)

    def _decide(
        self,
        tenant_id: TenantId,
        principal: Principal,
        action: Action,
        resource: Resource,
        policy: ChurchPolicy,
        *,
        at: datetime,
    ) -> Decision:
        """``decide``; a refusal is logged (committed) and raised."""
        decision = decide(principal, action, resource, policy)
        if decision.effect is Effect.DENY:
            self._log.refused(tenant_id, principal, action, resource, decision, at=at)
            raise_for(decision)
        return decision

    def require(
        self,
        conn: Conn,
        principal: Principal,
        action: Action,
        resource_kind: ResourceKind,
        policy: ChurchPolicy,
        *,
        at: datetime,
        ref: str | None = None,
        owner_giver_id: GiverId | None = None,
        subject: SubjectRef | None = None,
        data: Mapping[str, JsonValue] | None = None,
    ) -> Decision:
        """Decide a **change** on a resource of ``conn``'s church, raise on a denial (logged),
        and write the entry an allowed decision asks for in the caller's transaction.
        ``subject`` defaults to the resource (its ``ref``, or the church). Returns the
        decision, whose ``redact`` the caller must honour."""
        tenant_id = church_of(conn)
        resource = Resource(
            kind=resource_kind, tenant_id=tenant_id, owner_giver_id=owner_giver_id, ref=ref
        )
        decision = self._decide(tenant_id, principal, action, resource, policy, at=at)
        if decision.must_audit:
            self._audit(
                conn,
                actor=principal,
                action=action.value,
                subject=subject or SubjectRef(kind=resource_kind.value, id=ref or str(tenant_id)),
                data=data or {},
                occurred_at=at,
                vault=self._vault,
            )
        return decision

    def check(
        self,
        conn: Conn,
        principal: Principal,
        action: Action,
        resource_kind: ResourceKind,
        policy: ChurchPolicy,
        *,
        at: datetime,
        ref: str | None = None,
    ) -> Decision:
        """Decide only: a refusal is logged (committed) and raised; an allowed decision is
        returned and **nothing is written**, for a caller that writes its own entry later in
        the transaction with the outcome (``scheduler.settle``)."""
        tenant_id = church_of(conn)
        resource = Resource(kind=resource_kind, tenant_id=tenant_id, ref=ref)
        return self._decide(tenant_id, principal, action, resource, policy, at=at)

    def look_up_giver(
        self,
        conn: Conn,
        principal: Principal,
        giver_id: GiverId,
        policy: ChurchPolicy,
        *,
        at: datetime,
    ) -> GiverIdentity:
        """The steward opens one giver's name and email (module docstring). Refused unless
        the decision shows identity; the entry is committed before the identity is opened."""
        tenant_id = church_of(conn)
        resource = Resource(
            kind=ResourceKind.GIVER_RECORD,
            tenant_id=tenant_id,
            owner_giver_id=giver_id,
            ref=str(giver_id),
        )
        decision = self._decide(tenant_id, principal, Action.LOOK_UP_GIVER, resource, policy, at=at)
        if decision.redact & _IDENTITY:
            refusal = Decision(effect=Effect.DENY, deny_reason=DenyReason.NOT_PERMITTED)
            self._log.refused(tenant_id, principal, Action.LOOK_UP_GIVER, resource, refusal, at=at)
            raise_for(refusal)
        shown: list[JsonValue] = [Field.GIVER_NAME.value, Field.GIVER_EMAIL.value]
        self._log.write(
            tenant_id,
            actor=principal,
            action=Action.LOOK_UP_GIVER,
            subject=SubjectRef(kind="giver", id=str(giver_id)),
            data={"shown_fields": shown},
            at=at,
        )
        return self._givers.read_identity(conn, giver_id, decision=decision, vault=self._vault)

    def view_audit_log(
        self,
        conn: Conn,
        principal: Principal,
        policy: ChurchPolicy,
        *,
        at: datetime,
        after_seq: int = 0,
        limit: int = 50,
    ) -> list[AuditEntry]:
        """One page of the church's log for its screen, redacted for the viewer. The viewing
        is itself logged and committed before the page is read."""
        tenant_id = church_of(conn)
        resource = Resource(kind=ResourceKind.AUDIT_LOG, tenant_id=tenant_id, ref=str(tenant_id))
        decision = self._decide(
            tenant_id, principal, Action.VIEW_AUDIT_LOG, resource, policy, at=at
        )
        self._log.write(
            tenant_id,
            actor=principal,
            action=Action.VIEW_AUDIT_LOG,
            subject=SubjectRef(kind="audit_log", id=str(tenant_id)),
            data={"after_seq": after_seq, "limit": limit},
            at=at,
        )
        rows = read_rows(conn, after_seq=after_seq, limit=limit)
        return [entry_for(row, decision) for row in rows]

    def resend_statement(
        self,
        conn: Conn,
        principal: Principal,
        *,
        statement_id: str,
        giver_id: GiverId,
        policy: ChurchPolicy,
        at: datetime,
        data: Mapping[str, JsonValue],
    ) -> int:
        """The steward asks for another copy of one giver's statement (``RESEND_STATEMENT``:
        reason and fresh code). Decided on that statement of that giver; a refusal is logged;
        the entry is written in the caller's transaction, with the email it keys (a change,
        like ``require``). Returns the entry's ``seq`` for ``StatementsApi.resend_statement``."""
        tenant_id = church_of(conn)
        resource = Resource(
            kind=ResourceKind.STATEMENT,
            tenant_id=tenant_id,
            owner_giver_id=giver_id,
            ref=statement_id,
        )
        self._decide(tenant_id, principal, Action.RESEND_STATEMENT, resource, policy, at=at)
        return self._audit(
            conn,
            actor=principal,
            action=Action.RESEND_STATEMENT.value,
            subject=SubjectRef(kind="statement", id=statement_id),
            data=data,
            occurred_at=at,
            vault=self._vault,
        )

    def view_alerts(
        self, conn: Conn, principal: Principal, policy: ChurchPolicy, *, at: datetime, limit: int
    ) -> Decision:
        """Decide ``view_alerts`` for the church's list of past alerts and log the viewing,
        committed, before anything is read; the returned decision is what
        ``notify.alerts.officer_alerts`` checks."""
        tenant_id = church_of(conn)
        resource = Resource(kind=ResourceKind.ALERTS, tenant_id=tenant_id, ref=str(tenant_id))
        decision = self._decide(tenant_id, principal, Action.VIEW_ALERTS, resource, policy, at=at)
        self._log.write(
            tenant_id,
            actor=principal,
            action=Action.VIEW_ALERTS,
            subject=SubjectRef(kind="alerts", id=str(tenant_id)),
            data={"limit": limit},
            at=at,
        )
        return decision

    def export_church_data(
        self, conn: Conn, principal: Principal, policy: ChurchPolicy, *, at: datetime
    ) -> Decision:
        """Decide ``export_church_data`` (reason and fresh code) and log it, committed,
        before anything is read (decision 15). The entry says which files the download holds
        and whether names are in it: only when the decision withholds nothing, which only the
        steward's can (decision 19). Every other holder gets totals-level files only."""
        tenant_id = church_of(conn)
        resource = Resource(
            kind=ResourceKind.CHURCH_EXPORT, tenant_id=tenant_id, ref=str(tenant_id)
        )
        decision = self._decide(
            tenant_id, principal, Action.EXPORT_CHURCH_DATA, resource, policy, at=at
        )
        named = not decision.redact & (_IDENTITY | {Field.INDIVIDUAL_AMOUNT})
        tables: list[JsonValue] = list(EXPORT_TABLES + (EXPORT_NAMED_TABLES if named else ()))
        self._log.write(
            tenant_id,
            actor=principal,
            action=Action.EXPORT_CHURCH_DATA,
            subject=SubjectRef(kind="church_export", id=str(tenant_id)),
            data={"tables": tables, "names_included": named},
            at=at,
        )
        return decision

    def export_identities(
        self,
        conn: Conn,
        principal: Principal,
        giver_ids: list[GiverId],
        policy: ChurchPolicy,
    ) -> dict[GiverId, GiverIdentity | None]:
        """Each giver's name and email for the steward's export, each opened under its own
        decision (``EXPORT_CHURCH_DATA`` on that giver's record), which ``read_identity``
        checks (decision 14). ``None`` for a giver whose name and email were erased. Called
        only after ``export_church_data`` logged the export; a decision that withholds the
        name (anyone but the steward) is refused by ``read_identity`` (``PermissionDenied``)."""
        tenant_id = church_of(conn)
        found: dict[GiverId, GiverIdentity | None] = {}
        for giver_id in giver_ids:
            resource = Resource(
                kind=ResourceKind.GIVER_RECORD,
                tenant_id=tenant_id,
                owner_giver_id=giver_id,
                ref=str(giver_id),
            )
            decision = decide(principal, Action.EXPORT_CHURCH_DATA, resource, policy)
            try:
                found[giver_id] = self._givers.read_identity(
                    conn, giver_id, decision=decision, vault=self._vault
                )
            except NotFound:
                found[giver_id] = None
        return found

    def export_audit_log(
        self, conn: Conn, principal: Principal, policy: ChurchPolicy, *, at: datetime
    ) -> list[str]:
        """The church's whole log as export lines (``audit.export``), for someone ``decide``
        allows ``export_audit_log`` (reason and fresh code required). The export's own entry
        is committed first, so the download includes the record of itself; the entry names
        the head before it."""
        tenant_id = church_of(conn)
        resource = Resource(kind=ResourceKind.AUDIT_LOG, tenant_id=tenant_id, ref=str(tenant_id))
        self._decide(tenant_id, principal, Action.EXPORT_AUDIT_LOG, resource, policy, at=at)
        head = chain_head(conn)
        self._log.write(
            tenant_id,
            actor=principal,
            action=Action.EXPORT_AUDIT_LOG,
            subject=SubjectRef(kind="audit_log", id=str(tenant_id)),
            data={
                "head_seq": None if head is None else head.seq,
                "head_hash": None if head is None else head.hash.hex(),
            },
            at=at,
        )
        return list(export_lines(conn, tenant_id=tenant_id))
