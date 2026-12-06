# SPDX-License-Identifier: AGPL-3.0-or-later
"""The blind proof, as a table (PLAN 6.7, BUILD.md P10): every role against every action
and every field, walked in full.

The table below is written out by hand from PLAN 5.3 and ``contracts.authz``; it does not
read the implementation's own tables. A new action or role without a row fails
``test_the_table_has_a_row_for_every_role_and_action``.
"""

from __future__ import annotations

import uuid
from typing import Final

import pytest

from giving.authz import decide
from giving.contracts.authz import (
    Action,
    ChurchPolicy,
    DenyReason,
    Field,
    Principal,
    PrincipalKind,
    Resource,
    ResourceKind,
    Role,
)
from giving.contracts.reasons import AccessReason
from giving.core.ids import GiverId, TenantId, UserId

A = Action
F = Field
CHURCH = TenantId(uuid.UUID("00000000-0000-4000-8000-000000000001"))
ME = GiverId(uuid.UUID("00000000-0000-4000-8000-0000000000a1"))
SOMEONE = GiverId(uuid.UUID("00000000-0000-4000-8000-0000000000a2"))
USER = UserId(uuid.UUID("00000000-0000-4000-8000-0000000000b1"))

EVERYTHING: Final = frozenset(
    {F.GIVER_NAME, F.GIVER_EMAIL, F.GIVER_ID, F.PAYMENT_METHOD, F.INDIVIDUAL_AMOUNT}
)
NOTHING: Final[frozenset[Field]] = frozenset()
TOTALS: Final = EVERYTHING | {F.TOTAL_FIGURE}  # decision 12: only protected snapshots

# What each action is about, so the table asks about a realistic resource.
RESOURCE_OF: Final = {
    A.VIEW_OWN_GIVING: ResourceKind.GIFT,
    A.MANAGE_OWN_GIVING: ResourceKind.SCHEDULE,
    A.VIEW_OWN_STATEMENTS: ResourceKind.STATEMENT,
    A.VIEW_TOTALS: ResourceKind.TOTALS,
    A.VIEW_DEPOSITS: ResourceKind.DEPOSIT,
    A.SIGN_OFF_MONTH: ResourceKind.MONTH_SIGNOFF,
    A.VIEW_RATE_STATE: ResourceKind.RATE_STATE,
    A.RECORD_RATE_DECISION: ResourceKind.RATE_STATE,
    A.LOOK_UP_GIVER: ResourceKind.GIVER_RECORD,
    A.RESEND_STATEMENT: ResourceKind.STATEMENT,
    A.VIEW_AUDIT_LOG: ResourceKind.AUDIT_LOG,
    A.EXPORT_AUDIT_LOG: ResourceKind.AUDIT_LOG,
    A.MANAGE_SETTINGS: ResourceKind.SETTINGS,
    A.MANAGE_FUNDS: ResourceKind.FUND,
    A.MANAGE_USERS: ResourceKind.USER,
    A.MANAGE_PROCESSOR: ResourceKind.PROCESSOR_ACCOUNT,
    A.OPERATE_SWITCHES: ResourceKind.SWITCH,
    A.EXPORT_CHURCH_DATA: ResourceKind.CHURCH_EXPORT,
    A.SEND_MESSAGE: ResourceKind.GIVER_RECORD,
    A.VIEW_DEPOSIT_LINES: ResourceKind.DEPOSIT,
    A.SETTLE_UNKNOWN: ResourceKind.GIFT,
    A.ACKNOWLEDGE_DEPOSIT_LINE: ResourceKind.DEPOSIT,
    A.VIEW_ALERTS: ResourceKind.ALERTS,
    A.EXPLAIN_UNMATCHED_PAYMENT: ResourceKind.DEPOSIT,
}

AUDITED_BY_HAND: Final = frozenset(Action) - {
    A.VIEW_OWN_GIVING,
    A.MANAGE_OWN_GIVING,
    A.VIEW_OWN_STATEMENTS,
    A.SEND_MESSAGE,
}

Expected = frozenset[Field] | DenyReason
NP = DenyReason.NOT_PERMITTED
OFF = DenyReason.REVIEWER_DISABLED

# (role, action) -> the redacted fields when allowed, or why it is denied. Default policy
# (reviewer off) first; the reviewer's row with the church's reviewer setting on follows.
DEFAULT_TABLE: Final[dict[tuple[Role, Action], Expected]] = {}


def _row(role: Role, allowed: dict[Action, frozenset[Field]], denied: DenyReason = NP) -> None:
    for action in Action:
        DEFAULT_TABLE[(role, action)] = allowed.get(action, denied)


_row(
    Role.GIVER,
    {A.VIEW_OWN_GIVING: NOTHING, A.MANAGE_OWN_GIVING: NOTHING, A.VIEW_OWN_STATEMENTS: NOTHING},
)
_row(Role.LEADER, {A.VIEW_TOTALS: TOTALS})
# Decision 13 (review F2): deposits by fund, never one person's amount.
_row(Role.BOOKKEEPER, {A.VIEW_TOTALS: TOTALS, A.VIEW_DEPOSITS: EVERYTHING})
_row(
    Role.STEWARD,
    {
        A.LOOK_UP_GIVER: NOTHING,
        A.RESEND_STATEMENT: NOTHING,
        A.VIEW_DEPOSIT_LINES: NOTHING,
        A.EXPLAIN_UNMATCHED_PAYMENT: NOTHING,
    },
)
_row(
    Role.OFFICER,
    {
        A.VIEW_TOTALS: TOTALS,
        A.VIEW_DEPOSITS: EVERYTHING,
        A.SIGN_OFF_MONTH: EVERYTHING,
        A.VIEW_RATE_STATE: EVERYTHING,
        A.RECORD_RATE_DECISION: EVERYTHING,
        A.VIEW_AUDIT_LOG: EVERYTHING,
        A.MANAGE_SETTINGS: EVERYTHING,
        A.MANAGE_FUNDS: EVERYTHING,
        A.MANAGE_USERS: EVERYTHING,
        A.MANAGE_PROCESSOR: EVERYTHING,
        A.OPERATE_SWITCHES: EVERYTHING,
        A.SETTLE_UNKNOWN: EVERYTHING,
        A.ACKNOWLEDGE_DEPOSIT_LINE: EVERYTHING,
        A.VIEW_ALERTS: EVERYTHING,
    },
)
REVIEWER_CAN: Final = {
    A.VIEW_TOTALS: TOTALS,
    A.VIEW_AUDIT_LOG: EVERYTHING,
    A.EXPORT_AUDIT_LOG: EVERYTHING - {F.GIVER_ID},
}
# Reviewer off: what a reviewer could do is "reviewer disabled", everything else "not
# permitted".
for _action in Action:
    DEFAULT_TABLE[(Role.REVIEWER, _action)] = OFF if _action in REVIEWER_CAN else NP

REVIEWER_ON_TABLE: Final = {
    (Role.REVIEWER, action): REVIEWER_CAN.get(action, NP) for action in Action
}


def principal_for(role: Role) -> Principal:
    """A principal holding just ``role``, with every reason and fresh code it could need."""
    if role is Role.GIVER:
        return Principal(
            kind=PrincipalKind.GIVER,
            tenant_id=CHURCH,
            giver_id=ME,
            roles=frozenset({Role.GIVER}),
            stepped_up=True,
            reason_code=AccessReason.GIVER_ASKED,
        )
    return Principal(
        kind=PrincipalKind.USER,
        tenant_id=CHURCH,
        user_id=USER,
        roles=frozenset({role}),
        stepped_up=True,
        reason_code=AccessReason.GIVER_ASKED,
    )


def resource_for(action: Action, owner: GiverId) -> Resource:
    kind = RESOURCE_OF[action]
    return Resource(
        kind=kind,
        tenant_id=CHURCH,
        owner_giver_id=owner,
        group_size=50 if kind is ResourceKind.TOTALS else None,
    )


def test_the_table_has_a_row_for_every_role_and_action() -> None:
    assert set(DEFAULT_TABLE) == {(r, a) for r in Role for a in Action}
    assert set(RESOURCE_OF) == set(Action)


@pytest.mark.parametrize(
    ("policy", "table"),
    [
        pytest.param(ChurchPolicy(), DEFAULT_TABLE, id="default-policy"),
        pytest.param(
            ChurchPolicy(reviewer_enabled=True),
            {**DEFAULT_TABLE, **REVIEWER_ON_TABLE},
            id="reviewer-enabled",
        ),
    ],
)
def test_every_role_against_every_action_and_field(
    policy: ChurchPolicy, table: dict[tuple[Role, Action], Expected]
) -> None:
    mismatches = []
    for (role, action), expected in sorted(table.items()):
        # A giver acts on their own records; everyone else on someone else's.
        owner = ME if role is Role.GIVER else SOMEONE
        decision = decide(principal_for(role), action, resource_for(action, owner), policy)
        if isinstance(expected, DenyReason):
            got: object = decision.deny_reason
            ok = not decision.allowed and decision.deny_reason is expected
        else:
            got = sorted(decision.redact)
            ok = (
                decision.allowed
                and decision.redact == expected
                and decision.must_audit == (action in AUDITED_BY_HAND)
            )
        if not ok:
            mismatches.append((role.value, action.value, expected, got))
    assert mismatches == []


@pytest.mark.parametrize("kind", [PrincipalKind.OPERATOR, PrincipalKind.ANONYMOUS])
@pytest.mark.parametrize("action", list(Action))
def test_operators_and_strangers_are_allowed_nothing(kind: PrincipalKind, action: Action) -> None:
    principal = Principal(
        kind=kind,
        tenant_id=CHURCH,
        label="ops-1" if kind is PrincipalKind.OPERATOR else None,
        stepped_up=True,
        reason_code=AccessReason.OPERATOR_EMERGENCY,
    )
    decision = decide(principal, action, resource_for(action, SOMEONE), ChurchPolicy())
    assert decision.deny_reason is NP


@pytest.mark.parametrize("action", list(Action))
def test_the_program_itself_may_only_open_an_address_to_send_a_message(action: Action) -> None:
    system = Principal(kind=PrincipalKind.SYSTEM, tenant_id=CHURCH, label="notify")
    decision = decide(system, action, resource_for(action, SOMEONE), ChurchPolicy())
    if action is A.SEND_MESSAGE:
        assert decision.allowed
        assert decision.redact == NOTHING
        assert not decision.must_audit
    else:
        assert decision.deny_reason is NP
