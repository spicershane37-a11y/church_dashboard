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

from collections.abc import Mapping
from datetime import datetime
from typing import TYPE_CHECKING

from giving.contracts.audit import AuditFunction, JsonValue, SubjectRef
from giving.contracts.authz import CHURCH_ROLES, Principal, PrincipalKind, Role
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
_GRANT = (
    "insert into user_roles (tenant_id, user_id, role, granted_at, granted_by)"
    " values (%s, %s, %s, %s, %s)"
)
_REMOVE = "delete from user_roles where user_id = %s and role = %s"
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


class Roles:
    """``RolesApi``. ``audit`` and ``vault`` are the audit writer and key vault the entries
    are written with."""

    def __init__(self, *, audit: AuditFunction, vault: KeyVault) -> None:
        self._audit = audit
        self._vault = vault

    def _log(
        self, conn: Conn, by: Principal, action: str, user_id: UserId, role: Role, at: datetime
    ) -> None:
        data: Mapping[str, JsonValue] = {"role": role.value}
        self._audit(
            conn,
            actor=by,
            action=action,
            subject=SubjectRef(kind="user", id=str(user_id)),
            data=data,
            occurred_at=at,
            vault=self._vault,
        )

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
        conn.execute(_GRANT, (tenant_id, user_id, role.value, at, by.user_id))
        self._log(conn, by, "role.granted", user_id, role, at)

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
        conn.execute(_REMOVE, (user_id, role.value))
        self._log(conn, by, "role.removed", user_id, role, at)
