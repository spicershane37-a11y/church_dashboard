# SPDX-License-Identifier: AGPL-3.0-or-later
"""``Guard``: a change is logged with it; a read that shows something is logged and committed
before anything is read (decision 15, review F4); every refusal leaves a committed trace
(review F14); the steward's look-up (PLAN 5.3: "Must type a reason. Every look is logged.")."""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from giving.audit import AuditRow, AuditWriter, read_rows, verify_export
from giving.authz import Guard, with_reason
from giving.authz.guard import raise_for
from giving.contracts.audit import SubjectRef
from giving.contracts.authz import (
    Action,
    ChurchPolicy,
    Principal,
    PrincipalKind,
    ResourceKind,
    Role,
)
from giving.contracts.reasons import AccessReason
from giving.contracts.vault import Sealed, SealPurpose, bind
from giving.core.clock import FakeClock
from giving.core.errors import Conflict, InvalidInput, NotFound, PermissionDenied
from giving.core.ids import GiverId, TenantId
from giving.db import service_tx, tenant_tx
from giving.db.pool import Pool
from giving.vault import open_sealed
from tests.fixtures.factories import giver_email, giver_name, make_church
from tests.fixtures.real_stack import RealStack, ready_church
from tests.fixtures.strict import allowed_decision
from tests.integration.audit.fakes import NOTE, FakeGivers, FakeSeal, FakeVault, church_user

VAULT = FakeVault()
POLICY = ChurchPolicy()
GIVER = GiverId(uuid.UUID("00000000-0000-4000-8000-0000000000a1"))


class RenderError(Exception):
    """Something failing later in the caller's transaction (rendering, a dropped client)."""


def guard(app_pool: Pool, givers: FakeGivers | None = None) -> Guard:
    return Guard(
        pool=app_pool,
        audit=AuditWriter(seal=FakeSeal()),
        vault=VAULT,
        givers=givers or FakeGivers(),
    )


def entries(app_pool: Pool, tid: TenantId) -> list[tuple[str, str, str, str | None]]:
    """``(action, subject kind, subject id, reason code)``; a refusal's action is written
    ``access.denied:<refused action>:<deny reason>`` from its data (migration 0004)."""
    with tenant_tx(app_pool, tid) as conn:
        return [(_action(r), r.subject_kind, r.subject_id, r.reason_code) for r in read_rows(conn)]


def _action(row: AuditRow) -> str:
    if row.action != "access.denied":
        return row.action
    data = json.loads(row.data)
    assert set(data) == {"action", "deny_reason"}
    return f"access.denied:{data['action']}:{data['deny_reason']}"


# --- Changes ------------------------------------------------------------------------------


def test_a_change_is_logged_with_it_and_rolls_back_with_it(
    app_pool: Pool, clock: FakeClock
) -> None:
    tid = make_church(app_pool, clock).tenant_id
    officer = church_user(tid, Role.OFFICER)
    with tenant_tx(app_pool, tid) as conn:
        decision = guard(app_pool).require(
            conn,
            officer,
            Action.MANAGE_FUNDS,
            ResourceKind.FUND,
            POLICY,
            at=clock.now(),
            ref="f-1",
            data={"change": "archived"},
        )
        assert decision.allowed
    with pytest.raises(RenderError), tenant_tx(app_pool, tid) as conn:
        guard(app_pool).require(
            conn, officer, Action.MANAGE_FUNDS, ResourceKind.FUND, POLICY, at=clock.now()
        )
        raise RenderError
    assert entries(app_pool, tid) == [("manage_funds", "fund", "f-1", None)]


def test_a_givers_own_records_are_not_logged(app_pool: Pool, clock: FakeClock) -> None:
    tid = make_church(app_pool, clock).tenant_id
    me = Principal(
        kind=PrincipalKind.GIVER, tenant_id=tid, giver_id=GIVER, roles=frozenset({Role.GIVER})
    )
    with tenant_tx(app_pool, tid) as conn:
        decision = guard(app_pool).require(
            conn,
            me,
            Action.VIEW_OWN_GIVING,
            ResourceKind.GIFT,
            POLICY,
            at=clock.now(),
            owner_giver_id=GIVER,
            subject=SubjectRef("gift", "g-1"),
        )
    assert decision.allowed
    assert entries(app_pool, tid) == []


def test_another_churchs_record_is_not_found_and_an_insiders_refusal_is_logged(
    app_pool: Pool, clock: FakeClock
) -> None:
    """Review F14: probing leaves a trace, committed although the caller's transaction is
    rolled back by the error. An outsider's or a giver's own-record refusal has no entry (no
    church of its own here; own records are never logged)."""
    tid = make_church(app_pool, clock).tenant_id
    me = Principal(
        kind=PrincipalKind.GIVER, tenant_id=tid, giver_id=GIVER, roles=frozenset({Role.GIVER})
    )
    with pytest.raises(NotFound), tenant_tx(app_pool, tid) as conn:
        guard(app_pool).require(
            conn, me, Action.VIEW_OWN_GIVING, ResourceKind.GIFT, POLICY, at=clock.now(),
            owner_giver_id=GiverId(uuid.uuid4()),
        )  # fmt: skip
    outsider = church_user(TenantId(uuid.uuid4()), Role.OFFICER)
    with pytest.raises(NotFound), tenant_tx(app_pool, tid) as conn:
        guard(app_pool).require(
            conn, outsider, Action.MANAGE_FUNDS, ResourceKind.FUND, POLICY, at=clock.now()
        )
    with pytest.raises(PermissionDenied, match="not_permitted"), tenant_tx(app_pool, tid) as conn:
        guard(app_pool).require(
            conn, church_user(tid, Role.LEADER), Action.MANAGE_FUNDS, ResourceKind.FUND, POLICY,
            at=clock.now(), ref="f-2",
        )  # fmt: skip
    assert entries(app_pool, tid) == [
        ("access.denied:manage_funds:not_permitted", "fund", "f-2", None)
    ]


def test_an_allowing_decision_raises_nothing() -> None:
    raise_for(allowed_decision())


# --- The steward's look-up ----------------------------------------------------------------


def test_the_look_is_committed_before_the_name_is_opened_and_survives_a_rollback(
    app_pool: Pool, clock: FakeClock
) -> None:
    """Decision 15, review F4 (the review's x1: identity returned, then the transaction
    failed, and the entry was gone)."""
    tid = make_church(app_pool, clock).tenant_id
    givers = FakeGivers()
    steward = with_reason(church_user(tid, Role.STEWARD), AccessReason.OTHER, NOTE)
    assert NOTE not in repr(steward)
    with pytest.raises(RenderError), tenant_tx(app_pool, tid) as conn:
        identity = guard(app_pool, givers).look_up_giver(
            conn, steward, GIVER, POLICY, at=clock.now()
        )
        assert identity.name == giver_name(1)
        raise RenderError
    assert givers.opened == [GIVER]
    with tenant_tx(app_pool, tid) as conn:
        [row] = read_rows(conn)
    assert (row.action, row.subject_kind, row.subject_id) == ("look_up_giver", "giver", str(GIVER))
    assert row.reason_code == "other"
    assert row.reason_sealed is not None
    assert json.loads(row.data) == {"shown_fields": ["giver_name", "giver_email"]}


def test_a_look_up_of_a_giver_who_does_not_exist_still_leaves_its_entry(
    app_pool: Pool, clock: FakeClock
) -> None:
    """Review F14 (the review's x5): an allowed look-up of a missing id was rolled back."""
    tid = make_church(app_pool, clock).tenant_id
    steward = church_user(tid, Role.STEWARD, code=AccessReason.GIVER_ASKED)
    with pytest.raises(NotFound), tenant_tx(app_pool, tid) as conn:
        guard(app_pool, FakeGivers(missing=frozenset({GIVER}))).look_up_giver(
            conn, steward, GIVER, POLICY, at=clock.now()
        )
    assert entries(app_pool, tid) == [("look_up_giver", "giver", str(GIVER), "giver_asked")]


@pytest.mark.parametrize(
    ("who", "error", "logged"),
    [
        (lambda t: church_user(t, Role.STEWARD), PermissionDenied, "reason_required"),
        (
            lambda t: church_user(t, Role.STEWARD, code=AccessReason.OTHER),
            PermissionDenied,
            "reason_required",
        ),
        (
            lambda t: church_user(t, Role.STEWARD, code=AccessReason.OTHER, note="because"),
            PermissionDenied,
            "reason_required",
        ),
        (
            lambda t: church_user(t, Role.STEWARD, code=AccessReason.GIVER_ASKED, stepped_up=False),
            PermissionDenied,
            "step_up_required",
        ),
        (
            lambda t: church_user(t, Role.OFFICER, code=AccessReason.GIVER_ASKED),
            PermissionDenied,
            "not_permitted",
        ),
        (
            lambda t: church_user(
                TenantId(uuid.uuid4()), Role.STEWARD, code=AccessReason.GIVER_ASKED
            ),
            NotFound,
            None,
        ),
        (lambda t: Principal(kind=PrincipalKind.SYSTEM, tenant_id=None, label="x"), NotFound, None),
    ],
    ids=[
        "no-reason",
        "other-no-words",
        "short-words",
        "no-fresh-code",
        "officer",
        "other-church",
        "no-church",
    ],
)
def test_no_look_up_without_the_role_a_reason_and_a_fresh_code_and_each_try_is_logged(
    app_pool: Pool,
    clock: FakeClock,
    who: Callable[[TenantId], Principal],
    error: type[Exception],
    logged: str | None,
) -> None:
    tid = make_church(app_pool, clock).tenant_id
    givers = FakeGivers(enforce=False)
    principal = who(tid)
    with pytest.raises(error), tenant_tx(app_pool, tid) as conn:
        guard(app_pool, givers).look_up_giver(conn, principal, GIVER, POLICY, at=clock.now())
    assert givers.opened == []
    expected = (
        []
        if logged is None
        else [
            (
                f"access.denied:look_up_giver:{logged}",
                "giver_record",
                str(GIVER),
                # "other" with no words is logged as no reason (the log never holds the
                # code without its sealed words)
                None
                if principal.reason_code is None
                or (principal.reason_note is None and principal.reason_code is AccessReason.OTHER)
                else principal.reason_code.value,
            )
        ]
    )
    assert entries(app_pool, tid) == expected


def test_a_role_widened_to_look_up_still_never_opens_a_name(
    app_pool: Pool, clock: FakeClock
) -> None:
    tid = make_church(app_pool, clock).tenant_id
    policy = ChurchPolicy(widen={Role.LEADER: frozenset({Action.LOOK_UP_GIVER})})
    leader = church_user(tid, Role.LEADER, code=AccessReason.BOARD_REVIEW)
    givers = FakeGivers(enforce=False)  # P10 alone must refuse
    with pytest.raises(PermissionDenied), tenant_tx(app_pool, tid) as conn:
        guard(app_pool, givers).look_up_giver(conn, leader, GIVER, policy, at=clock.now())
    assert givers.opened == []
    assert entries(app_pool, tid) == [
        ("access.denied:look_up_giver:not_permitted", "giver_record", str(GIVER), "board_review")
    ]


def test_a_look_up_after_this_transaction_wrote_to_the_log_is_refused_not_hung(
    app_pool: Pool, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The committed entry needs the church's audit lock, which the caller's transaction
    holds once it has written an entry: refused after a short wait, nothing shown."""
    monkeypatch.setattr("giving.authz.readlog._SET_LOCK_WAIT", "set local lock_timeout = '300ms'")
    tid = make_church(app_pool, clock).tenant_id
    givers = FakeGivers()
    steward = church_user(tid, Role.STEWARD, code=AccessReason.GIVER_ASKED)
    with pytest.raises(Conflict), tenant_tx(app_pool, tid) as conn:
        guard(app_pool).require(
            conn, church_user(tid, Role.OFFICER), Action.MANAGE_FUNDS, ResourceKind.FUND, POLICY,
            at=clock.now(),
        )  # fmt: skip
        guard(app_pool, givers).look_up_giver(conn, steward, GIVER, POLICY, at=clock.now())
    assert givers.opened == []
    assert entries(app_pool, tid) == []


def test_the_real_steward_flow_through_the_real_neighbours(
    real_stack: RealStack, clock: FakeClock
) -> None:
    """R6: the real ``Givers``, the real writer sealing with the real vault."""
    church = ready_church(real_stack)
    tid = church.tenant_id
    with tenant_tx(real_stack.pool, tid) as conn:
        giver = real_stack.givers.find_or_create_by_email(
            conn, email=giver_email(7), name=giver_name(7), vault=real_stack.vault, at=clock.now()
        )
    real_guard = Guard(
        pool=real_stack.pool,
        audit=real_stack.audit,
        vault=real_stack.vault,
        givers=real_stack.givers,
    )
    steward = church_user(tid, Role.STEWARD, code=AccessReason.OTHER, note=NOTE)
    with tenant_tx(real_stack.pool, tid) as conn:
        identity = real_guard.look_up_giver(conn, steward, giver.id, POLICY, at=clock.now())
        [*_, row] = read_rows(conn, limit=200)
        sealed = row.reason_sealed
        assert sealed is not None
        note = open_sealed(
            Sealed.decode(sealed),
            tenant_id=tid,
            purpose=SealPurpose.AUDIT_REASON_NOTE,
            vault=real_stack.vault,
            conn=conn,
            bind=bind("audit_log", "reason_sealed", row.seq),
        )
    assert (identity.name, identity.email) == (giver_name(7), giver_email(7))
    assert row.action == "look_up_giver"
    assert note.decode() == NOTE


# --- The log screen and the download ------------------------------------------------------


def test_the_log_screen_hides_giver_ids_from_officers_and_logs_the_viewing_first(
    app_pool: Pool, clock: FakeClock
) -> None:
    tid = make_church(app_pool, clock).tenant_id
    steward = church_user(tid, Role.STEWARD, code=AccessReason.GIVER_ASKED)
    with tenant_tx(app_pool, tid) as conn:
        guard(app_pool).look_up_giver(conn, steward, GIVER, POLICY, at=clock.now())
    with pytest.raises(RenderError), tenant_tx(app_pool, tid) as conn:
        page = guard(app_pool).view_audit_log(
            conn, church_user(tid, Role.OFFICER), POLICY, at=clock.now()
        )
        raise RenderError
    with pytest.raises(PermissionDenied), tenant_tx(app_pool, tid) as conn:
        guard(app_pool).view_audit_log(conn, church_user(tid, Role.LEADER), POLICY, at=clock.now())
    assert [(e.action, e.subject_id) for e in page] == [
        ("look_up_giver", "hidden"),
        ("view_audit_log", str(tid)),
    ]
    assert str(GIVER) not in repr(page)
    assert [e[:2] for e in entries(app_pool, tid)] == [
        ("look_up_giver", "giver"),
        ("view_audit_log", "audit_log"),
        ("access.denied:view_audit_log:not_permitted", "audit_log"),
    ]


def test_the_church_can_download_its_log_with_a_reason_and_check_it(
    app_pool: Pool, clock: FakeClock
) -> None:
    tid = make_church(app_pool, clock).tenant_id
    reviewers_on = ChurchPolicy(reviewer_enabled=True)
    reviewer = church_user(tid, Role.REVIEWER, code=AccessReason.BOARD_REVIEW)
    steward = church_user(tid, Role.STEWARD, code=AccessReason.GIVER_ASKED)
    with tenant_tx(app_pool, tid) as conn:
        first = guard(app_pool).export_audit_log(conn, reviewer, reviewers_on, at=clock.now())
    with tenant_tx(app_pool, tid) as conn:
        guard(app_pool).look_up_giver(conn, steward, GIVER, POLICY, at=clock.now())
        second = guard(app_pool).export_audit_log(conn, reviewer, reviewers_on, at=clock.now())
    for refused in (
        church_user(tid, Role.REVIEWER),  # no reason
        church_user(tid, Role.OFFICER, code=AccessReason.BOARD_REVIEW),  # not theirs
    ):
        with pytest.raises(PermissionDenied), tenant_tx(app_pool, tid) as conn:
            guard(app_pool).export_audit_log(conn, refused, reviewers_on, at=clock.now())
    # Each download includes the record of itself, and its entry names the head before it.
    assert verify_export(first).checked == 1
    result = verify_export(second)
    assert result.checked == 3
    last = json.loads(second[-1])
    assert last["action"] == "export_audit_log"
    assert json.loads(last["data"])["head_seq"] == 2
    assert json.loads(json.loads(first[-1])["data"]) == {"head_hash": None, "head_seq": None}
    assert str(GIVER) in "".join(second)  # decision 19: the export keeps giver ids
    assert [e[:2] for e in entries(app_pool, tid)][-2:] == [
        ("access.denied:export_audit_log:reason_required", "audit_log"),
        ("access.denied:export_audit_log:not_permitted", "audit_log"),
    ]


def test_a_guarded_call_runs_only_inside_one_churchs_transaction(app_pool: Pool) -> None:
    with pytest.raises(InvalidInput), service_tx(app_pool) as conn:
        guard(app_pool).view_audit_log(
            conn, church_user(TenantId(uuid.uuid4()), Role.OFFICER), POLICY,
            at=datetime.now(UTC),
        )  # fmt: skip
