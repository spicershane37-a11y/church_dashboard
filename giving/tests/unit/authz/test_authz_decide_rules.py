# SPDX-License-Identifier: AGPL-3.0-or-later
"""``decide``'s rules one by one, in the order ``contracts.authz.DecideFunction`` gives, and
properties over every principal, action, resource and policy."""

from __future__ import annotations

import uuid

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from giving.authz import decide, effective_roles, roles_holding
from giving.contracts.authz import (
    OWN_RECORD_ACTIONS,
    POLICY_FLOOR,
    REASON_REQUIRED,
    STEP_UP_REQUIRED,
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

CHURCH = TenantId(uuid.UUID("00000000-0000-4000-8000-000000000001"))
OTHER_CHURCH = TenantId(uuid.UUID("00000000-0000-4000-8000-000000000002"))
ME = GiverId(uuid.UUID("00000000-0000-4000-8000-0000000000a1"))
SOMEONE = GiverId(uuid.UUID("00000000-0000-4000-8000-0000000000a2"))
USER = UserId(uuid.UUID("00000000-0000-4000-8000-0000000000b1"))
IDENTITY = {Field.GIVER_NAME, Field.GIVER_EMAIL, Field.GIVER_ID}
GOOD_NOTE = "The giver phoned about a card that failed twice."


def user(
    *roles: Role,
    tenant: TenantId | None = CHURCH,
    stepped_up: bool = True,
    code: AccessReason | None = AccessReason.GIVER_ASKED,
    note: str | None = None,
) -> Principal:
    return Principal(
        kind=PrincipalKind.USER,
        tenant_id=tenant,
        user_id=USER,
        roles=frozenset(roles),
        stepped_up=stepped_up,
        reason_code=code,
        reason_note=note,
    )


def giver(giver_id: GiverId = ME, tenant: TenantId | None = CHURCH) -> Principal:
    return Principal(
        kind=PrincipalKind.GIVER, tenant_id=tenant, giver_id=giver_id, roles=frozenset({Role.GIVER})
    )


def thing(
    kind: ResourceKind = ResourceKind.GIVER_RECORD,
    *,
    tenant: TenantId = CHURCH,
    owner: GiverId | None = SOMEONE,
    group: int | None = None,
) -> Resource:
    return Resource(kind=kind, tenant_id=tenant, owner_giver_id=owner, group_size=group)


# --- 1. Another church --------------------------------------------------------------------


@pytest.mark.parametrize(
    "who",
    [
        user(Role.OFFICER, Role.STEWARD),
        giver(),
        Principal(kind=PrincipalKind.SYSTEM, tenant_id=CHURCH, label="notify"),
    ],
    ids=["user", "giver", "system"],
)
def test_another_churchs_records_are_denied_first(who: Principal) -> None:
    for action in Action:
        decision = decide(who, action, thing(tenant=OTHER_CHURCH, owner=ME), ChurchPolicy())
        assert decision.deny_reason is DenyReason.WRONG_CHURCH


def test_a_principal_with_no_church_is_in_no_church() -> None:
    who = Principal(kind=PrincipalKind.SYSTEM, tenant_id=None, label="notify")
    decision = decide(who, Action.SEND_MESSAGE, thing(), ChurchPolicy())
    assert decision.deny_reason is DenyReason.WRONG_CHURCH
    no_church_user = user(Role.OFFICER, tenant=None)
    assert decide(no_church_user, Action.VIEW_TOTALS, thing(), ChurchPolicy()).deny_reason is (
        DenyReason.WRONG_CHURCH
    )


# --- 2. The program itself ----------------------------------------------------------------


def test_no_policy_can_give_a_person_the_programs_send_message() -> None:
    widened = ChurchPolicy(
        widen={role: frozenset({Action.SEND_MESSAGE}) for role in Role if role is not Role.GIVER},
        reviewer_enabled=True,
    )
    for role in Role:
        who = giver() if role is Role.GIVER else user(role)
        decision = decide(who, Action.SEND_MESSAGE, thing(owner=ME), widened)
        assert decision.deny_reason is DenyReason.NOT_PERMITTED, role
        assert Action.SEND_MESSAGE not in roles_holding(who, Action.SEND_MESSAGE, widened)


def test_a_disabled_reviewer_widened_with_send_message_is_simply_not_permitted() -> None:
    policy = ChurchPolicy(widen={Role.REVIEWER: frozenset({Action.SEND_MESSAGE})})
    decision = decide(user(Role.REVIEWER), Action.SEND_MESSAGE, thing(), policy)
    assert decision.deny_reason is DenyReason.NOT_PERMITTED


# --- 3 and 4. Roles under the church's policy ---------------------------------------------


def test_the_reviewer_role_counts_only_once_the_church_turns_it_on() -> None:
    who = user(Role.REVIEWER, Role.LEADER)
    assert effective_roles(who, ChurchPolicy()) == {Role.LEADER}
    assert effective_roles(who, ChurchPolicy(reviewer_enabled=True)) == who.roles
    # Another role still works while the reviewer role is off.
    assert decide(who, Action.VIEW_TOTALS, thing(ResourceKind.TOTALS, group=9), ChurchPolicy())
    off = decide(who, Action.VIEW_AUDIT_LOG, thing(ResourceKind.AUDIT_LOG), ChurchPolicy())
    assert off.deny_reason is DenyReason.REVIEWER_DISABLED
    # Something the reviewer could not do anyway is plainly not permitted.
    signoff = decide(who, Action.SIGN_OFF_MONTH, thing(ResourceKind.MONTH_SIGNOFF), ChurchPolicy())
    assert signoff.deny_reason is DenyReason.NOT_PERMITTED


def test_the_church_can_widen_and_narrow_a_role() -> None:
    policy = ChurchPolicy(
        widen={Role.LEADER: frozenset({Action.VIEW_DEPOSITS})},
        narrow={Role.OFFICER: frozenset({Action.MANAGE_PROCESSOR})},
    )
    assert decide(user(Role.LEADER), Action.VIEW_DEPOSITS, thing(ResourceKind.DEPOSIT), policy)
    narrowed = decide(user(Role.OFFICER), Action.MANAGE_PROCESSOR, thing(), policy)
    assert narrowed.deny_reason is DenyReason.NOT_PERMITTED


def test_a_user_with_no_roles_may_do_nothing() -> None:
    for action in Action:
        assert decide(user(), action, thing(), ChurchPolicy()).deny_reason is (
            DenyReason.NOT_PERMITTED
        )


# --- 5. Own records -----------------------------------------------------------------------


@pytest.mark.parametrize("action", sorted(OWN_RECORD_ACTIONS))
def test_a_giver_sees_only_their_own_records(action: Action) -> None:
    assert decide(giver(), action, thing(ResourceKind.GIFT, owner=ME), ChurchPolicy()).allowed
    for owner in (SOMEONE, None):
        decision = decide(giver(), action, thing(ResourceKind.GIFT, owner=owner), ChurchPolicy())
        assert decision.deny_reason is DenyReason.NOT_OWNER


@pytest.mark.parametrize("action", sorted(OWN_RECORD_ACTIONS))
def test_a_church_user_given_an_own_record_action_owns_no_giving(action: Action) -> None:
    """A user has no giver id, and a record with no owner must not count as theirs."""
    policy = ChurchPolicy(widen={Role.OFFICER: frozenset({action})})
    for owner in (None, SOMEONE):
        decision = decide(user(Role.OFFICER), action, thing(ResourceKind.GIFT, owner=owner), policy)
        assert decision.deny_reason is DenyReason.NOT_OWNER


# --- 6. A reason --------------------------------------------------------------------------


@pytest.mark.parametrize("action", sorted(REASON_REQUIRED))
def test_actions_that_need_a_reason_are_refused_without_one(action: Action) -> None:
    policy = ChurchPolicy(widen={Role.STEWARD: frozenset({action})})
    refused = [
        user(Role.STEWARD, code=None),
        user(Role.STEWARD, code=AccessReason.OTHER),
        user(Role.STEWARD, code=AccessReason.OTHER, note="too short"),
        user(Role.STEWARD, code=AccessReason.OTHER, note="   short    \n\t     "),
    ]
    for who in refused:
        assert decide(who, action, thing(), policy).deny_reason is DenyReason.REASON_REQUIRED
    accepted = [
        user(Role.STEWARD, code=AccessReason.FIX_FAILED_GIFT),
        user(Role.STEWARD, code=AccessReason.OTHER, note=GOOD_NOTE),
        user(Role.STEWARD, code=AccessReason.OTHER, note="x" * 10),
    ]
    for who in accepted:
        assert decide(who, action, thing(), policy).allowed


def test_the_reason_is_checked_before_the_fresh_code() -> None:
    who = user(Role.STEWARD, code=None, stepped_up=False)
    assert decide(who, Action.LOOK_UP_GIVER, thing(), ChurchPolicy()).deny_reason is (
        DenyReason.REASON_REQUIRED
    )


# --- 7. A fresh authenticator code --------------------------------------------------------


@pytest.mark.parametrize("action", sorted(STEP_UP_REQUIRED))
def test_sensitive_actions_need_a_fresh_code(action: Action) -> None:
    policy = ChurchPolicy(widen={Role.OFFICER: frozenset({action})})
    stale = decide(user(Role.OFFICER, stepped_up=False), action, thing(), policy)
    assert stale.deny_reason is DenyReason.STEP_UP_REQUIRED
    assert decide(user(Role.OFFICER), action, thing(), policy).allowed


# --- Redaction ----------------------------------------------------------------------------


def test_only_the_steward_role_holding_the_action_sees_who_a_giver_is() -> None:
    policy = ChurchPolicy(widen={Role.LEADER: frozenset({Action.LOOK_UP_GIVER})})
    as_leader = decide(user(Role.LEADER), Action.LOOK_UP_GIVER, thing(), policy)
    assert as_leader.allowed
    assert IDENTITY | {Field.INDIVIDUAL_AMOUNT} <= as_leader.redact
    as_steward = decide(user(Role.LEADER, Role.STEWARD), Action.LOOK_UP_GIVER, thing(), policy)
    assert as_steward.redact == frozenset()
    # A steward doing something the steward role does not hold is as blind as anyone.
    totals = decide(
        user(Role.LEADER, Role.STEWARD),
        Action.VIEW_TOTALS,
        thing(ResourceKind.TOTALS, group=9),
        policy,
    )
    assert totals.redact >= IDENTITY


def test_a_church_export_includes_names_only_when_given_to_the_steward() -> None:
    to_officer = ChurchPolicy(widen={Role.OFFICER: frozenset({Action.EXPORT_CHURCH_DATA})})
    decision = decide(user(Role.OFFICER), Action.EXPORT_CHURCH_DATA, thing(), to_officer)
    assert decision.allowed
    assert decision.redact >= IDENTITY
    to_steward = ChurchPolicy(widen={Role.STEWARD: frozenset({Action.EXPORT_CHURCH_DATA})})
    decision = decide(user(Role.STEWARD), Action.EXPORT_CHURCH_DATA, thing(), to_steward)
    assert decision.redact == frozenset()


@pytest.mark.parametrize(
    ("group", "threshold", "hidden"),
    [
        (None, 3, True),  # nobody said how many: hidden
        (0, 3, True),
        (1, 3, True),
        (2, 3, True),
        (3, 3, False),
        (4, 5, True),
        (5, 5, False),
        (-1, 3, True),
    ],
)
def test_a_total_from_a_small_group_is_withheld(
    group: int | None, threshold: int, hidden: bool
) -> None:
    policy = ChurchPolicy(small_group_threshold=threshold)
    decision = decide(
        user(Role.LEADER), Action.VIEW_TOTALS, thing(ResourceKind.TOTALS, group=group), policy
    )
    assert decision.allowed
    assert (Field.TOTAL_FIGURE in decision.redact) is hidden


def test_a_group_size_on_something_that_is_not_a_total_does_not_hide_it() -> None:
    decision = decide(
        user(Role.BOOKKEEPER), Action.VIEW_DEPOSITS, thing(ResourceKind.DEPOSIT, group=1),
        ChurchPolicy(),
    )  # fmt: skip
    assert Field.TOTAL_FIGURE not in decision.redact


# --- Properties over everything -----------------------------------------------------------

churches = st.sampled_from([CHURCH, OTHER_CHURCH])
givers = st.sampled_from([ME, SOMEONE])
action_sets = st.frozensets(st.sampled_from(list(Action)), max_size=4)
church_roles = [r for r in Role if r is not Role.GIVER]


@st.composite
def policies(draw: st.DrawFn) -> ChurchPolicy:
    widen = draw(st.dictionaries(st.sampled_from(church_roles), action_sets, max_size=3))
    narrow = draw(st.dictionaries(st.sampled_from(list(Role)), action_sets, max_size=3))
    if Role.OFFICER in narrow:  # decision 18: the floor cannot be narrowed away
        narrow[Role.OFFICER] = narrow[Role.OFFICER] - POLICY_FLOOR
    own = draw(st.frozensets(st.sampled_from(sorted(OWN_RECORD_ACTIONS))))
    return ChurchPolicy(
        widen={**widen, Role.GIVER: own},
        narrow=narrow,
        reviewer_enabled=draw(st.booleans()),
        small_group_threshold=draw(st.integers(3, 10)),
    )


@st.composite
def principals(draw: st.DrawFn) -> Principal:
    kind = draw(st.sampled_from(list(PrincipalKind)))
    code = draw(st.none() | st.sampled_from(list(AccessReason)))
    note = draw(st.none() | st.text(max_size=20)) if code is not None else None
    common = {
        "tenant_id": draw(st.none() | churches),
        "stepped_up": draw(st.booleans()),
        "reason_code": code,
        "reason_note": note,
    }
    if kind is PrincipalKind.GIVER:
        return Principal(kind=kind, giver_id=draw(givers), roles=frozenset({Role.GIVER}), **common)  # type: ignore[arg-type]
    if kind is PrincipalKind.USER:
        roles = draw(st.frozensets(st.sampled_from(church_roles)))
        return Principal(kind=kind, user_id=USER, roles=roles, **common)  # type: ignore[arg-type]
    label = "worker" if kind in {PrincipalKind.SYSTEM, PrincipalKind.OPERATOR} else None
    return Principal(kind=kind, label=label, **common)  # type: ignore[arg-type]


resources = st.builds(
    Resource,
    kind=st.sampled_from(list(ResourceKind)),
    tenant_id=churches,
    owner_giver_id=st.none() | givers,
    group_size=st.none() | st.integers(-1, 20),
)


@settings(suppress_health_check=[HealthCheck.too_slow])  # a busy machine; the cases are cheap
@given(principals(), st.sampled_from(list(Action)), resources, policies())
def test_nobody_but_the_giver_and_the_steward_ever_sees_who_gave_what(
    who: Principal, action: Action, resource: Resource, policy: ChurchPolicy
) -> None:
    decision = decide(who, action, resource, policy)
    if not decision.allowed:
        return
    assert who.tenant_id == resource.tenant_id
    if who.kind is PrincipalKind.SYSTEM:
        assert action is Action.SEND_MESSAGE
        return
    assert action is not Action.SEND_MESSAGE
    shows_name = Field.GIVER_NAME not in decision.redact
    shows_amount = Field.INDIVIDUAL_AMOUNT not in decision.redact
    own = action in OWN_RECORD_ACTIONS and who.giver_id == resource.owner_giver_id
    steward = Role.STEWARD in roles_holding(who, action, policy)
    if shows_name:
        assert own or steward
    if shows_amount:
        assert own or steward or action is Action.VIEW_DEPOSITS
    if resource.kind is ResourceKind.TOTALS and (
        resource.group_size is None or resource.group_size < policy.small_group_threshold
    ):
        assert Field.TOTAL_FIGURE in decision.redact
    assert decision.must_audit == (action not in OWN_RECORD_ACTIONS)
