# SPDX-License-Identifier: AGPL-3.0-or-later
"""Checking a change to a church's privacy policy (review authz F11).

``ChurchPolicy`` itself refuses a policy that takes settings, the off switch or roles from
officers (decision 18). What one officer could still do alone is widen who sees names or
grants roles. ``check_policy_change(old, new, by=, second=)`` is the check P01's
``ChurchAdmin`` calls before it stores a new policy (P01 wires it; the caller has already had
``decide`` allow ``MANAGE_SETTINGS`` for ``by``):

* a change that gives any role an action in ``SENSITIVE_ACTIONS`` it did not effectively hold
  (opening a giver's record, re-sending a statement, deposit lines, the church export, the
  audit export with its giver ids, or granting roles), counting the reviewer role as holding
  nothing while it is off; or that lowers the small-group threshold; or that makes totals
  snapshots more frequent (``totals_cadence`` from monthly to per deposit, fix-round-2 C1),
  needs a **second
  officer**: a different church user of the same church holding ``officer`` who has just
  confirmed a fresh code (``second``). Without one it is refused (``PermissionDenied``);
* every change is reported (``PolicyChange.changed``) so the caller can record it and tell
  the officers. (No ``AlertCode`` names a policy change yet: a shared problem in the hand-back.)
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from giving.authz.decide import IDENTITY_ACTIONS
from giving.contracts.authz import (
    Action,
    ChurchPolicy,
    Principal,
    PrincipalKind,
    Role,
    TotalsCadence,
)
from giving.core.errors import PermissionDenied

SENSITIVE_ACTIONS: Final[frozenset[Action]] = IDENTITY_ACTIONS | {
    Action.EXPORT_AUDIT_LOG,
    Action.MANAGE_USERS,
}
"""Actions that show who gave, or let someone grant roles."""


_CADENCE_ORDER: Final[dict[TotalsCadence, int]] = {
    TotalsCadence.MONTHLY: 0,
    TotalsCadence.PER_DEPOSIT: 1,
}
"""How often each cadence publishes, least first."""


@dataclass(frozen=True, slots=True)
class PolicyChange:
    """What a policy change does. ``widened``: each (role, action) newly held among
    ``SENSITIVE_ACTIONS``; ``threshold_lowered``: the small-group threshold went down;
    ``cadence_quickened``: totals snapshots may now be published more often."""

    changed: bool
    widened: frozenset[tuple[Role, Action]]
    threshold_lowered: bool
    cadence_quickened: bool = False

    @property
    def needs_second_officer(self) -> bool:
        return bool(self.widened) or self.threshold_lowered or self.cadence_quickened


def _holds(policy: ChurchPolicy, role: Role) -> frozenset[Action]:
    if role is Role.REVIEWER and not policy.reviewer_enabled:
        return frozenset()
    return policy.permissions(role)


def _second_officer(by: Principal, second: Principal | None) -> bool:
    return (
        second is not None
        and second.kind is PrincipalKind.USER
        and second.tenant_id == by.tenant_id
        and second.user_id != by.user_id
        and Role.OFFICER in second.roles
        and second.stepped_up
    )


def describe_policy_change(old: ChurchPolicy, new: ChurchPolicy) -> PolicyChange:
    """What a change does, refusing nothing (``check_policy_change`` refuses): whether it
    needs a second officer, so a screen can offer the two-officer step first."""
    widened = frozenset(
        (role, action)
        for role in Role
        for action in SENSITIVE_ACTIONS & _holds(new, role)
        if action not in _holds(old, role)
    )
    return PolicyChange(
        changed=old.to_json() != new.to_json(),
        widened=widened,
        threshold_lowered=new.small_group_threshold < old.small_group_threshold,
        cadence_quickened=_CADENCE_ORDER[new.totals_cadence] > _CADENCE_ORDER[old.totals_cadence],
    )


def check_policy_change(
    old: ChurchPolicy, new: ChurchPolicy, *, by: Principal, second: Principal | None = None
) -> PolicyChange:
    """Refuse a sensitive change made by one officer alone; describe every change (module
    docstring)."""
    change = describe_policy_change(old, new)
    if change.needs_second_officer and not _second_officer(by, second):
        raise PermissionDenied("a second officer must agree to this change")
    return change
