# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every status vocabulary in contracts/ equals the database CHECK list it describes."""

from __future__ import annotations

import re
from enum import StrEnum

import pytest

from giving.contracts import authz, email, ledger, provider, reasons, states, stuck
from giving.db.pool import Conn

# (table, column) -> the enumeration its CHECK constraint must equal
VOCABULARIES: dict[tuple[str, str], type[StrEnum] | frozenset[str]] = {
    ("tenants", "status"): states.TenantStatus,
    ("service_switches", "name"): states.GlobalSwitch,
    ("tenant_keys", "kind"): states.DataKeyKind,
    ("provider_accounts", "processor"): states.ProcessorName,
    ("provider_accounts", "mode"): states.ProviderMode,
    ("provider_accounts", "status"): states.ProviderAccountStatus,
    ("funds", "status"): ledger.FundStatus,
    ("givers", "status"): ledger.GiverStatus,
    ("payment_methods", "kind"): provider.MethodKind,
    ("payment_methods", "funding"): provider.Funding,
    ("payment_methods", "status"): ledger.PaymentMethodStatus,
    ("authorizations", "kind"): ledger.AuthorizationKind,
    ("schedules", "cadence"): ledger.Cadence,
    ("schedules", "status"): ledger.ScheduleStatus,
    ("gifts", "status"): ledger.GiftStatus,
    ("gifts", "method_kind"): provider.MethodKind,
    ("gift_attempts", "status"): ledger.AttemptStatus,
    ("gift_events", "from_status"): ledger.GiftStatus,
    ("gift_events", "to_status"): ledger.GiftStatus,
    ("adjustments", "kind"): ledger.AdjustmentKind,
    ("provider_events", "object_kind"): provider.ProviderObjectKind,
    ("provider_events", "outcome"): states.ProviderEventOutcome,
    ("payouts", "processor_status"): provider.PayoutStatus,
    ("payouts", "reconcile_status"): states.ReconcileStatus,
    ("payout_lines", "category"): provider.PayoutLineCategory,
    ("users", "status"): states.UserStatus,
    ("user_roles", "role"): frozenset(r.value for r in authz.CHURCH_ROLES),
    ("login_tokens", "purpose"): states.LoginPurpose,
    ("sessions", "subject_kind"): states.SubjectKind,
    ("audit_log", "actor_kind"): authz.PrincipalKind,
    ("outbox_emails", "kind"): email.TemplateKind,
    ("outbox_emails", "status"): email.OutboxStatus,
    ("rate_check", "state"): states.RateState,
    ("scheduler_runs", "outcome"): states.SchedulerRunOutcome,
    ("service_switches", "reason_code"): reasons.SwitchReason,
    ("payment_methods", "card_brand"): provider.CardBrand,
    ("authorizations", "revoked_reason_code"): reasons.RevocationReason,
    ("gifts", "funding"): provider.Funding,
    ("gifts", "card_brand"): provider.CardBrand,
    ("gift_attempts", "kind"): ledger.AttemptKind,
    ("gift_attempts", "failure_code"): provider.FailureCode,
    ("gift_events", "reason_code"): reasons.GiftEventReason,
    ("audit_log", "reason_code"): reasons.AccessReason,
    ("unmatched_payments", "reason_code"): reasons.UnmatchedReason,
    ("unmatched_payments", "resolution_code"): reasons.UnmatchedResolution,
    ("unmatched_payments", "status"): states.UnmatchedStatus,
    ("schedules", "method_kind"): provider.MethodKind,
    # migration 0002
    ("sign_in_requests", "kind"): states.SubjectKind,
    ("sign_in_requests", "status"): states.SignInRequestStatus,
    ("payout_lines", "ack_code"): reasons.LineAcknowledgement,
    ("payout_status_changes", "ack_code"): reasons.LineAcknowledgement,
    ("payout_status_changes", "from_status"): provider.PayoutStatus,
    ("payout_status_changes", "to_status"): provider.PayoutStatus,
    ("stuck_items", "kind"): stuck.StuckKind,
    ("stuck_items", "status"): states.StuckItemStatus,
}

# A constraint that is exactly "column IN (...)": the column's vocabulary.
_LIST = re.compile(r"^CHECK \(\((\w+) = ANY \(ARRAY\[(.*)\]\)\)\)$")


def check_lists(conn: Conn, table: str) -> dict[str, set[str]]:
    lists: dict[str, set[str]] = {}
    for (definition,) in conn.execute(
        "select pg_get_constraintdef(oid) from pg_constraint"
        " where conrelid = %s::regclass and contype = 'c'",
        (f"public.{table}",),
    ):
        match = _LIST.match(definition)
        if match:
            column, values = match.groups()
            assert column not in lists, f"two vocabularies for {table}.{column}"
            lists[column] = set(re.findall(r"'([^']*)'::text", values))
    return lists


@pytest.mark.parametrize(("table", "column"), sorted(VOCABULARIES), ids=lambda v: str(v))
def test_the_check_constraint_equals_the_contract(
    owner_conn: Conn, table: str, column: str
) -> None:
    vocabulary = VOCABULARIES[(table, column)]
    expected = (
        set(vocabulary) if isinstance(vocabulary, frozenset) else {v.value for v in vocabulary}
    )
    assert check_lists(owner_conn, table).get(column) == expected
