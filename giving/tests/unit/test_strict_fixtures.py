# SPDX-License-Identifier: AGPL-3.0-or-later
"""The shared strict stand-ins refuse what the real ones refuse (R6)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest

from giving.contracts.audit import SubjectRef
from giving.contracts.authz import Action, Principal, PrincipalKind, Resource, ResourceKind
from giving.core.errors import InvalidInput
from giving.core.ids import TenantId
from tests.fixtures.strict import StrictAudit, allowed_decision, system_principal

CHURCH = TenantId(uuid.UUID("00000000-0000-4000-8000-000000000009"))
WHEN = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
COMMON: dict[str, Any] = {"subject": SubjectRef("church", "c"), "vault": None}


def test_the_strict_audit_takes_only_registered_actions_and_keys() -> None:
    strict = StrictAudit()
    actor = system_principal(CHURCH)
    strict(None, actor=actor, action="settings.update", data={"changed": []},  # type: ignore[arg-type]
           occurred_at=WHEN, **COMMON)  # fmt: skip
    refused: list[tuple[Principal, str, dict[str, Any], datetime]] = [
        (actor, "made.up", {}, WHEN),
        (actor, "settings.update", {"name": "x"}, WHEN),
        (actor, "settings.update", {"changed": "two words"}, WHEN),
        (actor, "settings.update", {}, WHEN.replace(tzinfo=None)),
        (Principal(kind=PrincipalKind.ANONYMOUS, tenant_id=None), "settings.update", {}, WHEN),
    ]
    for who, action, data, when in refused:
        with pytest.raises(InvalidInput):
            strict(None, actor=who, action=action, data=data, occurred_at=when, **COMMON)  # type: ignore[arg-type]
    assert strict.actions() == ["settings.update"]


def test_a_strict_decision_is_bound_to_what_it_names() -> None:
    owned = allowed_decision(Action.LOOK_UP_GIVER, tenant_id=CHURCH, owner_giver_id=None)
    assert owned.tenant_id == CHURCH
    assert owned.resource == Resource(ResourceKind.GIVER_RECORD, CHURCH)
    given = Resource(ResourceKind.TOTALS, CHURCH, group_size=5)
    assert allowed_decision(Action.SEND_MESSAGE, resource=given).resource == given
    assert allowed_decision().tenant_id != CHURCH  # a fresh church when none is named
