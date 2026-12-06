# SPDX-License-Identifier: AGPL-3.0-or-later
"""The audit writer (``audit.audit``): what it writes, what it refuses, and that the
program's database login can never change what was written (S14, D27)."""

from __future__ import annotations

import types
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
from psycopg import errors

import giving.audit.writer
from giving.audit import (
    ACTION_DATA_KEYS,
    DENIED_SUBJECT,
    AuditChainError,
    AuditWriter,
    audit,
    read_rows,
    verify_chain,
)
from giving.audit.actions import DECIDED_ACTION_KEYS
from giving.contracts.audit import JsonValue, SubjectRef
from giving.contracts.authz import AUDITED, Principal, Role
from giving.contracts.reasons import AccessReason
from giving.contracts.vault import Sealed, SealPurpose, bind
from giving.core.clock import FakeClock
from giving.core.errors import InvalidInput
from giving.core.ids import TenantId
from giving.db import tenant_tx
from giving.db.pool import Conn, Pool
from giving.vault import LocalKeyVault, open_sealed
from tests.conftest import TestDatabase
from tests.fixtures.factories import make_church
from tests.fixtures.real_stack import RealStack, ready_church
from tests.integration.audit.fakes import NOTE, FakeSeal, church_user, system

# A real vault: ``giving.audit.audit`` makes the church's ``audit`` key and MACs each entry
# (hardening fix A item 7), so it wraps and unwraps that one key.
VAULT = LocalKeyVault.from_spec(LocalKeyVault.generate_spec())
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


def test_the_default_writer_seals_with_the_vault_package_on_the_real_stack(
    real_stack: RealStack,
) -> None:
    """Contract-gaps 8: ``giving.audit.audit`` is built with ``giving.vault.seal``; no lookup
    by name. The note opens again with the real vault and nothing else."""
    church = ready_church(real_stack)
    tid = church.tenant_id
    with_words = church_user(tid, Role.STEWARD, code=AccessReason.OTHER, note=NOTE)
    with tenant_tx(real_stack.pool, tid) as conn:
        seq = audit(
            conn,
            actor=with_words,
            action="look_up_giver",
            subject=SubjectRef(kind="giver", id="g-1"),
            data={},
            occurred_at=real_stack.clock.now(),
            vault=real_stack.vault,
        )
        [(sealed,)] = conn.execute(
            "select reason_sealed from audit_log where seq = %s", (seq,)
        ).fetchall()
        opened = open_sealed(
            Sealed.decode(bytes(sealed)),
            tenant_id=tid,
            purpose=SealPurpose.AUDIT_REASON_NOTE,
            vault=real_stack.vault,
            conn=conn,
            bind=bind("audit_log", "reason_sealed", seq),
        )
    assert opened.decode() == NOTE
    assert not hasattr(giving.audit.writer, "vault_seal_by_name")


def test_the_database_refuses_a_backdated_entry_and_stamps_its_own_time(
    app_pool: Pool, clock: FakeClock
) -> None:
    """Decision 17, review F7: ``append_audit`` refuses an entry dated more than five minutes
    before the church's latest, and records its own clock in ``recorded_at``, which the
    verifier compares (``time_skewed``)."""
    church = make_church(app_pool, clock)
    officer = church_user(church.tenant_id, Role.OFFICER)
    writer = AuditWriter(seal=FakeSeal())

    def write(at: datetime) -> int:
        with tenant_tx(app_pool, church.tenant_id) as conn:
            return writer(
                conn, actor=officer, action="manage_settings", subject=SUBJECT, data={},
                occurred_at=at, vault=VAULT,
            )  # fmt: skip

    now = datetime.now(UTC)
    assert write(now) == 1
    assert write(now - timedelta(minutes=4)) == 2  # within the allowance
    with pytest.raises(errors.RaiseException, match="cannot be dated before"):
        write(now - timedelta(minutes=6))
    assert write(now - timedelta(days=365) + timedelta(days=365, minutes=1)) == 3
    with tenant_tx(app_pool, church.tenant_id) as conn:
        result = verify_chain(conn, tenant_id=church.tenant_id)
        stamped = [r.recorded_at for r in read_rows(conn)]
    assert result.ok
    assert all(at is not None and abs(at - now) < timedelta(minutes=10) for at in stamped)
    assert result.time_skewed == ()
    # An entry dated in the future (by the program's own clock) is listed for a person.
    assert write(now + timedelta(hours=1)) == 4
    with tenant_tx(app_pool, church.tenant_id) as conn:
        assert verify_chain(conn, tenant_id=church.tenant_id).time_skewed == (4,)


def test_only_a_refusal_is_logged_without_the_reason_its_action_needs(
    app_pool: Pool, clock: FakeClock
) -> None:
    """Review F14: a refusal (``access.denied``, migration 0004) records an attempt, often one
    made without a reason; any entry of a reason-only action still needs one, whatever its
    subject (the old ``denied`` subject no longer excuses it), and ``other`` always needs its
    words."""
    church = make_church(app_pool, clock)
    no_reason = church_user(church.tenant_id, Role.STEWARD)
    other_no_words = replace(no_reason, reason_code=AccessReason.OTHER)
    writer = AuditWriter(seal=FakeSeal())
    denied = SubjectRef(kind=DENIED_SUBJECT, id="reason_required:giver_record:g-1")
    plain = SubjectRef(kind="giver_record", id="g-1")
    refusal = {"action": "look_up_giver", "deny_reason": "reason_required"}
    with tenant_tx(app_pool, church.tenant_id) as conn:
        writer(
            conn, actor=no_reason, action="access.denied", subject=plain, data=refusal,
            occurred_at=clock.now(), vault=VAULT,
        )  # fmt: skip
        for actor, action, subject, data in (
            (no_reason, "look_up_giver", plain, {}),
            (no_reason, "look_up_giver", denied, {}),
            (other_no_words, "look_up_giver", plain, {}),
            (other_no_words, "access.denied", plain, refusal),
        ):
            with pytest.raises(InvalidInput):
                writer(
                    conn, actor=actor, action=action, subject=subject, data=data,
                    occurred_at=clock.now(), vault=VAULT,
                )  # fmt: skip
        assert count(conn) == 1


def test_the_stewards_explanation_of_a_payment_is_logged_only_with_its_reason(
    app_pool: Pool, clock: FakeClock
) -> None:
    """Fix-round-3 item 4: ``explain_unmatched_payment`` is a reason-only action, so even
    its own entry is refused without the reason."""
    church = make_church(app_pool, clock)
    no_reason = church_user(church.tenant_id, Role.STEWARD)
    writer = AuditWriter(seal=FakeSeal())
    data = {"payout_id": "p-1", "line_id": "l-1", "resolution": "not_a_gift"}
    with tenant_tx(app_pool, church.tenant_id) as conn:
        with pytest.raises(InvalidInput, match="only with the reason"):
            writer(
                conn, actor=no_reason, action="explain_unmatched_payment",
                subject=SubjectRef(kind="payout", id="p-1"), data=data,
                occurred_at=clock.now(), vault=VAULT,
            )  # fmt: skip
        assert count(conn) == 0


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
