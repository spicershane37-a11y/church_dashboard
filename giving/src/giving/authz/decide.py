# SPDX-License-Identifier: AGPL-3.0-or-later
"""``decide()``: the one place that says who may see and do what (decision D17, S4).

Pure: no database, no clock, no input or output. It applies the rules of
``contracts.authz.DecideFunction`` in the order that docstring gives:

1. a resource of another church is denied (``wrong_church``); a principal with no church
   is in no church, so it is denied too;
2. a ``SYSTEM`` principal is allowed exactly ``SYSTEM_ACTIONS``, with no redaction and no
   audit, and nothing else; no other principal is ever allowed those actions, whatever the
   church's policy says;
3. the reviewer role holds nothing while ``reviewer_enabled`` is false;
4. the action must be in the effective permissions of one of the principal's roles;
5. own-record actions need ``resource.owner_giver_id == principal.giver_id`` (and a giver);
6. ``REASON_REQUIRED`` actions need a reason code, and for a code in
   ``REASON_NOTE_REQUIRED`` a note of at least ``MIN_REASON_LENGTH`` characters, not
   counting surrounding spaces;
7. ``STEP_UP_REQUIRED`` actions need a fresh authenticator code.

An allowed decision says what must be withheld (``redact``) and whether the caller must
write an audit entry (``must_audit``, for every action in ``AUDITED``).

**Redaction (blind by default, PLAN 5.1 and 5.3).** Only two people ever see who a giver
is or what one person gave: the giver, about their own records, and the steward, for the
actions the church's policy gives the steward role. Everyone else gets ``REDACTED_FOR_OTHERS``
withheld: name, email, the giver's id, the payment method and individual amounts. Two
actions show one of those fields because the thing itself is that field, never a name:

* ``view_deposits`` shows individual amounts: the bookkeeper's deposit lines are amounts
  with no names (``DEFAULT_PERMISSIONS`` notes); the giver's id stays withheld so a line
  cannot be tied to a person.
* ``export_audit_log`` shows giver ids: the export is the verifiable copy of the chain, and
  the chain hashes the ids. They are random ids that name nobody outside the database.

A ``totals`` resource is also withheld (``total_figure``) when its group of givers is below
the church's ``small_group_threshold``, or when the caller did not say how big the group is
(fail closed). Totals that could be worked out by subtraction are ``authz.totals``'s job.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from giving.contracts.authz import (
    AUDITED,
    MIN_REASON_LENGTH,
    OWN_RECORD_ACTIONS,
    REASON_REQUIRED,
    STEP_UP_REQUIRED,
    SYSTEM_ACTIONS,
    Action,
    ChurchPolicy,
    Decision,
    DenyReason,
    Effect,
    Field,
    Principal,
    PrincipalKind,
    Resource,
    ResourceKind,
    Role,
    mint_decision,
)
from giving.contracts.reasons import REASON_NOTE_REQUIRED

REDACTED_FOR_OTHERS: Final[frozenset[Field]] = frozenset(
    {
        Field.GIVER_NAME,
        Field.GIVER_EMAIL,
        Field.GIVER_ID,
        Field.PAYMENT_METHOD,
        Field.INDIVIDUAL_AMOUNT,
    }
)
"""What everyone but the record's own giver and the steward has withheld."""

SHOWN_BY_ACTION: Final[Mapping[Action, frozenset[Field]]] = {
    Action.VIEW_DEPOSITS: frozenset({Field.INDIVIDUAL_AMOUNT}),
    Action.EXPORT_AUDIT_LOG: frozenset({Field.GIVER_ID}),
}
"""The few fields an action shows even to someone who is not the steward (module notes)."""


def effective_roles(principal: Principal, policy: ChurchPolicy) -> frozenset[Role]:
    """The roles that count under ``policy``: the reviewer role counts only once the church
    has turned it on."""
    if policy.reviewer_enabled:
        return principal.roles
    return principal.roles - {Role.REVIEWER}


def roles_holding(principal: Principal, action: Action, policy: ChurchPolicy) -> frozenset[Role]:
    """Which of the principal's counting roles hold ``action`` under ``policy``. System
    actions are never held by a role."""
    if action in SYSTEM_ACTIONS:
        return frozenset()
    return frozenset(
        role for role in effective_roles(principal, policy) if action in policy.permissions(role)
    )


def _deny(reason: DenyReason) -> Decision:
    return Decision(effect=Effect.DENY, deny_reason=reason)


def _has_reason(principal: Principal) -> bool:
    if principal.reason_code is None:
        return False
    if principal.reason_code not in REASON_NOTE_REQUIRED:
        return True
    note = (principal.reason_note or "").strip()
    return len(note) >= MIN_REASON_LENGTH


def _redactions(
    principal: Principal,
    action: Action,
    resource: Resource,
    policy: ChurchPolicy,
    holders: frozenset[Role],
) -> frozenset[Field]:
    own_record = action in OWN_RECORD_ACTIONS  # rule 5 has already checked the owner
    sees_identity = own_record or Role.STEWARD in holders
    redact: frozenset[Field] = frozenset()
    if not sees_identity:
        redact = REDACTED_FOR_OTHERS - SHOWN_BY_ACTION.get(action, frozenset())
    if resource.kind is ResourceKind.TOTALS and (
        resource.group_size is None or resource.group_size < policy.small_group_threshold
    ):
        redact |= {Field.TOTAL_FIGURE}
    return redact


def decide(
    principal: Principal, action: Action, resource: Resource, policy: ChurchPolicy
) -> Decision:
    """Allow or deny ``action`` on ``resource`` for ``principal`` under ``policy`` (module
    docstring). Implements ``contracts.authz.DecideFunction``."""
    if principal.tenant_id is None or principal.tenant_id != resource.tenant_id:
        return _deny(DenyReason.WRONG_CHURCH)

    if principal.kind is PrincipalKind.SYSTEM:
        if action in SYSTEM_ACTIONS:
            return mint_decision(principal, action, resource, redact=frozenset(), must_audit=False)
        return _deny(DenyReason.NOT_PERMITTED)

    holders = roles_holding(principal, action, policy)
    if not holders:
        reviewer_would = (
            Role.REVIEWER in principal.roles
            and not policy.reviewer_enabled
            and action not in SYSTEM_ACTIONS
            and action in policy.permissions(Role.REVIEWER)
        )
        return _deny(DenyReason.REVIEWER_DISABLED if reviewer_would else DenyReason.NOT_PERMITTED)

    if action in OWN_RECORD_ACTIONS and (
        principal.giver_id is None or principal.giver_id != resource.owner_giver_id
    ):
        return _deny(DenyReason.NOT_OWNER)

    if action in REASON_REQUIRED and not _has_reason(principal):
        return _deny(DenyReason.REASON_REQUIRED)

    if action in STEP_UP_REQUIRED and not principal.stepped_up:
        return _deny(DenyReason.STEP_UP_REQUIRED)

    # FIX-PHASE(authz-audit): VIEW_DEPOSITS must stop showing individual amounts
    # (decision 13, review F2); check the resource kind fits the action (review F9).
    return mint_decision(
        principal,
        action,
        resource,
        redact=_redactions(principal, action, resource, policy, holders),
        must_audit=action in AUDITED,
    )
