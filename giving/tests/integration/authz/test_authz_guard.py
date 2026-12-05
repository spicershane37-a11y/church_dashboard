# SPDX-License-Identifier: AGPL-3.0-or-later
"""``require`` and the flows on it: a denial is the right error and leaves no trace, an
allowed audited action is logged before anything is returned, and the steward's look-up
(PLAN 5.3: "Must type a reason. Every look is logged.")."""

from __future__ import annotations

import json
import uuid

import pytest

from giving.audit import AuditWriter, read_rows, verify_export
from giving.authz import (
    Hidden,
    TotalsNode,
    export_audit_log,
    look_up_giver,
    require,
    view_audit_log,
    view_totals,
    with_reason,
)
from giving.authz.guard import raise_for
from giving.contracts.audit import SubjectRef
from giving.contracts.authz import (
    Action,
    ChurchPolicy,
    Principal,
    PrincipalKind,
    Resource,
    ResourceKind,
    Role,
)
from giving.contracts.reasons import AccessReason
from giving.core.clock import FakeClock
from giving.core.errors import NotFound, PermissionDenied
from giving.core.ids import GiverId, TenantId
from giving.db import tenant_tx
from giving.db.pool import Pool
from tests.fixtures.factories import giver_name, make_church
from tests.fixtures.strict import allowed_decision
from tests.integration.audit.fakes import NOTE, FakeGivers, FakeSeal, FakeVault, church_user

VAULT = FakeVault()
POLICY = ChurchPolicy()
GIVER = GiverId(uuid.UUID("00000000-0000-4000-8000-0000000000a1"))


def writer() -> AuditWriter:
    return AuditWriter(seal=FakeSeal())


def entries(app_pool: Pool, tid: TenantId) -> list[tuple[str, str | None, bool]]:
    with tenant_tx(app_pool, tid) as conn:
        return [(r.action, r.reason_code, r.reason_sealed is not None) for r in read_rows(conn)]


# --- require ------------------------------------------------------------------------------


def test_an_allowed_audited_action_is_logged_with_its_subject(
    app_pool: Pool, clock: FakeClock
) -> None:
    tid = make_church(app_pool, clock).tenant_id
    officer = church_user(tid, Role.OFFICER)
    with tenant_tx(app_pool, tid) as conn:
        decision = require(
            conn,
            officer,
            Action.MANAGE_FUNDS,
            Resource(kind=ResourceKind.FUND, tenant_id=tid, ref="f-1"),
            POLICY,
            audit=writer(),
            vault=VAULT,
            at=clock.now(),
            data={"change": "archived"},
        )
        require(
            conn,
            officer,
            Action.VIEW_TOTALS,
            Resource(kind=ResourceKind.TOTALS, tenant_id=tid, group_size=9),
            POLICY,
            audit=writer(),
            vault=VAULT,
            at=clock.now(),
            subject=SubjectRef("totals", "2026"),
        )
        rows = read_rows(conn)
    assert decision.allowed
    assert [(r.action, r.subject_kind, r.subject_id, r.data) for r in rows] == [
        ("manage_funds", "fund", "f-1", '{"change":"archived"}'),
        ("view_totals", "totals", "2026", "{}"),
    ]


def test_a_givers_own_records_are_not_logged(app_pool: Pool, clock: FakeClock) -> None:
    tid = make_church(app_pool, clock).tenant_id
    me = Principal(
        kind=PrincipalKind.GIVER, tenant_id=tid, giver_id=GIVER, roles=frozenset({Role.GIVER})
    )
    with tenant_tx(app_pool, tid) as conn:
        decision = require(
            conn,
            me,
            Action.VIEW_OWN_GIVING,
            Resource(kind=ResourceKind.GIFT, tenant_id=tid, owner_giver_id=GIVER),
            POLICY,
            audit=writer(),
            vault=VAULT,
            at=clock.now(),
        )
    assert decision.allowed
    assert entries(app_pool, tid) == []


def test_another_churchs_or_another_givers_record_is_simply_not_found(
    app_pool: Pool, clock: FakeClock
) -> None:
    tid = make_church(app_pool, clock).tenant_id
    other = TenantId(uuid.uuid4())
    me = Principal(
        kind=PrincipalKind.GIVER, tenant_id=tid, giver_id=GIVER, roles=frozenset({Role.GIVER})
    )
    someone_elses = Resource(
        kind=ResourceKind.GIFT, tenant_id=tid, owner_giver_id=GiverId(uuid.uuid4())
    )
    elsewhere = Resource(kind=ResourceKind.FUND, tenant_id=other)
    with tenant_tx(app_pool, tid) as conn:
        with pytest.raises(NotFound):
            require(
                conn,
                me,
                Action.VIEW_OWN_GIVING,
                someone_elses,
                POLICY,
                audit=writer(),
                vault=VAULT,
                at=clock.now(),
            )
        with pytest.raises(NotFound):
            require(
                conn,
                church_user(tid, Role.OFFICER),
                Action.MANAGE_FUNDS,
                elsewhere,
                POLICY,
                audit=writer(),
                vault=VAULT,
                at=clock.now(),
            )
        with pytest.raises(PermissionDenied, match="not_permitted"):
            require(
                conn,
                church_user(tid, Role.LEADER),
                Action.MANAGE_FUNDS,
                Resource(kind=ResourceKind.FUND, tenant_id=tid),
                POLICY,
                audit=writer(),
                vault=VAULT,
                at=clock.now(),
            )
    assert entries(app_pool, tid) == []


def test_an_allowing_decision_raises_nothing() -> None:
    raise_for(allowed_decision())


# --- The steward's look-up ----------------------------------------------------------------


def test_the_steward_gives_a_reason_and_the_look_is_logged_before_the_name_is_opened(
    app_pool: Pool, clock: FakeClock
) -> None:
    tid = make_church(app_pool, clock).tenant_id
    givers = FakeGivers()
    steward = with_reason(church_user(tid, Role.STEWARD), AccessReason.OTHER, NOTE)
    assert NOTE not in repr(steward)
    with tenant_tx(app_pool, tid) as conn:
        identity = look_up_giver(
            conn,
            steward,
            GIVER,
            POLICY,
            givers=givers,
            audit=writer(),
            vault=VAULT,
            at=clock.now(),
            tenant_id=tid,
        )
        [row] = read_rows(conn)
    assert identity.name == giver_name(1)
    assert givers.opened == [GIVER]
    assert (row.action, row.subject_kind, row.subject_id) == ("look_up_giver", "giver", str(GIVER))
    assert row.reason_code == "other"
    assert row.reason_sealed is not None
    assert json.loads(row.data) == {"shown_fields": ["giver_name", "giver_email"]}


@pytest.mark.parametrize(
    ("who", "error"),
    [
        (lambda t: church_user(t, Role.STEWARD), PermissionDenied),  # no reason
        (
            lambda t: church_user(t, Role.STEWARD, code=AccessReason.OTHER, note="because"),
            PermissionDenied,
        ),  # words too short
        (
            lambda t: church_user(t, Role.STEWARD, code=AccessReason.GIVER_ASKED, stepped_up=False),
            PermissionDenied,
        ),  # no fresh code
        (lambda t: church_user(t, Role.OFFICER, code=AccessReason.GIVER_ASKED), PermissionDenied),
        (
            lambda t: church_user(
                TenantId(uuid.uuid4()), Role.STEWARD, code=AccessReason.GIVER_ASKED
            ),
            NotFound,
        ),
        (lambda t: Principal(kind=PrincipalKind.SYSTEM, tenant_id=None, label="x"), NotFound),
    ],
    ids=["no-reason", "short-words", "no-fresh-code", "officer", "other-church", "no-church"],
)
def test_no_look_up_without_the_role_a_reason_and_a_fresh_code(
    app_pool: Pool, clock: FakeClock, who: object, error: type[Exception]
) -> None:
    tid = make_church(app_pool, clock).tenant_id
    givers = FakeGivers(enforce=False)
    with pytest.raises(error), tenant_tx(app_pool, tid) as conn:
        look_up_giver(
            conn,
            who(tid),
            GIVER,
            POLICY,
            givers=givers,
            audit=writer(),  # type: ignore[operator]
            vault=VAULT,
            at=clock.now(),
            tenant_id=tid,
        )
    assert givers.opened == []
    assert entries(app_pool, tid) == []


def test_a_role_widened_to_look_up_still_never_opens_a_name(
    app_pool: Pool, clock: FakeClock
) -> None:
    tid = make_church(app_pool, clock).tenant_id
    policy = ChurchPolicy(widen={Role.LEADER: frozenset({Action.LOOK_UP_GIVER})})
    leader = church_user(tid, Role.LEADER, code=AccessReason.BOARD_REVIEW)
    givers = FakeGivers(enforce=False)  # P10 alone must refuse
    with pytest.raises(PermissionDenied), tenant_tx(app_pool, tid) as conn:
        look_up_giver(
            conn,
            leader,
            GIVER,
            policy,
            givers=givers,
            audit=writer(),
            vault=VAULT,
            at=clock.now(),
            tenant_id=tid,
        )
    assert givers.opened == []
    assert entries(app_pool, tid) == []


# --- Totals -------------------------------------------------------------------------------


def test_totals_are_shown_with_small_groups_hidden_and_the_viewing_logged(
    app_pool: Pool, clock: FakeClock
) -> None:
    tid = make_church(app_pool, clock).tenant_id
    year = TotalsNode(
        key="2026",
        amount_cents=1_100,
        giver_count=9,
        children=(
            TotalsNode(key="2026-01", amount_cents=1_000, giver_count=8),
            TotalsNode(key="2026-02", amount_cents=100, giver_count=1),
        ),
    )
    leader = church_user(tid, Role.LEADER)
    with tenant_tx(app_pool, tid) as conn:
        shown = view_totals(
            conn,
            leader,
            year,
            ChurchPolicy(small_group_threshold=4),
            audit=writer(),
            vault=VAULT,
            at=clock.now(),
            tenant_id=tid,
            data={"year": 2026},
        )
        with pytest.raises(PermissionDenied):
            view_totals(
                conn,
                church_user(tid, Role.STEWARD),
                year,
                POLICY,
                audit=writer(),
                vault=VAULT,
                at=clock.now(),
                tenant_id=tid,
            )
    assert shown.shown == {"2026": 1_100}
    assert shown.hidden == {"2026-02": Hidden.SMALL_GROUP, "2026-01": Hidden.COMPLEMENTARY}
    assert entries(app_pool, tid) == [("view_totals", None, False)]


# --- The log screen and the download ------------------------------------------------------


def test_the_log_screen_hides_giver_ids_from_officers_and_logs_the_viewing(
    app_pool: Pool, clock: FakeClock
) -> None:
    tid = make_church(app_pool, clock).tenant_id
    steward = church_user(tid, Role.STEWARD, code=AccessReason.GIVER_ASKED)
    with tenant_tx(app_pool, tid) as conn:
        look_up_giver(
            conn,
            steward,
            GIVER,
            POLICY,
            givers=FakeGivers(),
            audit=writer(),
            vault=VAULT,
            at=clock.now(),
            tenant_id=tid,
        )
        page = view_audit_log(
            conn,
            church_user(tid, Role.OFFICER),
            POLICY,
            audit=writer(),
            vault=VAULT,
            at=clock.now(),
            tenant_id=tid,
        )
        with pytest.raises(PermissionDenied):
            view_audit_log(
                conn,
                church_user(tid, Role.LEADER),
                POLICY,
                audit=writer(),
                vault=VAULT,
                at=clock.now(),
                tenant_id=tid,
            )
    assert [(e.action, e.subject_id) for e in page] == [
        ("look_up_giver", "hidden"),
        ("view_audit_log", str(tid)),
    ]
    assert str(GIVER) not in repr(page)


def test_the_church_can_download_its_log_with_a_reason_and_check_it(
    app_pool: Pool, clock: FakeClock
) -> None:
    tid = make_church(app_pool, clock).tenant_id
    reviewers_on = ChurchPolicy(reviewer_enabled=True)
    reviewer = church_user(tid, Role.REVIEWER, code=AccessReason.BOARD_REVIEW)
    steward = church_user(tid, Role.STEWARD, code=AccessReason.GIVER_ASKED)
    with tenant_tx(app_pool, tid) as conn:
        first = export_audit_log(
            conn, reviewer, reviewers_on, audit=writer(), vault=VAULT, at=clock.now(), tenant_id=tid
        )
        look_up_giver(
            conn,
            steward,
            GIVER,
            POLICY,
            givers=FakeGivers(),
            audit=writer(),
            vault=VAULT,
            at=clock.now(),
            tenant_id=tid,
        )
        second = export_audit_log(
            conn, reviewer, reviewers_on, audit=writer(), vault=VAULT, at=clock.now(), tenant_id=tid
        )
        for refused in (
            church_user(tid, Role.REVIEWER),  # no reason
            church_user(tid, Role.OFFICER, code=AccessReason.BOARD_REVIEW),  # not theirs
        ):
            with pytest.raises(PermissionDenied):
                export_audit_log(
                    conn,
                    refused,
                    reviewers_on,
                    audit=writer(),
                    vault=VAULT,
                    at=clock.now(),
                    tenant_id=tid,
                )
    # Each download includes the record of itself, and its entry names the head before it.
    assert verify_export(first).checked == 1
    result = verify_export(second)
    assert result.checked == 3
    last = json.loads(second[-1])
    assert last["action"] == "export_audit_log"
    assert json.loads(last["data"])["head_seq"] == 2
    assert json.loads(json.loads(first[-1])["data"]) == {"head_hash": None, "head_seq": None}
    assert str(GIVER) in "".join(second)  # the export is the full, verifiable chain
