# SPDX-License-Identifier: AGPL-3.0-or-later
"""Granting and removing church roles: ``contracts.authz.RolesApi``.

The program's login cannot write ``user_roles``; every change goes through the database
functions ``role_grant`` and ``role_remove`` (migration 0002, decision 16), which write the
role row **and** its audit entry (``role.granted``, ``role.removed``,
``role.grant_cancelled``) in the same statement. They also refuse, whatever this code does, a
steward made by anyone but another active officer, a steward effective sooner than a day
after the grant, and removing the church's last active officer.

The caller has already had ``decide`` allow ``MANAGE_USERS`` for ``by``. On top of that,
this refuses first, with plain errors:

* the ``giver`` role (never stored in ``user_roles``);
* a role already held or granted (``Conflict``), removing one not held (``NotFound``), a user
  of another church or none (``NotFound``), or a disabled user (``Conflict``);
* removing an officer role already in effect (``PermissionDenied``; CONFIRM N2, migration
  0012): that is a change everyone is told of (``ChurchAdmin.remove_officer``, ``leave``),
  which also keeps the church's last active officer; a grant not yet in effect is cancelled
  here;
* a steward grant (decision D34, 16; review F5) unless ``by`` is a church user, not the
  grantee, and an **effective, active officer** at ``at``; and unless the grantee appears
  nowhere in the chain of who made ``by`` an officer (the sock-puppet check: an officer who
  makes a second account an officer cannot have that account make them steward).

**A steward grant takes effect ``STEWARD_GRANT_DELAY`` (24 hours) later**, and in the same
transaction an ``officer_alert`` (``AlertCode.STEWARD_GRANTED``) is queued to **every**
active officer. Any officer may cancel it before then with ``remove_role``
(``role.grant_cancelled``); ``pending_grants`` lists what can still be cancelled. A
``Roles`` built without ``enqueue_email`` refuses steward grants rather than make one
silently.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, cast

from psycopg import errors as pg

from giving.audit.macs import sealing_database_entries
from giving.contracts.authz import (
    CHURCH_ROLES,
    STEWARD_GRANT_DELAY,
    ChurchUserRoles,
    PendingGrant,
    Principal,
    PrincipalKind,
    Role,
)
from giving.contracts.email import AlertCode, Recipient, RecipientKind, TemplateKind
from giving.contracts.scheduler import ADVISORY_XACT_LOCK, LockName, lock_text
from giving.core.errors import ConfigError, Conflict, InvalidInput, NotFound, PermissionDenied
from giving.core.ids import TenantId, UserId
from giving.integrity import manifest
from giving.integrity import rows as integrity_rows

if TYPE_CHECKING:
    from giving.contracts.audit import AuditFunction
    from giving.contracts.email import EnqueueEmail
    from giving.contracts.vault import KeyVault
    from giving.db.pool import Conn

_USER_STATUS = "select status from users where id = %s"
_HOLDS = "select 1 from user_roles where user_id = %s and role = %s"
_EFFECTIVE_AT = "select effective_at from user_roles where user_id = %s and role = %s"
_ACTIVE_OFFICER = (
    "select 1 from user_roles r join users u on u.tenant_id = r.tenant_id and u.id = r.user_id"
    " where r.user_id = %s and r.role = 'officer' and r.effective_at <= %s"
    " and u.status = 'active'"
)
_OFFICER_MADE_BY = "select granted_by from user_roles where user_id = %s and role = 'officer'"
# Migration 0002 (decision 16): user_roles is written only by these database functions,
# which write the role.granted / role.removed / role.grant_cancelled entry themselves.
_GRANT = "select role_grant(%s, %s, %s, %s, %s, %s, %s)"
_GRANTED = (
    "select granted_at, granted_by, effective_at from user_roles where user_id = %s and role = %s"
)
_SEAL_ROLE = "select user_role_seal(%s, %s, %s)"
_REMOVE = "select role_remove(%s, %s, %s, %s, %s)"
_ROLES_OF = "select role from user_roles where user_id = %s and effective_at <= %s"
_CHURCH_USERS = "select id, status from users order by created_at, id"
_ALL_GRANTS = "select user_id, role, effective_at from user_roles order by role"
_PENDING = (
    "select user_id, role, granted_by, granted_at, effective_at from user_roles"
    " where effective_at > %s order by effective_at, user_id, role"
)


CONTACT_LABEL = "contact"
"""The label of the system principal that stands for the church's contact address when it
cancels, from the link it was emailed, an officer the operator is adding (fix A item 3)."""
_HAD_OFFICER = "select church_had_officer()"
_GRANT_REFUSED = "the database's role rules refused this grant"


def _had_officer(conn: Conn) -> bool:
    """Whether the church's record holds any officer grant (its first officer is made at
    once; every later one waits)."""
    ((had,),) = conn.execute(_HAD_OFFICER).fetchall()
    return bool(had)


def _church_of(by: Principal) -> TenantId:
    if by.kind not in {PrincipalKind.USER, PrincipalKind.OPERATOR} or by.tenant_id is None:
        raise PermissionDenied("only a church user or the operator changes roles")
    return by.tenant_id


def _check_user(conn: Conn, user_id: UserId) -> None:
    row = conn.execute(_USER_STATUS, (user_id,)).fetchone()
    if row is None:
        raise NotFound("no such user")
    if row[0] == "disabled":
        raise Conflict("the user is disabled")


def _check_role(role: Role) -> None:
    if role not in CHURCH_ROLES:
        raise InvalidInput("the giver role is never granted")


def _officer_chain_includes(conn: Conn, officer: UserId, grantee: UserId) -> bool:
    """Whether ``grantee`` made ``officer`` an officer, directly or through others."""
    seen: set[UserId] = set()
    current: UserId | None = officer
    while current is not None and current not in seen:
        seen.add(current)
        row = conn.execute(_OFFICER_MADE_BY, (current,)).fetchone()
        current = None if row is None or row[0] is None else UserId(row[0])
        if current == grantee:
            return True
    return False


class Roles:
    """``RolesApi`` (module docstring). ``enqueue_email`` (P11's ``Outbox``) sends the
    steward-grant alert; ``vault`` seals it. ``audit`` is kept for the wiring map: the
    database functions write every role entry themselves."""

    def __init__(
        self,
        *,
        audit: AuditFunction,
        vault: KeyVault,
        enqueue_email: EnqueueEmail | None = None,
    ) -> None:
        self._audit = audit
        self._vault = vault
        self._enqueue = enqueue_email

    def roles_of(self, conn: Conn, user_id: UserId, *, at: datetime) -> frozenset[Role]:
        """The roles ``user_id`` holds effectively at ``at``."""
        rows = conn.execute(_ROLES_OF, (user_id, at)).fetchall()
        return frozenset(Role(r[0]) for r in rows)

    def pending_grants(self, conn: Conn, *, at: datetime) -> list[PendingGrant]:
        """Grants made but not yet effective at ``at``, soonest first."""
        return [
            PendingGrant(
                user_id=UserId(user),
                role=Role(role),
                granted_by=None if by is None else UserId(by),
                granted_at=granted_at,
                effective_at=effective_at,
            )
            for user, role, by, granted_at, effective_at in conn.execute(_PENDING, (at,))
        ]

    def church_users(self, conn: Conn, *, at: datetime) -> list[ChurchUserRoles]:
        """Every church user, their roles at ``at`` and their grants still to come (ids
        only; ``contracts.authz.RolesApi``)."""
        grants: dict[object, list[tuple[Role, datetime]]] = {}
        for user, role, effective_at in conn.execute(_ALL_GRANTS).fetchall():
            grants.setdefault(user, []).append((Role(role), effective_at))
        found: list[ChurchUserRoles] = []
        for user, status in conn.execute(_CHURCH_USERS).fetchall():
            mine = grants.get(user, [])
            found.append(
                ChurchUserRoles(
                    user_id=UserId(user),
                    status=str(status),
                    roles=tuple(role for role, when in mine if when <= at),
                    pending=tuple((role, when) for role, when in mine if when > at),
                )
            )
        return found

    def grant_role(
        self, conn: Conn, user_id: UserId, role: Role, *, by: Principal, at: datetime
    ) -> None:
        tenant_id = _church_of(by)
        _check_role(role)
        steward, officer = role is Role.STEWARD, role is Role.OFFICER
        granter = by.user_id
        if steward and (granter is None or granter == user_id):
            raise PermissionDenied("another officer must make someone a steward")
        if steward and self._enqueue is None:
            raise ConfigError("a steward grant must alert every officer: no email outbox")
        conn.execute(ADVISORY_XACT_LOCK, (lock_text(LockName.USER_ROLES, tenant_id),))
        _check_user(conn, user_id)
        if conn.execute(_HOLDS, (user_id, role.value)).fetchone() is not None:
            raise Conflict("the user already holds that role")
        if steward and granter is not None:
            if conn.execute(_ACTIVE_OFFICER, (granter, at)).fetchone() is None:
                raise PermissionDenied("only an active officer makes someone a steward")
            if _officer_chain_includes(conn, granter, user_id):
                raise PermissionDenied("nobody who made you an officer can be made steward by you")
        alert = None
        effective: datetime | None = at
        if steward:
            effective, alert = at + STEWARD_GRANT_DELAY, AlertCode.STEWARD_GRANTED
        elif officer and _had_officer(conn):
            # CONFIRM-2 X5 (migration 0013): the database sets the start of an officer who
            # waits from its own clock; a start sent from the program's clock, read when the
            # request began, was always a moment too early on a real server.
            effective = None
            alert = (
                AlertCode.OFFICER_ADDED_BY_OPERATOR
                if by.kind is PrincipalKind.OPERATOR
                else AlertCode.OFFICER_GRANTED
            )
        if alert is not None and self._enqueue is None:
            raise ConfigError("an officer grant must alert: no email outbox")
        try:
            with (
                conn.transaction(),
                sealing_database_entries(conn, tenant_id, vault=self._vault, at=at),
            ):
                conn.execute(
                    _GRANT,
                    (user_id, role.value, granter, by.kind.value, by.actor_id, effective, at),
                )
                self._seal_role(conn, tenant_id, user_id, role, at)
        except pg.InsufficientPrivilege as exc:
            # Migration 0009 (hardening fix A): the database's own rules for officer and
            # steward grants (who may grant, the waits, the 7-day and 30-day rules).
            raise PermissionDenied(_GRANT_REFUSED) from exc
        if alert is not None:
            # A steward grant tells every officer (decision 16); an officer grant also tells
            # the church's contact address, outside the officers (fix A item 2).
            to = RecipientKind.OFFICERS if steward else RecipientKind.OFFICERS_AND_CONTACT
            cast("EnqueueEmail", self._enqueue)(  # refused above when it is None
                conn,
                kind=TemplateKind.OFFICER_ALERT,
                recipient=Recipient(kind=to),
                params={
                    "alert": alert.value,
                    "subject_id": str(user_id),
                    "day": at.date().isoformat(),
                },
                vault=self._vault,
                at=at,
            )

    def _seal_role(
        self, conn: Conn, tenant_id: TenantId, user_id: UserId, role: Role, at: datetime
    ) -> None:
        """The MAC of the role row the database function just wrote, as it wrote it, in the
        same transaction (fix-integrity item 2): a role row written any other way is no
        role (``AuthService.verified_roles``)."""
        ((granted_at, granted_by, effective_at),) = conn.execute(
            _GRANTED, (user_id, role.value)
        ).fetchall()
        bound = integrity_rows.role(
            user_id, role.value, granted_at=granted_at,
            granted_by=None if granted_by is None else UserId(granted_by),
            effective_at=effective_at,
        )  # fmt: skip
        conn.execute(
            _SEAL_ROLE,
            (user_id, role.value, integrity_rows.mac(conn, tenant_id, bound, vault=self._vault,
                                                     at=at)),
        )  # fmt: skip

    def remove_role(
        self, conn: Conn, user_id: UserId, role: Role, *, by: Principal, at: datetime
    ) -> None:
        contact = by.kind is PrincipalKind.SYSTEM and by.label == CONTACT_LABEL
        tenant_id = by.tenant_id if contact and by.tenant_id is not None else _church_of(by)
        _check_role(role)
        conn.execute(ADVISORY_XACT_LOCK, (lock_text(LockName.USER_ROLES, tenant_id),))
        row = conn.execute(_EFFECTIVE_AT, (user_id, role.value)).fetchone()
        if row is None:
            raise NotFound("the user does not hold that role")
        if contact and row[0] <= at:
            # The church's contact address cancels only a grant not yet in effect (the
            # operator's officer, from the link in its notice; fix A item 3).
            raise PermissionDenied("the contact address cancels only a grant not yet in effect")
        if role is Role.OFFICER and row[0] <= at:
            # CONFIRM N2 (migration 0012): an officer in effect leaves only through a change
            # everyone is told of (``ChurchAdmin.remove_officer``, ``leave``); the database
            # refuses this too.
            raise PermissionDenied("an officer leaves only through a change everyone is told of")
        try:  # the rows are what the church's manifest signed (fix-integrity-2 item 5)
            manifest.verify(conn, tenant_id, vault=self._vault)
        except manifest.Broken as exc:
            raise PermissionDenied("a record failed its check") from exc
        with sealing_database_entries(conn, tenant_id, vault=self._vault, at=at):
            conn.execute(_REMOVE, (user_id, role.value, by.kind.value, by.actor_id, at))
        manifest.touch(conn, tenant_id, f"roles/{user_id}/{role.value}", vault=self._vault, at=at)
