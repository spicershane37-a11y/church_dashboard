# SPDX-License-Identifier: AGPL-3.0-or-later
"""The operator's off switches (``ops.switches``): each change takes effect, is audited in
the right churches' logs, and shows in the status."""

from __future__ import annotations

import json
from typing import Any

import pytest

from giving.contracts.reasons import SwitchReason
from giving.contracts.states import GlobalSwitch, TenantStatus
from giving.core.errors import SwitchedOff
from giving.core.ids import TenantId
from giving.db import service_tx, tenant_tx
from giving.ops import switches
from giving.ops.jobs import JobRunner
from giving.ops.switches import SwitchName
from tests.fixtures.factories import make_church
from tests.fixtures.real_stack import ReadyChurch, ready_church
from tests.ops.conftest import Ops

pytestmark = pytest.mark.db


def _church(ops: Ops) -> ReadyChurch:
    return ready_church(ops.services)  # type: ignore[arg-type]


def _last_entry(ops: Ops, tid: TenantId) -> tuple[str, str, str, dict[str, Any]] | None:
    with tenant_tx(ops.services.pool, tid) as conn:
        row = conn.execute(
            "select action, actor_kind, subject_id, data from audit_log order by seq desc limit 1"
        ).fetchone()
    return None if row is None else (row[0], row[1], row[2], json.loads(row[3]))


@pytest.mark.parametrize(
    ("name", "switch"),
    [
        (SwitchName.GIVING, GlobalSwitch.ALL_GIVING),
        (SwitchName.RECURRING, GlobalSwitch.RECURRING_RUNS),
        (SwitchName.MAIL, GlobalSwitch.OUTGOING_MAIL),
    ],
)
def test_a_global_switch_is_written_to_every_church_that_is_not_closed(
    ops: Ops, name: SwitchName, switch: GlobalSwitch
) -> None:
    """Decision 35: in every church's own log, a pending one too; never a closed one."""
    active, closed = _church(ops), _church(ops)
    pending = make_church(ops.services.pool, ops.clock).tenant_id
    with service_tx(ops.services.pool) as conn:
        ops.services.tenancy.set_status(
            conn, closed.tenant_id, TenantStatus.CLOSED, at=ops.clock.now()
        )
    closed_before = _last_entry(ops, closed.tenant_id)
    change = switches.set_global(
        ops.services, name, off=True, reason=SwitchReason.INCIDENT, at=ops.clock.now()
    )
    assert set(change.audited) == {active.tenant_id, pending}
    assert change.failed == []
    for tid in (active.tenant_id, pending):
        assert _last_entry(ops, tid) == (
            "switch.global", "operator", switch.value,
            {"is_off": True, "reason": "incident", "switch": switch.value},
        )  # fmt: skip
    assert _last_entry(ops, closed.tenant_id) == closed_before
    assert switches.status(ops.services).service.is_off(switch)


def test_giving_switched_off_globally_stops_new_gifts(ops: Ops) -> None:
    church = _church(ops)
    switches.set_global(
        ops.services, SwitchName.GIVING, off=True, reason=SwitchReason.TEST, at=ops.clock.now()
    )
    with pytest.raises(SwitchedOff), tenant_tx(ops.services.pool, church.tenant_id) as conn:
        ops.services.tenancy.require_giving_enabled(conn)
    switches.set_global(
        ops.services, SwitchName.GIVING, off=False, reason=SwitchReason.RESOLVED,
        at=ops.clock.now(),
    )  # fmt: skip
    with tenant_tx(ops.services.pool, church.tenant_id) as conn:
        ops.services.tenancy.require_giving_enabled(conn)


def test_a_church_whose_entry_cannot_be_written_is_reported_and_the_rest_go_on(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = _church(ops), _church(ops)
    real = ops.services.audit.__call__

    class Refusing:
        def __call__(self, conn: Any, **kw: Any) -> int:
            if kw["actor"].tenant_id == first.tenant_id:
                raise RuntimeError("refused")
            return real(conn, **kw)

    services = ops.services.__class__(**{**vars(ops.services), "audit": Refusing()})
    change = switches.set_global(
        services, SwitchName.MAIL, off=True, reason=SwitchReason.TEST, at=ops.clock.now()
    )
    assert change.failed == [first.tenant_id]
    assert change.audited == [second.tenant_id]
    assert switches.status(ops.services).service.outgoing_mail_off  # the switch itself held


@pytest.mark.parametrize(
    ("name", "data", "field", "off_value"),
    [
        (SwitchName.GIVING, {"giving_enabled": False}, "giving_enabled", False),
        (SwitchName.RECURRING, {"recurring_paused": True}, "recurring_paused", True),
        (SwitchName.MAIL, {"mail_paused": True}, "mail_paused", True),
    ],
)
def test_a_church_switch_is_audited_with_the_change_and_its_officers_told(
    ops: Ops, name: SwitchName, data: dict[str, bool], field: str, off_value: bool
) -> None:
    church, other = _church(ops), _church(ops)
    settings = switches.set_church(
        ops.services, church.tenant_id, name, off=True, at=ops.clock.now()
    )
    assert getattr(settings, field) is off_value
    assert _last_entry(ops, church.tenant_id) == ("switch.church", "operator", name.value, data)
    with tenant_tx(ops.services.pool, church.tenant_id) as conn:
        told = conn.execute(
            "select count(*) from outbox_emails where kind = 'officer_alert'"
            " and dedupe_key like '%switch_changed%'"
        ).fetchall()[0][0]
    assert told == 1
    state = {c.slug: c for c in switches.status(ops.services).churches}
    assert getattr(state[church.slug], field) is off_value
    assert getattr(state[other.slug], field) is not off_value
    back = switches.set_church(ops.services, church.tenant_id, name, off=False, at=ops.clock.now())
    assert getattr(back, field) is not off_value


@pytest.mark.parametrize(
    ("name", "off", "words"),
    [
        (SwitchName.MAIL, True, "The service operator turned the church's mail off."),
        (SwitchName.MAIL, False, "The service operator turned the church's mail back on."),
        (SwitchName.GIVING, True, "The service operator turned giving off"),
        (SwitchName.RECURRING, False, "The service operator started repeating gifts again."),
    ],
)
def test_the_switch_email_says_which_switch_which_way_and_who(
    ops: Ops, name: SwitchName, off: bool, words: str
) -> None:
    """R4 finding 19: the email said "turned giving on or off ... About: mail"."""
    church = ready_church(ops.services)  # type: ignore[arg-type]
    switches.set_church(ops.services, church.tenant_id, name, off=off, at=ops.clock.now())
    JobRunner(ops.services).run("outbox", only=church.tenant_id)
    sent = ops.sent.getvalue()
    assert words in sent
    assert "turned giving on or off" not in sent
