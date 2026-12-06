# SPDX-License-Identifier: AGPL-3.0-or-later
"""The remaining contracts: status machine, retry rules, sealing format, policy, audit, email."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta, timezone

import pytest

from giving.contracts.audit import (
    HASH_DOMAIN,
    ZERO_HASH,
    SubjectRef,
    audit_hash,
    audit_payload,
    canonical_json,
    format_instant,
)
from giving.contracts.authz import (
    AUDITED,
    CHURCH_ROLES,
    DEFAULT_PERMISSIONS,
    OWN_RECORD_ACTIONS,
    REASON_REQUIRED,
    STEP_UP_REQUIRED,
    Action,
    ChurchPolicy,
    Decision,
    DenyReason,
    Effect,
    Principal,
    PrincipalKind,
    Role,
    TotalsCadence,
)
from giving.contracts.email import OutgoingEmail, TemplateKind
from giving.contracts.ledger import (
    ADJUSTMENT_SIGN,
    GIFT_FINAL,
    GIFT_TRANSITIONS,
    AdjustmentKind,
    GiftStatus,
    gift_transition_allowed,
    idempotency_key_for,
)
from giving.contracts.provider import FailureCode, MethodKind
from giving.contracts.reasons import AccessReason
from giving.contracts.scheduler import (
    BLOCKS_PAYMENT_METHOD,
    CATCH_UP_MISSED_GIFTS,
    RETRY_RULES,
    next_retry_in_days,
)
from giving.contracts.vault import (
    IndexPurpose,
    Sealed,
    SealPurpose,
    WrappedKey,
    aad_for,
    index_message,
    normalize_for_index,
)
from giving.core.errors import InvalidInput
from giving.core.ids import GiftId, GiverId, OutboxEmailId, TenantId, UserId
from tests.fixtures.strict import allowed_decision

TENANT = TenantId(uuid.UUID("11111111-2222-4333-8444-555555555555"))
GIVER = GiverId(uuid.UUID("66666666-7777-4888-9999-000000000000"))

# --- ledger ---------------------------------------------------------------------------------


def test_nothing_leaves_a_final_status_and_nothing_stays_put() -> None:
    for current, new in GIFT_TRANSITIONS:
        assert current not in GIFT_FINAL
        assert current != new
        assert new != GiftStatus.CREATED
    assert gift_transition_allowed(GiftStatus.CREATED, GiftStatus.PENDING)
    assert not gift_transition_allowed(GiftStatus.SUCCEEDED, GiftStatus.FAILED)


def test_every_status_except_created_can_be_reached() -> None:
    reached = {new for _, new in GIFT_TRANSITIONS}
    assert reached == set(GiftStatus) - {GiftStatus.CREATED}


def test_the_idempotency_key_is_derived_from_gift_and_attempt_number() -> None:
    gift = GiftId(uuid.UUID("12345678-1234-4234-8234-123456789012"))
    assert idempotency_key_for(gift, 2) == "gift-12345678-1234-4234-8234-123456789012-attempt-2"
    for bad in (0, -1, True):
        with pytest.raises(InvalidInput):
            idempotency_key_for(gift, bad)


def test_adjustment_signs_cover_every_kind() -> None:
    assert set(ADJUSTMENT_SIGN) == set(AdjustmentKind)
    assert ADJUSTMENT_SIGN[AdjustmentKind.DISPUTE_REVERSAL] == 1


# --- scheduler ------------------------------------------------------------------------------


def test_bank_gifts_retry_only_for_insufficient_funds_at_most_twice() -> None:
    bank = RETRY_RULES[MethodKind.BANK]
    assert bank.retry_on == {FailureCode.INSUFFICIENT_FUNDS}
    assert bank.max_retries == 2
    assert next_retry_in_days(MethodKind.BANK, FailureCode.INSUFFICIENT_FUNDS, 1) == 3
    assert next_retry_in_days(MethodKind.BANK, FailureCode.INSUFFICIENT_FUNDS, 2) == 5
    assert next_retry_in_days(MethodKind.BANK, FailureCode.INSUFFICIENT_FUNDS, 3) is None
    assert next_retry_in_days(MethodKind.BANK, FailureCode.GENERIC_DECLINE, 1) is None


def test_cards_retry_only_soft_declines_a_few_times() -> None:
    assert next_retry_in_days(MethodKind.CARD, FailureCode.DO_NOT_HONOR, 1) == 1
    assert next_retry_in_days(MethodKind.CARD, FailureCode.DO_NOT_HONOR, 3) == 5
    assert next_retry_in_days(MethodKind.CARD, FailureCode.DO_NOT_HONOR, 4) is None
    assert next_retry_in_days(MethodKind.CARD, FailureCode.DO_NOT_HONOR, 0) is None


@pytest.mark.parametrize("code", sorted(BLOCKS_PAYMENT_METHOD))
def test_stop_revoked_closed_and_unauthorized_are_never_retried(code: FailureCode) -> None:
    for kind in MethodKind:
        assert next_retry_in_days(kind, code, 1) is None
        assert code not in RETRY_RULES[kind].retry_on


def test_missed_gifts_are_never_caught_up() -> None:
    assert CATCH_UP_MISSED_GIFTS is False


# --- vault ----------------------------------------------------------------------------------


def test_sealed_values_round_trip_through_the_storage_format() -> None:
    sealed = Sealed(key_version=7, nonce=bytes(range(12)), ciphertext=b"x" * 20)
    encoded = sealed.encode()
    assert encoded[0] == 1
    assert encoded[1:5] == (7).to_bytes(4, "big")
    assert Sealed.decode(encoded) == sealed
    assert "x" not in repr(sealed)


@pytest.mark.parametrize(
    "data",
    [b"", b"\x02" + bytes(40), b"\x01" + bytes(10)],
)
def test_garbage_is_not_a_sealed_value(data: bytes) -> None:
    with pytest.raises(InvalidInput):
        Sealed.decode(data)


@pytest.mark.parametrize(
    "fields",
    [
        {"key_version": 0, "nonce": bytes(12), "ciphertext": bytes(16)},
        {"key_version": 1, "nonce": bytes(11), "ciphertext": bytes(16)},
        {"key_version": 1, "nonce": bytes(12), "ciphertext": bytes(15)},
    ],
)
def test_malformed_sealed_values_are_refused(fields: dict[str, object]) -> None:
    with pytest.raises(InvalidInput):
        Sealed(**fields)  # type: ignore[arg-type]


def test_the_associated_data_binds_church_purpose_and_version() -> None:
    aad = aad_for(TENANT, SealPurpose.GIVER_IDENTITY, 3)
    assert aad == f"giving-seal-v1|{TENANT}|giver.identity|3".encode()
    assert aad != aad_for(TENANT, SealPurpose.USER_IDENTITY, 3)


def test_blind_index_input_is_normalized() -> None:
    assert normalize_for_index("  Giver001@Example.TEST ") == "giver001@example.test"
    assert index_message(IndexPurpose.GIVER_EMAIL, "Giver001@Example.TEST") == (
        b"giver.email|giver001@example.test"
    )


def test_wrapped_keys_hide_their_blob() -> None:
    assert "secret" not in repr(WrappedKey("local", 1, b"secret-bytes"))


# --- authz ----------------------------------------------------------------------------------


def test_the_default_table_matches_plan_part_5_3() -> None:
    assert set(DEFAULT_PERMISSIONS) == set(Role)
    assert DEFAULT_PERMISSIONS[Role.GIVER] == OWN_RECORD_ACTIONS
    assert DEFAULT_PERMISSIONS[Role.LEADER] == {Action.VIEW_TOTALS}
    individual = {Action.LOOK_UP_GIVER, Action.RESEND_STATEMENT, Action.EXPORT_CHURCH_DATA}
    for role, actions in DEFAULT_PERMISSIONS.items():
        if role is not Role.STEWARD:
            assert not actions & individual, role
    assert Action.EXPORT_CHURCH_DATA not in set().union(*DEFAULT_PERMISSIONS.values())
    assert REASON_REQUIRED <= STEP_UP_REQUIRED
    assert not AUDITED & OWN_RECORD_ACTIONS
    assert Role.GIVER not in CHURCH_ROLES


def test_a_policy_widens_and_narrows_role_by_role() -> None:
    policy = ChurchPolicy(
        widen={Role.LEADER: frozenset({Action.VIEW_DEPOSITS})},
        narrow={Role.OFFICER: frozenset({Action.MANAGE_FUNDS})},
    )
    assert policy.permissions(Role.LEADER) == {Action.VIEW_TOTALS, Action.VIEW_DEPOSITS}
    assert Action.MANAGE_FUNDS not in policy.permissions(Role.OFFICER)
    assert ChurchPolicy.from_json(policy.to_json()) == policy
    with pytest.raises(InvalidInput):  # strict: every key, no other (contract-gaps 56)
        ChurchPolicy.from_json({})
    with pytest.raises(InvalidInput):
        ChurchPolicy.from_json({**ChurchPolicy().to_json(), "extra": 1})
    with pytest.raises(TypeError):  # immutable once made (contract-gaps 56)
        policy.widen[Role.GIVER] = frozenset()  # type: ignore[index]
    assert json.dumps(policy.to_json())  # plain JSON


def test_the_totals_cadence_is_stored_only_when_not_the_default() -> None:
    """Fix-round-2 C1: monthly by default, written only when per deposit, so a policy with
    the default is exactly what the program before migration 0007 wrote and reads."""
    default = ChurchPolicy()
    assert default.totals_cadence is TotalsCadence.MONTHLY
    assert "totals_cadence" not in default.to_json()
    often = ChurchPolicy(totals_cadence=TotalsCadence.PER_DEPOSIT)
    assert often.to_json()["totals_cadence"] == "per_deposit"
    assert often.to_json()["version"] == 1
    assert ChurchPolicy.from_json(often.to_json()) == often
    assert ChurchPolicy.from_json(default.to_json()) == default
    spelled = {**default.to_json(), "totals_cadence": "monthly"}
    assert ChurchPolicy.from_json(spelled) == default
    for wrong in ("daily", 1, True, None):
        with pytest.raises(InvalidInput):
            ChurchPolicy.from_json({**default.to_json(), "totals_cadence": wrong})


@pytest.mark.parametrize(
    "fields",
    [
        {"widen": {Role.GIVER: frozenset({Action.VIEW_TOTALS})}},
        # decision 18: officers always keep settings, the off switch and roles
        {"narrow": {Role.OFFICER: frozenset({Action.MANAGE_SETTINGS})}},
        {"narrow": {Role.OFFICER: frozenset({Action.OPERATE_SWITCHES})}},
        {"narrow": {Role.OFFICER: frozenset({Action.MANAGE_USERS})}},
        {"small_group_threshold": 0},
        {"small_group_threshold": 2},
        {"small_group_threshold": 101},
        {"signoffs_required": 0},
        {"signoffs_required": 6},
    ],
)
def test_impossible_policies_are_refused(fields: dict[str, object]) -> None:
    with pytest.raises(InvalidInput):
        ChurchPolicy(**fields)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "data",
    [
        {"version": 2},
        {"widen": []},
        {"widen": {"pastor": ["view_totals"]}},
        {"narrow": {"leader": ["see_everything"]}},
        {"reviewer_enabled": "yes"},
        {"small_group_threshold": "3"},
        {"signoffs_required": True},
        {**ChurchPolicy().to_json(), "version": 2},
        {**ChurchPolicy().to_json(), "version": True},
    ],
)
def test_bad_policy_json_is_refused(data: dict[str, object]) -> None:
    with pytest.raises(InvalidInput):
        ChurchPolicy.from_json(data)


def test_principals_are_consistent() -> None:
    giver = Principal(PrincipalKind.GIVER, TENANT, giver_id=GIVER, roles=frozenset({Role.GIVER}))
    assert giver.actor_id == str(GIVER)
    user_id = UserId(uuid.uuid4())
    officer = Principal(
        PrincipalKind.USER, TENANT, user_id=user_id, roles=frozenset({Role.OFFICER})
    )
    assert officer.actor_id == str(user_id)
    system = Principal(PrincipalKind.SYSTEM, TENANT, label="scheduler")
    assert system.actor_id == "scheduler"
    steward = Principal(
        PrincipalKind.USER,
        TENANT,
        user_id=user_id,
        roles=frozenset({Role.STEWARD}),
        reason_code=AccessReason.OTHER,
        reason_note="Test Giver 001 asked about a gift",
    )
    assert "Test Giver" not in repr(steward)
    assert Principal(PrincipalKind.ANONYMOUS, TENANT).actor_id == "anonymous"


@pytest.mark.parametrize(
    "fields",
    [
        {"kind": PrincipalKind.GIVER},
        {"kind": PrincipalKind.USER, "giver_id": GIVER},
        {"kind": PrincipalKind.ANONYMOUS, "user_id": GIVER},
        {"kind": PrincipalKind.GIVER, "giver_id": GIVER, "roles": frozenset({Role.OFFICER})},
        {"kind": PrincipalKind.USER, "user_id": GIVER, "roles": frozenset({Role.GIVER})},
        {"kind": PrincipalKind.ANONYMOUS, "roles": frozenset({Role.LEADER})},
        {"kind": PrincipalKind.SYSTEM},
        {"kind": PrincipalKind.SYSTEM, "label": "Test Officer 001"},
        {"kind": PrincipalKind.ANONYMOUS, "reason_note": "no code given"},
    ],
)
def test_inconsistent_principals_are_refused(fields: dict[str, object]) -> None:
    with pytest.raises(InvalidInput):
        Principal(tenant_id=TENANT, **fields)  # type: ignore[arg-type]


def test_a_decision_says_why_exactly_when_it_denies() -> None:
    assert allowed_decision().allowed
    with pytest.raises(InvalidInput):
        Decision(Effect.ALLOW)  # only authz mints an allowing decision (decision 14)
    assert not Decision(Effect.DENY, deny_reason=DenyReason.NOT_OWNER).allowed
    with pytest.raises(InvalidInput):
        Decision(Effect.DENY)
    with pytest.raises(InvalidInput):
        Decision(Effect.ALLOW, deny_reason=DenyReason.NOT_OWNER)


# --- audit ----------------------------------------------------------------------------------


def test_canonical_json_is_sorted_compact_and_ascii() -> None:
    assert canonical_json({"b": 1, "a": ["é", None, True]}) == ('{"a":["\\u00e9",null,true],"b":1}')


def _nested(depth: int) -> object:
    value: object = 1
    for _ in range(depth):
        value = [value]
    return value


@pytest.mark.parametrize(
    "value",
    [1.5, {1: "x"}, {"Name": 1}, object(), _nested(25), "Test Giver 001", "giver001@example.test"],
)
def test_canonical_json_refuses_floats_odd_keys_and_deep_nesting(value: object) -> None:
    with pytest.raises(InvalidInput):
        canonical_json({"v": value})  # type: ignore[dict-item]


def test_the_audit_hash_follows_the_documented_layout() -> None:
    when = datetime(2026, 12, 31, 23, 59, 59, 5, tzinfo=UTC)
    payload = audit_payload(
        tenant_id=TENANT,
        seq=1,
        occurred_at=when,
        actor_kind="system",
        actor_id="tests",
        action="test.write",
        subject_kind="church",
        subject_id="c",
        reason_code="other",
        reason_sealed=b"\x01\xab",
        data_json="{}",
    )

    def field(text: str) -> bytes:
        return len(text.encode()).to_bytes(4, "big") + text.encode()

    expected = (
        field(str(TENANT))
        + (1).to_bytes(8, "big")
        + field("2026-12-31T23:59:59.000005Z")
        + field("system")
        + field("tests")
        + field("test.write")
        + field("church")
        + field("c")
        + field("other")
        + field("01ab")
        + field("{}")
    )
    assert payload == expected
    assert (
        audit_hash(ZERO_HASH, payload) == hashlib.sha256(HASH_DOMAIN + ZERO_HASH + payload).digest()
    )
    with pytest.raises(InvalidInput):
        audit_hash(b"short", payload)


def test_instants_are_formatted_in_utc_and_must_be_aware() -> None:
    eastern = timezone(timedelta(hours=-5))
    assert format_instant(datetime(2026, 12, 31, 19, 0, tzinfo=eastern)) == (
        "2027-01-01T00:00:00.000000Z"
    )
    with pytest.raises(InvalidInput):
        format_instant(datetime(2026, 1, 1))  # noqa: DTZ001


def test_a_subject_names_a_kind_and_our_id() -> None:
    assert SubjectRef("giver", str(GIVER)).id == str(GIVER)


@pytest.mark.parametrize(
    ("kind", "ident"),
    [("Giver", "g"), ("giver", ""), ("giver", "x" * 201), ("giver", "Test Giver 001")],
)
def test_bad_subjects_are_refused(kind: str, ident: str) -> None:
    with pytest.raises(InvalidInput):
        SubjectRef(kind, ident)


# --- email ----------------------------------------------------------------------------------


def email(**changes: object) -> OutgoingEmail:
    fields: dict[str, object] = {
        "outbox_id": OutboxEmailId(uuid.uuid4()),
        "tenant_id": TENANT,
        "kind": TemplateKind.GIFT_RECEIPT,
        "template_version": "draft-1",
        "dedupe_key": "receipt:1",
        "to_address": "giver001@example.test",
        "subject": "DRAFT Thank you",
        "text_body": "Test Giver 001 gave $50.00",
    }
    fields.update(changes)
    return OutgoingEmail(**fields)  # type: ignore[arg-type]


def test_an_outgoing_email_never_shows_its_address_or_body_in_repr() -> None:
    text = repr(email())
    assert "giver001" not in text
    assert "Test Giver" not in text
    assert "$50" not in text


@pytest.mark.parametrize(
    "changes",
    [
        {"to_address": "no-at-sign"},
        {"to_address": "a@example.test\r\nBcc: x@example.test"},
        {"subject": "two\nlines"},
        {"dedupe_key": ""},
        {"template_version": ""},
    ],
)
def test_bad_emails_are_refused(changes: dict[str, object]) -> None:
    with pytest.raises(InvalidInput):
        email(**changes)


def test_an_operations_job_lock_is_named_by_the_job() -> None:
    """``lock_text_for_job`` (I1): one lock per job, across churches; names only."""
    from giving.contracts.scheduler import LockName, lock_text_for_job
    from giving.core.errors import InvalidInput

    assert lock_text_for_job("daily_run") == f"{LockName.OPS_JOB.value}:daily_run"
    for bad in ("", "Daily", "daily run", "daily-run"):
        with pytest.raises(InvalidInput):
            lock_text_for_job(bad)
