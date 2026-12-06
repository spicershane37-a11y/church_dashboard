# SPDX-License-Identifier: AGPL-3.0-or-later
"""giving_app has exactly the privileges each table needs, and no more (D9, S1, S14)."""

from __future__ import annotations

import psycopg

from tests.conftest import TestDatabase

S, INS, U, D = "SELECT", "INSERT", "UPDATE", "DELETE"
ALL_COLUMNS = "*"

# table -> (table-level privileges, columns giving_app may UPDATE: "*" for all, or a set)
EXPECTED: dict[str, tuple[set[str], str | set[str]]] = {
    "schema_migrations": ({S}, set()),
    "tenants": ({S}, {"display_name", "updated_at"}),
    "service_switches": ({S}, {"is_off", "reason_code", "changed_at", "changed_by"}),
    "tenant_settings": (
        {S},
        {
            "time_zone",
            "profile",
            # "policy": revoked by migration 0009 (fix A; R2 F2), written by policy_set/decide
            "features",
            "fee_rates",
            "limits",
            "giving_enabled",
            "recurring_paused",
            "updated_at",
            "mail_paused",  # migration 0004
            "contact_change",  # migration 0013: the contact address's row MAC
            "contact_mac",
            "policy_set_by",  # migration 0015: the policy's row MAC and where it came from
            "policy_mac",
        },
    ),
    "tenant_keys": ({S, INS}, {"retired_at", "wrapped_key", "kek_id", "kek_version"}),
    "provider_accounts": ({S, INS, U}, ALL_COLUMNS),
    "funds": ({S, INS, U}, ALL_COLUMNS),
    "givers": ({S, INS, U}, ALL_COLUMNS),
    "payment_methods": ({S, INS, U}, ALL_COLUMNS),
    "authorizations": ({S, INS}, {"payment_method_id", "revoked_at", "revoked_reason_code"}),
    "schedules": ({S, INS, U}, ALL_COLUMNS),
    "gifts": ({S, INS, U}, ALL_COLUMNS),
    "gift_attempts": ({S, INS, U}, ALL_COLUMNS),
    "gift_events": ({S, INS}, set()),
    "adjustments": ({S, INS}, set()),
    "provider_events": ({S, INS, U}, ALL_COLUMNS),
    "payouts": ({S, INS, U}, ALL_COLUMNS),
    "payout_lines": (
        {S, INS},
        {"gift_id", "adjustment_id", "ack_code", "ack_note_sealed", "ack_by", "ack_at"},
    ),
    "month_signoffs": ({S, INS}, set()),
    "users": ({S, INS, U}, ALL_COLUMNS),
    "user_roles": ({S}, set()),  # written only by role_grant/role_remove (decision 16)
    "login_tokens": ({S, INS, D}, {"used_at"}),
    "sessions": (
        {S, INS, D},
        {
            "last_seen_at",
            "stepped_up_at",
            "revoked_at",
            "expires_at",
            "code_confirmed_at",
            "row_mac",
        },  # row_mac: migration 0013 (set once, a trigger)
    ),
    "audit_log": ({S}, set()),  # appended only by append_audit (decision 17)
    "outbox_emails": (
        {S, INS},
        # recipient_sealed: migration 0003 (wiped for an erased giver, or re-sealed; a
        # trigger allows nothing else)
        {
            "status",
            "tries",
            "last_error_code",
            "send_after",
            "sent_at",
            "params_sealed",
            "recipient_sealed",
            "row_mac",  # migration 0013 (set once, a trigger)
        },
    ),
    "statements": ({S, INS}, {"sent_at", "delivery", "outbox_email_id"}),
    "rate_buckets_global": ({S, INS, U, D}, ALL_COLUMNS),
    "rate_check": (
        {S},
        {
            "state",
            "applied_on",
            "approved_on",
            "verified_on",
            "expected_card_pct_bp",
            "expected_card_fixed_cents",
            "clean_match_count",
            "last_mismatch_at",
            "last_mismatch_payment_ref",
            "updated_at",
            "last_counted_payment_ref",
        },
    ),
    "rate_buckets": ({S, INS, U, D}, ALL_COLUMNS),
    "scheduler_runs": ({S, INS, U}, ALL_COLUMNS),
    "unmatched_payments": ({S, INS}, {"status", "resolution_code", "resolved_at", "resolved_by"}),
    # migration 0002
    "sign_in_requests": ({S, INS, D}, {"status", "processed_at"}),
    "payout_status_changes": ({S, INS}, {"ack_code", "ack_note_sealed", "ack_by", "ack_at"}),
    "rate_check_payments": ({S, INS}, set()),
    "stuck_items": (
        {S, INS},
        {"status", "tries", "last_error_code", "last_failed_at", "set_aside_at", "resolved_at"},
    ),
    "totals_snapshots": ({S, INS}, set()),
    "totals_snapshot_cells": ({S, INS}, set()),
    # migration 0003
    "payout_pulls": ({S, INS}, set()),
    # migration 0004 (service scope only)
    "job_state": ({S, INS, U}, ALL_COLUMNS),
    # migration 0006
    "deposit_splits": ({S, INS}, set()),
    # migration 0007
    "totals_payouts": ({S, INS}, set()),
    "policy_proposals": ({S}, set()),  # written only by policy_propose/policy_decide (C4)
    # migration 0009 (hardening fix A)
    "audit_macs": ({S, INS}, set()),
    "church_changes": ({S}, set()),  # written only by the church_change_* functions
    # migration 0010 (fix B; service scope only, written once)
    "master_key_checks": ({S, INS}, set()),
    "installation": ({S, INS}, set()),
    # migration 0011 (join of fixes A and B; R3 F6)
    "gift_claims": ({S, INS}, {"status", "decided_at", "decided_by"}),
    # migration 0012 (the confirming review's fixes)
    # row_mac on the next three: migration 0013, written once (a trigger)
    "outbox_deliveries": ({S, INS}, {"row_mac"}),  # the sender's MACed delivery records
    "stop_tokens": ({S, INS}, {"row_mac"}),  # used up only by church_change_stop
    "account_activations": ({S, INS}, {"row_mac"}),  # the activation MACs
    # row_mac on the four lists: migration 0015, written once by upgrade-integrity (a trigger)
    "accounts_before_0012": ({S}, {"row_mac"}),  # written by the migration only
    "audit_anchors": ({S, INS, U}, ALL_COLUMNS),  # moved forward only (a trigger)
    "audit_rules_from": ({S}, {"row_mac"}),  # written by the migration only
    # migration 0013 (the integrity round)
    "integrity_events": ({S, INS}, set()),  # rows set aside, appended only
    "sealed_before_0013": ({S}, {"row_mac"}),  # written by the migration only
    "audit_all_macs_from": ({S}, {"row_mac"}),  # written by the migration only
    # migration 0016 (fix-integrity-2): the signed manifest, moved forward one version at a
    # time and never deleted (a trigger); an operator's open recovery request, removed when
    # it is carried out
    "church_manifests": ({S, INS, U}, ALL_COLUMNS),
    "integrity_recoveries": ({S, INS, D}, set()),
}

APPEND_ONLY = {
    "gift_events", "adjustments", "audit_log", "month_signoffs", "authorizations",
    "rate_check_payments", "totals_snapshots", "totals_snapshot_cells", "payout_pulls",
    "deposit_splits", "totals_payouts", "audit_macs", "master_key_checks", "installation",
    "outbox_deliveries", "account_activations",  # migration 0012
    "integrity_events",  # migration 0013
}  # fmt: skip


def test_giving_app_has_exactly_the_expected_privileges(test_db: TestDatabase) -> None:
    with psycopg.Connection.connect(test_db.owner_url) as conn:
        table_grants: dict[str, set[str]] = {}
        for table, privilege in conn.execute(
            "select table_name, privilege_type from information_schema.role_table_grants"
            " where grantee = 'giving_app' and table_schema = 'public'"
        ):
            table_grants.setdefault(table, set()).add(privilege)
        column_updates: dict[str, set[str]] = {}
        for table, column in conn.execute(
            "select table_name, column_name from information_schema.column_privileges"
            " where grantee = 'giving_app' and table_schema = 'public'"
            " and privilege_type = 'UPDATE'"
        ):
            column_updates.setdefault(table, set()).add(column)
        all_columns: dict[str, set[str]] = {}
        for table, column in conn.execute(
            "select table_name, column_name from information_schema.columns"
            " where table_schema = 'public'"
        ):
            all_columns.setdefault(table, set()).add(column)

    assert set(table_grants) == set(EXPECTED)
    for table, (privileges, updatable) in EXPECTED.items():
        expected_table_level = privileges | ({U} if updatable == ALL_COLUMNS else set())
        assert table_grants[table] == expected_table_level, table
        expected_columns = all_columns[table] if updatable == ALL_COLUMNS else updatable
        assert column_updates.get(table, set()) == expected_columns, table


def test_append_only_tables_grant_no_update_or_delete(test_db: TestDatabase) -> None:
    with psycopg.Connection.connect(test_db.app_url) as conn:
        for table in APPEND_ONLY:
            row = conn.execute(
                "select has_table_privilege(%s, 'UPDATE'), has_table_privilege(%s, 'DELETE'),"
                " has_table_privilege(%s, 'TRUNCATE')",
                (table, table, table),
            ).fetchone()
            assert row == (False, False, False), table
        row = conn.execute(
            "select has_any_column_privilege('audit_log', 'UPDATE'),"
            " has_any_column_privilege('gift_events', 'UPDATE'),"
            " has_any_column_privilege('adjustments', 'UPDATE'),"
            " has_any_column_privilege('month_signoffs', 'UPDATE')"
        ).fetchone()
        assert row == (False, False, False, False)


def test_every_foreign_key_and_every_tenant_id_has_an_index(test_db: TestDatabase) -> None:
    with psycopg.Connection.connect(test_db.owner_url) as conn:
        index_prefixes: dict[str, list[list[int]]] = {}
        for table, keys in conn.execute(
            "select indrelid::regclass::text, indkey::int2[] from pg_index"
            " join pg_class c on c.oid = indrelid join pg_namespace n on n.oid = c.relnamespace"
            " where n.nspname = 'public'"
        ):
            index_prefixes.setdefault(table, []).append(list(keys))
        missing = []
        for table, name, columns in conn.execute(
            "select conrelid::regclass::text, conname, conkey::int2[] from pg_constraint c"
            " join pg_namespace n on n.oid = c.connamespace"
            " where n.nspname = 'public' and contype = 'f'"
        ):
            wanted = sorted(columns)
            if not any(sorted(ix[: len(wanted)]) == wanted for ix in index_prefixes[table]):
                missing.append(f"{table}.{name}")
        for (table,) in conn.execute(
            "select table_name from information_schema.columns"
            " where table_schema = 'public' and column_name = 'tenant_id'"
        ):
            tenant_attnum = conn.execute(
                "select attnum from pg_attribute where attrelid = %s::regclass"
                " and attname = 'tenant_id'",
                (table,),
            ).fetchone()
            assert tenant_attnum is not None
            if not any(ix[0] == tenant_attnum[0] for ix in index_prefixes[table]):
                missing.append(f"{table}.tenant_id")
    assert missing == []


SECURITY_DEFINER = {
    "create_tenant", "set_tenant_status",
    # migration 0002 (decisions 16, 17, 26)
    "append_audit", "role_grant", "role_remove", "add_first_church_keys",
    # migration 0007 (fix-round-2 C4)
    "policy_propose", "policy_decide",
    # migration 0009 (hardening fix A)
    "policy_set", "policy_apply", "church_change_propose", "church_change_decide",
    "church_change_drop", "church_change_apply",
    # migration 0012 (the confirming review's fixes)
    "church_change_propose_removal", "officer_self_removal", "church_change_stop",
    # migration 0013 (the integrity round)
    "user_role_seal", "church_change_seal", "church_change_propose_reset",
    # migration 0015 (fix-integrity-2): the policy proposals' MACs, written once each
    "policy_proposal_seal",
}  # fmt: skip


def test_no_function_is_callable_by_public_and_only_the_listed_ones_run_as_the_owner(
    test_db: TestDatabase,
) -> None:
    with psycopg.Connection.connect(test_db.owner_url) as conn:
        public_execute = conn.execute(
            "select p.proname from pg_proc p where p.pronamespace = 'public'::regnamespace"
            " and has_function_privilege('public', p.oid, 'EXECUTE')"
        ).fetchall()
        assert public_execute == []
        definers = conn.execute(
            "select p.proname, r.rolname, p.proconfig from pg_proc p"
            " join pg_roles r on r.oid = p.proowner"
            " where p.pronamespace = 'public'::regnamespace and p.prosecdef"
        ).fetchall()
        assert {name for name, _owner, _config in definers} == SECURITY_DEFINER
        for name, owner, config in definers:
            assert owner == "giving_owner", name
            assert config == ["search_path=pg_catalog, public, pg_temp"], name
        future = conn.execute(
            "select count(*) from pg_default_acl d join pg_roles r on r.oid = d.defaclrole"
            " where r.rolname = 'giving_owner' and d.defaclobjtype = 'f'"
            " and not exists (select 1 from aclexplode(d.defaclacl) a where a.grantee = 0)"
        ).fetchone()
        assert future == (1,), "functions made later must not be callable by PUBLIC"
