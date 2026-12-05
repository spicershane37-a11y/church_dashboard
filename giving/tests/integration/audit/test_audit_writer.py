# SPDX-License-Identifier: AGPL-3.0-or-later
"""The audit writer (``audit.audit``): what it writes, what it refuses, and that the
program's database login can never change what was written (S14, D27)."""

from __future__ import annotations

import types
import uuid
from datetime import datetime, timedelta
from typing import Any

import psycopg
import pytest
from psycopg import errors

import giving.vault
from giving.audit import ACTION_DATA_KEYS, AuditChainError, AuditWriter, audit, verify_chain
from giving.audit.actions import DECIDED_ACTION_KEYS
from giving.audit.writer import vault_seal
from giving.contracts.audit import JsonValue, SubjectRef
from giving.contracts.authz import AUDITED, Principal, Role
from giving.contracts.reasons import AccessReason
from giving.contracts.vault import Sealed, SealPurpose
from giving.core.clock import FakeClock
from giving.core.errors import InvalidInput
from giving.core.ids import TenantId
from giving.db import tenant_tx
from giving.db.pool import Conn, Pool
from tests.conftest import TestDatabase
from tests.fixtures.factories import make_church
from tests.integration.audit.fakes import NOTE, FakeSeal, FakeVault, church_user, system

VAULT = FakeVault()
SUBJECT = SubjectRef(kind="settings", id="church")


def count(conn: Conn) -> int:
    [(n,)] = conn.execute("select count(*) from audit_log").fetchall()
    return int(n)


def test_every_audited_action_has_its_list_of_data_keys() -> None:
    assert set(DECIDED_ACTION_KEYS) == set(AUDITED)
    assert all(name == name.lower() for name in ACTION_DATA_KEYS)


def test_entries_chain_in_order_and_verify(app_pool: Pool, clock: FakeClock) -> None:
    church = make_church(app_pool, clock)
    officer = church_user(church.tenant_id, Role.OFFICER)
    writes: list[tuple[Principal, str, dict[str, JsonValue]]] = [
        (officer, "manage_settings", {"changed": ["limits", "features"]}),
        (system(church.tenant_id, "provider-factory"), "provider.key_opened",
         {"provider_account_id": "pa_FAKE000001", "key_version": 2}),
        (officer, "operate_switches", {"switch": "recurring_paused", "is_off": True}),
    ]  # fmt: skip
    writer = AuditWriter(seal=FakeSeal())
    for number, (actor, action, data) in enumerate(writes, start=1):
        with tenant_tx(app_pool, church.tenant_id) as conn:
            seq = writer(
                conn,
                actor=actor,
                action=action,
                subject=SUBJECT,
                data=data,
                occurred_at=clock.advance(timedelta(seconds=1, microseconds=7)),
                vault=VAULT,
            )
        assert seq == number
    with tenant_tx(app_pool, church.tenant_id) as conn:
        result = verify_chain(conn, tenant_id=church.tenant_id)
        rows = conn.execute("select actor_kind, actor_id, reason_code from audit_log").fetchall()
    assert result.ok
    assert result.checked == 3
    assert ("system", "provider-factory", None) in rows
    assert ("user", str(officer.user_id), None) in rows


def test_the_persons_own_words_are_sealed_and_never_stored_plain(
    app_pool: Pool, clock: FakeClock
) -> None:
    church = make_church(app_pool, clock)
    seal = FakeSeal()
    steward = church_user(church.tenant_id, Role.STEWARD, code=AccessReason.OTHER, note=NOTE)
    with tenant_tx(app_pool, church.tenant_id) as conn:
        AuditWriter(seal=seal)(
            conn,
            actor=steward,
            action="look_up_giver",
            subject=SubjectRef(kind="giver", id="00000000-0000-4000-8000-0000000000a1"),
            data={"shown_fields": ["giver_name", "giver_email"]},
            occurred_at=clock.now(),
            vault=VAULT,
        )
        [(code, sealed, everything)] = conn.execute(
            "select reason_code, reason_sealed, a::text from audit_log a"
        ).fetchall()
    assert seal.calls == [(church.tenant_id, SealPurpose.AUDIT_REASON_NOTE)]
    assert code == "other"
    assert Sealed.decode(bytes(sealed)).key_version == 1
    for word in ("phoned", "failed", NOTE):
        assert word not in everything
        assert word.encode() not in bytes(sealed)


def test_the_default_writer_uses_the_vault_packages_seal(
    app_pool: Pool, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``audit.audit`` looks P02's ``seal`` up only when there are words to seal."""
    church = make_church(app_pool, clock)
    entry: dict[str, Any] = {
        "action": "look_up_giver",
        "subject": SubjectRef(kind="giver", id="g-1"),
        "data": {},
        "occurred_at": clock.now(),
        "vault": VAULT,
    }
    with_code = church_user(church.tenant_id, Role.STEWARD, code=AccessReason.GIVER_ASKED)
    with tenant_tx(app_pool, church.tenant_id) as conn:
        assert audit(conn, actor=with_code, **entry) == 1  # no words: no seal needed
    with_words = church_user(church.tenant_id, Role.STEWARD, code=AccessReason.OTHER, note=NOTE)
    monkeypatch.delattr(giving.vault, "seal", raising=False)
    with (
        pytest.raises(InvalidInput, match="seal"),
        tenant_tx(app_pool, church.tenant_id) as conn,
    ):
        audit(conn, actor=with_words, **entry)
    seal = FakeSeal()
    monkeypatch.setattr(giving.vault, "seal", seal, raising=False)
    assert vault_seal() is seal
    with tenant_tx(app_pool, church.tenant_id) as conn:
        assert audit(conn, actor=with_words, **entry) == 2
    assert len(seal.calls) == 1


def _refused(
    app_pool: Pool, clock: FakeClock, actor: Principal | None = None, **change: Any
) -> None:
    church = make_church(app_pool, clock)
    entry: dict[str, Any] = {
        "actor": actor or church_user(church.tenant_id, Role.OFFICER),
        "action": "manage_settings",
        "subject": SUBJECT,
        "data": {"changed": ["limits"]},
        "occurred_at": clock.now(),
        "vault": VAULT,
    }
    entry.update(change)
    with pytest.raises(InvalidInput), tenant_tx(app_pool, church.tenant_id) as conn:
        AuditWriter(seal=FakeSeal())(conn, **entry)
    with tenant_tx(app_pool, church.tenant_id) as conn:
        assert count(conn) == 0


@pytest.mark.parametrize(
    "change",
    [
        {"action": "made.up"},
        {"action": "manage_settings", "data": {"fund_id": "f-1"}},
        {"data": {"changed": ["Test Giver 001"]}},
        {"data": {"changed": ["giver001@example.test"]}},
        {"data": {"changed": 1.5}},
        {"occurred_at": datetime(2026, 12, 1, 12, 0)},  # noqa: DTZ001 - no zone: refused
        {"action": "look_up_giver", "data": {}},  # needs a reason
        {"action": "export_audit_log", "data": {}},
    ],
    ids=[
        "unknown-action",
        "key-not-listed",
        "a-name",
        "an-email",
        "a-float",
        "time-without-zone",
        "look-up-without-reason",
        "export-without-reason",
    ],
)
def test_the_writer_refuses_what_must_never_enter_the_log(
    app_pool: Pool, clock: FakeClock, change: dict[str, Any]
) -> None:
    _refused(app_pool, clock, **change)


def test_other_without_words_and_an_actor_without_a_church_are_refused(
    app_pool: Pool, clock: FakeClock
) -> None:
    _refused(app_pool, clock, actor=system(None))
    no_words = church_user(make_church(app_pool, clock).tenant_id, Role.STEWARD,
                           code=AccessReason.OTHER)  # fmt: skip
    _refused(app_pool, clock, actor=no_words, action="look_up_giver", data={})
    blank = church_user(
        make_church(app_pool, clock).tenant_id,
        Role.STEWARD,
        code=AccessReason.OTHER,
        note="          ",
    )
    _refused(app_pool, clock, actor=blank, action="look_up_giver", data={})


def test_an_entry_cannot_be_written_into_another_churchs_log(
    app_pool: Pool, clock: FakeClock
) -> None:
    mine, theirs = make_church(app_pool, clock), make_church(app_pool, clock)
    officer = church_user(theirs.tenant_id, Role.OFFICER)
    with (
        pytest.raises(errors.InsufficientPrivilege),
        tenant_tx(app_pool, mine.tenant_id) as conn,
    ):
        audit(
            conn,
            actor=officer,
            action="manage_settings",
            subject=SUBJECT,
            data={},
            occurred_at=clock.now(),
            vault=VAULT,
        )


def test_an_entry_rolls_back_with_the_change_it_records(app_pool: Pool, clock: FakeClock) -> None:
    church = make_church(app_pool, clock)
    officer = church_user(church.tenant_id, Role.OFFICER)

    class LaterError(Exception):
        pass

    with pytest.raises(LaterError), tenant_tx(app_pool, church.tenant_id) as conn:
        audit(conn, actor=officer, action="manage_funds", subject=SUBJECT, data={},
              occurred_at=clock.now(), vault=VAULT)  # fmt: skip
        raise LaterError
    with tenant_tx(app_pool, church.tenant_id) as conn:
        assert count(conn) == 0


class _WrongHashConn:
    """A connection whose database returns a hash the contract would not compute."""

    def execute(self, query: str, params: object = None) -> types.SimpleNamespace:
        return types.SimpleNamespace(fetchall=lambda: [(1, bytes(32), b"\x07" * 32)])


def test_a_hash_the_contract_would_not_compute_is_refused(clock: FakeClock) -> None:
    church_id = TenantId(uuid.UUID("00000000-0000-4000-8000-000000000009"))
    with pytest.raises(AuditChainError):
        audit(
            _WrongHashConn(),  # type: ignore[arg-type]
            actor=church_user(church_id, Role.OFFICER),
            action="manage_funds",
            subject=SUBJECT,
            data={},
            occurred_at=clock.now(),
            vault=VAULT,
        )


# --- Nobody can change the record -----------------------------------------------------------


def _one_entry(app_pool: Pool, clock: FakeClock) -> Any:
    church = make_church(app_pool, clock)
    with tenant_tx(app_pool, church.tenant_id) as conn:
        audit(conn, actor=church_user(church.tenant_id, Role.OFFICER), action="manage_funds",
              subject=SUBJECT, data={}, occurred_at=clock.now(), vault=VAULT)  # fmt: skip
    return church


@pytest.mark.parametrize(
    "statement",
    [
        "update audit_log set action = 'manage_users'",
        "update audit_log set hash = prev_hash",
        "delete from audit_log",
        "truncate audit_log",
    ],
)
def test_the_programs_login_cannot_change_or_remove_an_entry(
    app_pool: Pool, clock: FakeClock, statement: str
) -> None:
    church = _one_entry(app_pool, clock)
    with (
        pytest.raises(errors.InsufficientPrivilege),
        tenant_tx(app_pool, church.tenant_id) as conn,
    ):
        conn.execute(statement)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "statement",
    [
        "update audit_log set action = 'manage_users' where tenant_id = %s",
        "delete from audit_log where tenant_id = %s",
    ],
)
def test_even_a_login_past_row_security_cannot_change_or_remove_an_entry(
    app_pool: Pool, clock: FakeClock, test_db: TestDatabase, statement: str
) -> None:
    """The owner is held by forced row security and sees no rows outside a church; an
    administrator sees them all, and the append-only triggers still refuse."""
    church = _one_entry(app_pool, clock)
    with psycopg.Connection.connect(test_db.admin_url, autocommit=True) as admin:
        with pytest.raises(errors.RaiseException, match="append-only"):
            admin.execute(statement, (church.tenant_id,))  # type: ignore[arg-type]
        with pytest.raises(errors.RaiseException):
            admin.execute("truncate audit_log")
        [(left,)] = admin.execute(
            "select count(*) from audit_log where tenant_id = %s", (church.tenant_id,)
        ).fetchall()
    assert left == 1
