# SPDX-License-Identifier: AGPL-3.0-or-later
"""The read methods that replaced the web's own selects (join note item 7), on the real
stack (R6): each returns no sealed value, and the one that opens names (church users') does
so only for a decision that allows ``MANAGE_USERS`` in this very church."""

from __future__ import annotations

import pytest

from giving.authz import decide
from giving.contracts.authz import Action, Resource, ResourceKind, Role
from giving.core.errors import PermissionDenied
from giving.db import tenant_tx
from tests.fixtures.factories import user_name
from tests.fixtures.real_stack import RealStack, ready_church

pytestmark = pytest.mark.db


def test_church_user_names_open_only_for_a_decision_to_manage_this_churchs_users(
    real_stack: RealStack,
) -> None:
    church, other = ready_church(real_stack), ready_church(real_stack)
    officer = church.officer_principal()
    policy = real_stack.tenancy
    with tenant_tx(real_stack.pool, church.tenant_id) as conn:
        rules = policy.get_policy(conn)

        def decided(action: Action, kind: ResourceKind, tenant: object) -> object:
            return decide(officer, action, Resource(kind=kind, tenant_id=tenant), rules)  # type: ignore[arg-type]

        allowed = decided(Action.MANAGE_USERS, ResourceKind.USER, church.tenant_id)
        names = real_stack.auth.user_names(conn, decision=allowed, vault=real_stack.vault)  # type: ignore[arg-type]
        number = int(church.slug.rsplit("-", 1)[1])
        assert names == {church.officer: user_name(number)}  # a name, never the address
        for wrong in (
            decided(Action.VIEW_TOTALS, ResourceKind.TOTALS, church.tenant_id),  # another action
            decided(Action.MANAGE_USERS, ResourceKind.SETTINGS, church.tenant_id),  # another kind
        ):
            with pytest.raises(PermissionDenied):
                real_stack.auth.user_names(conn, decision=wrong, vault=real_stack.vault)  # type: ignore[arg-type]
    with tenant_tx(real_stack.pool, other.tenant_id) as conn, pytest.raises(PermissionDenied):
        real_stack.auth.user_names(conn, decision=allowed, vault=real_stack.vault)  # type: ignore[arg-type]
    with tenant_tx(real_stack.pool, church.tenant_id) as conn:
        [person] = real_stack.roles.church_users(conn, at=real_stack.clock.now())
    assert (person.user_id, person.status, person.roles) == (
        church.officer,
        "active",
        (Role.OFFICER,),
    )
