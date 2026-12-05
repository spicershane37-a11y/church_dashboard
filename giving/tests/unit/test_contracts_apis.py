# SPDX-License-Identifier: AGPL-3.0-or-later
"""The rules written as code in the cross-package contracts (decisions D25, D28, D32;
review B1, B9, H6)."""

from __future__ import annotations

import inspect
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest

from giving import contracts
from giving.contracts.auth import NewSession
from giving.contracts.authz import (
    AUDITED,
    DEFAULT_PERMISSIONS,
    SYSTEM_ACTIONS,
    Action,
)
from giving.contracts.checkout import GiftRequest
from giving.contracts.common import PageRequest, decode_cursor, encode_cursor
from giving.contracts.email import (
    DEDUPE_PARTS,
    TEMPLATE_PARAMS,
    Recipient,
    RecipientKind,
    TemplateKind,
    check_params,
    dedupe_key_for,
)
from giving.contracts.fake_provider import ChargeScript, Scenario
from giving.contracts.givers import GiverIdentity
from giving.contracts.ledger import AttemptOutcome, AttemptStatus, NewGift, effective_date_for
from giving.contracts.provider import (
    DEFAULT_REPLAY_WINDOW,
    NEEDS_PERSON_AFTER,
    FailureCode,
    Funding,
    LookupResult,
    MethodKind,
    PaymentLookup,
    PaymentMethodState,
    PaymentState,
    PaymentStatus,
    Resolution,
    ResolverAction,
    resolve_lookup,
    resolver_action,
    saved_charge_description,
    setup_idempotency_key_for,
)
from giving.contracts.ratelimit import RATE_LIMITS, LimitPurpose, window_start
from giving.contracts.scheduler import LockName, lock_text
from giving.contracts.settings import STANDARD_BANK_RATE
from giving.contracts.states import GlobalSwitch, SubjectKind
from giving.contracts.tenancy import Switches
from giving.core.errors import InvalidInput
from giving.core.ids import FundId, GiverId, ProviderAccountId, ScheduleId, SessionId, TenantId
from giving.core.money import Cents

NOW = datetime(2027, 3, 10, 12, 0, tzinfo=UTC)
TENANT = TenantId(uuid.UUID("11111111-2222-4333-8444-555555555555"))
GIVER = GiverId(uuid.UUID("66666666-7777-4888-9999-000000000000"))
FUND = FundId(uuid.UUID("22222222-7777-4888-9999-000000000000"))
ACCOUNT = ProviderAccountId(uuid.UUID("33333333-7777-4888-9999-000000000000"))

# --- B9: the unknown-outcome rule ------------------------------------------------------------


@pytest.mark.parametrize(
    ("age", "wanted", "action"),
    [
        (timedelta(minutes=1), True, ResolverAction.REPLAY),
        (timedelta(hours=19, minutes=59), True, ResolverAction.REPLAY),
        (timedelta(hours=1), False, ResolverAction.WAIT),
        (timedelta(hours=20), True, ResolverAction.LOOK_UP),
        (timedelta(days=2), False, ResolverAction.LOOK_UP),
    ],
)
def test_the_resolver_replays_only_within_the_window_and_only_a_wanted_gift(
    age: timedelta, wanted: bool, action: ResolverAction
) -> None:
    assert resolver_action(now=NOW, started_at=NOW - age, still_wanted=wanted) is action


def payment() -> PaymentState:
    return PaymentState(
        payment_ref="pi_FAKE1",
        status=PaymentStatus.SUCCEEDED,
        amount_cents=Cents(5000),
        reference="gift-1",
        attempt_reference="attempt-1",
        customer_ref="cus_FAKE1",
        payment_method_ref="pm_FAKE1",
        method_kind=MethodKind.CARD,
        created_at=NOW,
    )


@pytest.mark.parametrize(
    ("result", "age", "expected"),
    [
        (LookupResult.FOUND, timedelta(minutes=5), Resolution.PAYMENT_FOUND),
        (LookupResult.FOUND, timedelta(days=9), Resolution.PAYMENT_FOUND),
        # "Not found" proves nothing while a replay or late request could still create it.
        (LookupResult.NOT_FOUND, timedelta(hours=1), Resolution.STILL_UNKNOWN),
        (LookupResult.NOT_FOUND, DEFAULT_REPLAY_WINDOW, Resolution.NEVER_CONFIRMED),
        (LookupResult.CANNOT_TELL, timedelta(days=1), Resolution.STILL_UNKNOWN),
        (LookupResult.CANNOT_TELL, NEEDS_PERSON_AFTER, Resolution.NEEDS_PERSON),
    ],
)
def test_not_found_means_never_sent_only_after_the_window(
    result: LookupResult, age: timedelta, expected: Resolution
) -> None:
    lookup = PaymentLookup(result, payment() if result is LookupResult.FOUND else None)
    assert resolve_lookup(lookup, now=NOW, started_at=NOW - age) is expected


def test_the_resolver_rules_refuse_impossible_inputs() -> None:
    with pytest.raises(InvalidInput):
        PaymentLookup(LookupResult.FOUND)
    with pytest.raises(InvalidInput):
        PaymentLookup(LookupResult.NOT_FOUND, payment())
    for window in (timedelta(0), timedelta(hours=24)):
        with pytest.raises(InvalidInput):
            resolver_action(now=NOW, started_at=NOW, still_wanted=True, replay_window=window)
        with pytest.raises(InvalidInput):
            resolve_lookup(
                PaymentLookup(LookupResult.NOT_FOUND), now=NOW, started_at=NOW,
                replay_window=window,
            )  # fmt: skip
    with pytest.raises(InvalidInput):
        resolver_action(now=NOW.replace(tzinfo=None), started_at=NOW, still_wanted=True)


def test_charges_are_described_and_keyed_from_our_rows_only() -> None:
    assert saved_charge_description("g-1") == "Gift g-1"
    assert setup_idempotency_key_for("s-1") == "schedule-s-1-setup"


def test_a_saved_method_hides_the_bank_name() -> None:
    state = PaymentMethodState(
        payment_method_ref="pm_FAKE1",
        customer_ref="cus_FAKE1",
        kind=MethodKind.BANK,
        card_brand=None,
        bank_name="TEST BANK",
        last4="6789",
        funding=Funding.UNKNOWN,
        mandate_ref="mandate_FAKE1",
        usable=True,
    )
    assert "TEST BANK" not in repr(state)


# --- H6: one date rule -------------------------------------------------------------------------


def test_a_card_gift_counts_on_the_day_it_succeeded_and_a_bank_gift_on_the_day_it_began() -> None:
    initiated = datetime(2026, 12, 31, 22, 0, tzinfo=UTC)  # 17:00 in New York
    succeeded = datetime(2027, 1, 5, 3, 0, tzinfo=UTC)  # 22:00 on the 4th in New York
    zone = "America/New_York"
    assert effective_date_for(MethodKind.BANK, initiated, succeeded, zone) == date(2026, 12, 31)
    assert effective_date_for(MethodKind.CARD, initiated, succeeded, zone) == date(2027, 1, 4)


# --- The ledger's inputs ----------------------------------------------------------------------


def test_a_new_gift_is_consistent() -> None:
    base = {
        "giver_id": GIVER,
        "fund_id": FUND,
        "provider_account_id": ACCOUNT,
        "amount_cents": Cents(5000),
    }
    assert NewGift(**base).fee_cover_cents == 0  # type: ignore[arg-type]
    covered = {"fee_cover_cents": Cents(41), "fee_rate": STANDARD_BANK_RATE}
    NewGift(**base, **covered, method_kind=MethodKind.BANK)  # type: ignore[arg-type]
    for bad in (
        {"amount_cents": Cents(0)},
        {"fee_cover_cents": Cents(5001)},
        {"fee_cover_cents": Cents(41)},
        {"schedule_id": ScheduleId(uuid.uuid4())},
    ):
        with pytest.raises(InvalidInput):
            NewGift(**{**base, **bad})  # type: ignore[arg-type]


def test_an_attempt_outcome_is_consistent() -> None:
    AttemptOutcome(AttemptStatus.SUCCEEDED, payment_ref="pi_FAKE1")
    AttemptOutcome(AttemptStatus.FAILED, failure_code=FailureCode.GENERIC_DECLINE)
    for bad in (
        AttemptStatus.STARTED,
        AttemptStatus.FAILED,
    ):
        with pytest.raises(InvalidInput):
            AttemptOutcome(bad)
    with pytest.raises(InvalidInput):
        AttemptOutcome(AttemptStatus.SUCCEEDED, failure_code=FailureCode.OTHER)


def test_a_gift_request_keeps_the_givers_details_out_of_logs() -> None:
    request = GiftRequest(FUND, Cents(5000), "giver001@example.test", "Test Giver 001")
    assert "giver001" not in repr(request)
    assert "Test Giver" not in repr(request)
    with pytest.raises(InvalidInput):
        GiftRequest(FUND, Cents(5000), "giver001@example.test", "Test Giver 001", cover_fee=True)
    with pytest.raises(InvalidInput):
        GiftRequest(FUND, Cents(5000), "g@example.test", "Test Giver 001", start_date=date.min)


def test_secrets_and_identity_are_hidden_from_repr() -> None:
    session = NewSession(SessionId(uuid.uuid4()), SubjectKind.GIVER, NOW, "FAKE-token-value")
    assert "FAKE-token" not in repr(session)
    identity = GiverIdentity("Test Giver 001", "giver001@example.test")
    assert "Test Giver" not in repr(identity)
    assert "giver001" not in repr(identity)


# --- Pagination --------------------------------------------------------------------------------


def test_cursors_round_trip_and_garbage_is_refused() -> None:
    row = uuid.uuid4()
    cursor = decode_cursor(encode_cursor(NOW, row))
    assert (cursor.created_at, cursor.id) == (NOW, row)
    assert PageRequest(encode_cursor(NOW, row), limit=200).limit == 200
    assert PageRequest().cursor is None
    for bad in ("not-a-cursor", "!!!", encode_cursor(NOW, row)[:-6]):
        with pytest.raises(InvalidInput):
            decode_cursor(bad)
    naive = "MjAyNy0wMS0wMVQwMDowMDowMHwxMTExMTExMS0yMjIyLTQzMzMtODQ0NC01NTU1NTU1NTU1NTU="
    with pytest.raises(InvalidInput):
        decode_cursor(naive)
    with pytest.raises(InvalidInput):
        encode_cursor(NOW.replace(tzinfo=None), row)
    for limit in (0, 201, True):
        with pytest.raises(InvalidInput):
            PageRequest(limit=limit)  # type: ignore[arg-type]


# --- Email -------------------------------------------------------------------------------------


def test_every_template_kind_has_its_parameters_and_its_key() -> None:
    assert set(TEMPLATE_PARAMS) == set(TemplateKind) == set(DEDUPE_PARTS)
    for kind in TemplateKind:
        assert set(DEDUPE_PARTS[kind]) <= TEMPLATE_PARAMS[kind], kind


def test_dedupe_keys_are_built_from_ids_and_codes_only() -> None:
    gift = uuid.uuid4()
    assert dedupe_key_for(TemplateKind.GIFT_RECEIPT, {"gift_id": gift}) == f"gift_receipt:{gift}"
    key = dedupe_key_for(
        TemplateKind.OFFICER_ALERT,
        {"alert": "deposit_mismatch", "subject_id": "po_FAKE1", "day": "2027-01-02"},
    )
    assert key == "officer_alert:deposit_mismatch:po_FAKE1:2027-01-02"
    for params in ({}, {"gift_id": "giver001@example.test"}, {"gift_id": "Test Giver"}):
        with pytest.raises(InvalidInput):
            dedupe_key_for(TemplateKind.GIFT_RECEIPT, params)
    check_params(TemplateKind.GIFT_RECEIPT, {"gift_id": "g"})
    with pytest.raises(InvalidInput):
        check_params(TemplateKind.GIFT_RECEIPT, {"gift_id": "g", "name": "Test Giver 001"})


def test_recipients_are_consistent() -> None:
    assert Recipient(RecipientKind.OFFICERS).giver_id is None
    assert Recipient(RecipientKind.GIVER, giver_id=GIVER).giver_id == GIVER
    for bad in (
        {"kind": RecipientKind.GIVER},
        {"kind": RecipientKind.USER, "giver_id": GIVER},
        {"kind": RecipientKind.OFFICERS, "user_id": GIVER},
    ):
        with pytest.raises(InvalidInput):
            Recipient(**bad)  # type: ignore[arg-type]


# --- Switches, locks, limits, authz -----------------------------------------------------------


def test_switches_read_by_name() -> None:
    switches = Switches(all_giving_off=True, recurring_runs_off=False)
    assert switches.is_off(GlobalSwitch.ALL_GIVING)
    assert not switches.is_off(GlobalSwitch.RECURRING_RUNS)


def test_job_locks_are_per_church_and_never_the_databases_own() -> None:
    assert lock_text(LockName.SCHEDULER, TENANT) == f"giving.scheduler:{TENANT}"
    for name in (LockName.AUDIT_LOG, LockName.PAYOUTS):
        with pytest.raises(InvalidInput):
            lock_text(name, TENANT)


def test_rate_limit_windows_are_fixed() -> None:
    limit = RATE_LIMITS[LimitPurpose.TOTP_PER_USER]
    start = window_start(NOW + timedelta(minutes=7, seconds=3), limit.window)
    assert start == NOW
    assert set(RATE_LIMITS) == set(LimitPurpose)
    with pytest.raises(InvalidInput):
        window_start(NOW.replace(tzinfo=None), limit.window)
    with pytest.raises(InvalidInput):
        window_start(NOW, timedelta(0))


def test_only_the_program_may_send_messages() -> None:
    assert {Action.SEND_MESSAGE} == SYSTEM_ACTIONS
    assert not SYSTEM_ACTIONS & AUDITED
    for actions in DEFAULT_PERMISSIONS.values():
        assert not actions & SYSTEM_ACTIONS


def test_a_charge_script_names_a_failure_exactly_when_it_fails() -> None:
    assert ChargeScript().scenario is Scenario.SUCCEED
    ChargeScript(Scenario.DECLINE, FailureCode.INSUFFICIENT_FUNDS)
    with pytest.raises(InvalidInput):
        ChargeScript(Scenario.BANK_FAILS)
    with pytest.raises(InvalidInput):
        ChargeScript(Scenario.SUCCEED, FailureCode.OTHER)


def test_every_contract_module_is_listed_in_the_package_docstring() -> None:
    modules = {
        name
        for name, member in inspect.getmembers(contracts)
        if inspect.ismodule(member) and member.__name__.startswith("giving.contracts.")
    }
    import pkgutil

    names = {m.name for m in pkgutil.iter_modules(contracts.__path__)}
    assert modules <= names
    doc = contracts.__doc__ or ""
    for name in names:
        assert f"``{name}``" in doc, name
