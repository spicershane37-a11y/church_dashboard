# SPDX-License-Identifier: AGPL-3.0-or-later
"""``decide()``: the one place that says who may see and do what (decision D17, S4).

Pure: no database, no clock, no input or output. It applies the rules of
``contracts.authz.DecideFunction`` in the order that docstring gives, with two checks of its
own (review authz F9, F10):

1. a resource of another church is denied (``wrong_church``); a principal with no church
   is in no church, so it is denied too;
2. the resource must be of a kind the action is about (``KINDS_BY_ACTION``): ``view_totals``
   on a fund, or ``view_deposits`` on a gift, is ``not_permitted`` (F9);
3. a ``SYSTEM`` principal is allowed exactly ``SYSTEM_ACTIONS``, with no redaction and no
   audit, and nothing else; no other principal is ever allowed those actions, whatever the
   church's policy says;
4. the reviewer role holds nothing while ``reviewer_enabled`` is false;
5. the action must be in the effective permissions of one of the principal's roles;
6. own-record actions need ``resource.owner_giver_id == principal.giver_id`` (and a giver);
7. ``REASON_REQUIRED`` actions need a reason code, and for a code in
   ``REASON_NOTE_REQUIRED`` a note of at least ``MIN_REASON_LENGTH`` characters, not
   counting surrounding spaces;
8. ``STEP_UP_REQUIRED`` actions need a fresh authenticator code;

and, with 7 and 8: whenever the decision would show anything that names or singles out a
giver (a name, an email, a giver id, a payment method or one person's amount) for an action
that is not about the principal's own records, the principal must have given a reason and a
fresh code, whatever the action (F10).

An allowed decision says what must be withheld (``redact``) and whether the caller must
write an audit entry (``must_audit``, for every action in ``AUDITED``).

**Redaction (blind by default, PLAN 5.1 and 5.3).** Only two people ever see who a giver
is or what one person gave: the giver, about their own records, and the steward, for the
actions that open one giver's record (``IDENTITY_ACTIONS``) when the church's policy gives
them to the steward role. Everyone else, and the steward doing anything else, gets
``REDACTED_FOR_OTHERS`` withheld: name, email, the giver's id, the payment method and
individual amounts. One action shows one of those fields because the thing itself is that
field, never a name: ``export_audit_log`` shows giver ids (decision 19), because the export
is the verifiable copy of the chain and the chain hashes the ids.

**Deposits (decision 13, review F2).** ``view_deposits`` withholds individual amounts from
everyone: a deposit is shown as totals by fund (``authz.deposits``). Gift-by-gift lines are
``view_deposit_lines``, the steward's alone.

**Totals (decision 12, review F9).** Every ``view_totals`` decision withholds
``total_figure``: no figure from a small group is ever shown, and the only way any total is
shown is a published snapshot (``authz.totals``), whose cells are already protected.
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
    Action.EXPORT_AUDIT_LOG: frozenset({Field.GIVER_ID}),
}
"""The one field an action shows even to someone who is not the steward (module notes)."""

IDENTITY_ACTIONS: Final[frozenset[Action]] = frozenset(
    {
        Action.LOOK_UP_GIVER,
        Action.RESEND_STATEMENT,
        Action.VIEW_DEPOSIT_LINES,
        Action.EXPORT_CHURCH_DATA,
        Action.EXPLAIN_UNMATCHED_PAYMENT,
    }
)
"""The actions that open one giver's record, or names: the steward sees identity only on
these (decision 19: names in the church export only to the steward)."""

_K = ResourceKind
KINDS_BY_ACTION: Final[Mapping[Action, frozenset[ResourceKind]]] = {
    Action.VIEW_OWN_GIVING: frozenset(
        {_K.GIFT, _K.SCHEDULE, _K.PAYMENT_METHOD, _K.GIVER_RECORD, _K.STATEMENT}
    ),
    Action.MANAGE_OWN_GIVING: frozenset({_K.SCHEDULE, _K.PAYMENT_METHOD, _K.GIVER_RECORD}),
    Action.VIEW_OWN_STATEMENTS: frozenset({_K.STATEMENT}),
    Action.VIEW_TOTALS: frozenset({_K.TOTALS}),
    Action.VIEW_DEPOSITS: frozenset({_K.DEPOSIT}),
    Action.SIGN_OFF_MONTH: frozenset({_K.MONTH_SIGNOFF}),
    Action.VIEW_RATE_STATE: frozenset({_K.RATE_STATE}),
    Action.RECORD_RATE_DECISION: frozenset({_K.RATE_STATE}),
    Action.LOOK_UP_GIVER: frozenset({_K.GIVER_RECORD}),
    Action.RESEND_STATEMENT: frozenset({_K.STATEMENT}),
    Action.VIEW_AUDIT_LOG: frozenset({_K.AUDIT_LOG}),
    Action.EXPORT_AUDIT_LOG: frozenset({_K.AUDIT_LOG}),
    Action.MANAGE_SETTINGS: frozenset({_K.SETTINGS}),
    Action.MANAGE_FUNDS: frozenset({_K.FUND}),
    Action.MANAGE_USERS: frozenset({_K.USER}),
    Action.MANAGE_PROCESSOR: frozenset({_K.PROCESSOR_ACCOUNT}),
    Action.OPERATE_SWITCHES: frozenset({_K.SWITCH}),
    # The export itself, and each giver's name in it (decision 19: the steward only; every
    # other role's decision withholds identity, so ``read_identity`` refuses it).
    Action.EXPORT_CHURCH_DATA: frozenset({_K.CHURCH_EXPORT, _K.GIVER_RECORD}),
    Action.VIEW_DEPOSIT_LINES: frozenset({_K.DEPOSIT}),
    Action.SETTLE_UNKNOWN: frozenset({_K.GIFT}),
    Action.ACKNOWLEDGE_DEPOSIT_LINE: frozenset({_K.DEPOSIT}),
    Action.EXPLAIN_UNMATCHED_PAYMENT: frozenset({_K.DEPOSIT}),
    Action.VIEW_ALERTS: frozenset({_K.ALERTS}),
    Action.SEND_MESSAGE: frozenset({_K.GIVER_RECORD, _K.USER}),
}
"""Which kinds of resource each action can be about (review F9). Anything else is denied."""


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


def has_reason(principal: Principal) -> bool:
    """The principal gave a reason ``decide`` accepts (rule 7)."""
    if principal.reason_code is None:
        return False
    if principal.reason_code not in REASON_NOTE_REQUIRED:
        return True
    note = (principal.reason_note or "").strip()
    return len(note) >= MIN_REASON_LENGTH


def _redactions(action: Action, holders: frozenset[Role]) -> frozenset[Field]:
    own_record = action in OWN_RECORD_ACTIONS  # rule 6 has already checked the owner
    steward = Role.STEWARD in holders and action in IDENTITY_ACTIONS
    redact: frozenset[Field] = frozenset()
    if not (own_record or steward):
        redact = REDACTED_FOR_OTHERS - SHOWN_BY_ACTION.get(action, frozenset())
    if action is Action.VIEW_TOTALS:
        # Only view_totals is about a totals resource (KINDS_BY_ACTION), so this covers every
        # total whatever its group_size: no figure is shown but from a published snapshot.
        redact |= {Field.TOTAL_FIGURE}
    return redact


def decide(
    principal: Principal, action: Action, resource: Resource, policy: ChurchPolicy
) -> Decision:
    """Allow or deny ``action`` on ``resource`` for ``principal`` under ``policy`` (module
    docstring). Implements ``contracts.authz.DecideFunction``."""
    if principal.tenant_id is None or principal.tenant_id != resource.tenant_id:
        return _deny(DenyReason.WRONG_CHURCH)

    if resource.kind not in KINDS_BY_ACTION[action]:
        return _deny(DenyReason.NOT_PERMITTED)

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

    own = action in OWN_RECORD_ACTIONS
    if own and (principal.giver_id is None or principal.giver_id != resource.owner_giver_id):
        return _deny(DenyReason.NOT_OWNER)

    redact = _redactions(action, holders)
    shows_someone = not own and bool(REDACTED_FOR_OTHERS - redact)
    if (action in REASON_REQUIRED or shows_someone) and not has_reason(principal):
        return _deny(DenyReason.REASON_REQUIRED)

    if (action in STEP_UP_REQUIRED or shows_someone) and not principal.stepped_up:
        return _deny(DenyReason.STEP_UP_REQUIRED)

    return mint_decision(principal, action, resource, redact=redact, must_audit=action in AUDITED)
