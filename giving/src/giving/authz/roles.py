# SPDX-License-Identifier: AGPL-3.0-or-later
"""Granting and removing church roles: ``contracts.authz.RolesApi`` (P10 is the only writer
of ``user_roles``).

The caller has already had ``decide`` allow ``MANAGE_USERS`` for ``by`` (``authz.guard``
does both). On top of that, this refuses:

* the ``giver`` role (never stored in ``user_roles``);
* ``steward`` granted by the person themselves, or by anyone who is not a church user
  (decision D34: another officer must; the database refuses it too);
* granting a role already held (``Conflict``), removing one not held (``NotFound``), a user
  of another church or none (``NotFound``), or a disabled user (``Conflict``);
* removing the church's last officer, which would leave nobody able to run its giving or
  grant roles again (``Conflict``).

Every grant and removal is written to the church's audit log in the same transaction
(``role.granted`` / ``role.removed``, subject the user, data the role).
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from giving.contracts.audit import AuditFunction
from giving.contracts.authz import (
    CHURCH_ROLES,
    STEWARD_GRANT_DELAY,
    Principal,
    PrincipalKind,
    Role,
)
from giving.core.errors import Conflict, InvalidInput, NotFound, PermissionDenied
from giving.core.ids import TenantId, UserId

if TYPE_CHECKING:
    from giving.contracts.vault import KeyVault
    from giving.db.pool import Conn

_USER_STATUS = "select status from users where id = %s"
_HOLDS = "select 1 from user_roles where user_id = %s and role = %s"
_OFFICERS = "select count(*) from user_roles where role = 'officer'"
# One role change per church at a time, until the transaction ends: two officers removing
# each other at once cannot both pass the "not the last officer" check, and two grants of
# the same role cannot race to a duplicate-key error. (giving_app has no UPDATE on
# user_roles, so SELECT ... FOR UPDATE is not available.) The key's text is distinct from
# every name in contracts.scheduler.LockName.
_LOCK = "select pg_advisory_xact_lock(hashtextextended(%s, 0))"
LOCK_NAME = "giving.user_roles"
# Migration 0002 (decision 16): user_roles is written only by these database functions,
# which write the role.granted / role.removed / role.grant_cancelled entry themselves.
_GRANT = "select role_grant(%s, %s, %s, %s, %s, %s, %s)"
_REMOVE = "select role_remove(%s, %s, %s, %s, %s)"
# FIX-PHASE(authz-audit): count only rows effective at the caller's time (decision 16).
_ROLES_OF = "select role from user_roles where user_id = %s"


def _church_of(by: Principal) -> TenantId:
    if by.kind not in {PrincipalKind.USER, PrincipalKind.OPERATOR} or by.tenant_id is None:
        raise PermissionDenied("only a church user or the operator changes roles")
    return by.tenant_id


def _lock(conn: Conn, tenant_id: TenantId) -> None:
    conn.execute(_LOCK, (f"{LOCK_NAME}:{tenant_id}",))


def _check_user(conn: Conn, user_id: UserId) -> None:
    row = conn.execute(_USER_STATUS, (user_id,)).fetchone()
    if row is None:
        raise NotFound("no such user")
    if row[0] == "disabled":
        raise Conflict("the user is disabled")


def _check_role(role: Role) -> None:
    if role not in CHURCH_ROLES:
        raise InvalidInput("the giver role is never granted")


# FIX-PHASE(authz-audit): roles_of(conn, user_id, *, at) and pending_grants (RolesApi, decision
#   16).
class Roles:
    """``RolesApi``. ``audit`` and ``vault`` are the audit writer and key vault the entries
    are written with."""

    def __init__(self, *, audit: AuditFunction, vault: KeyVault) -> None:
        self._audit = audit
        self._vault = vault

    def roles_of(self, conn: Conn, user_id: UserId) -> frozenset[Role]:
        """The roles a user holds now (``AuthApi.principal_for`` reads them each request)."""
        rows = conn.execute(_ROLES_OF, (user_id,)).fetchall()
        return frozenset(Role(r[0]) for r in rows)

    def grant_role(
        self, conn: Conn, user_id: UserId, role: Role, *, by: Principal, at: datetime
    ) -> None:
        tenant_id = _church_of(by)
        _check_role(role)
        if role is Role.STEWARD and (by.user_id is None or by.user_id == user_id):
            raise PermissionDenied("another officer must make someone a steward")
        _lock(conn, tenant_id)
        _check_user(conn, user_id)
        if conn.execute(_HOLDS, (user_id, role.value)).fetchone() is not None:
            raise Conflict("the user already holds that role")
        # FIX-PHASE(authz-audit): alert every officer on a steward grant, list and cancel
        # pending grants (decision 16).
        effective = at + STEWARD_GRANT_DELAY if role is Role.STEWARD else at
        conn.execute(
            _GRANT,
            (user_id, role.value, by.user_id, by.kind.value, by.actor_id, effective, at),
        )

    def remove_role(
        self, conn: Conn, user_id: UserId, role: Role, *, by: Principal, at: datetime
    ) -> None:
        tenant_id = _church_of(by)
        _check_role(role)
        _lock(conn, tenant_id)
        if conn.execute(_HOLDS, (user_id, role.value)).fetchone() is None:
            raise NotFound("the user does not hold that role")
        if role is Role.OFFICER:
            [(officers,)] = conn.execute(_OFFICERS).fetchall()
            if officers <= 1:
                raise Conflict("a church always keeps at least one officer")
        conn.execute(_REMOVE, (user_id, role.value, by.kind.value, by.actor_id, at))
