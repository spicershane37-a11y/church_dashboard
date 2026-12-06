# SPDX-License-Identifier: AGPL-3.0-or-later
"""The operator's off switches (ENGINEERING-STANDARDS S21, decision 35) and their status.

Three switches, each service-wide and per church:

=========  =====================================  ==========================================
name       service-wide (``service_switches``)    per church (``tenant_settings``)
=========  =====================================  ==========================================
giving     ``all_giving``: no new gift anywhere   ``giving_enabled`` false: none at the church
recurring  ``recurring_runs``: no recurring       ``recurring_paused``: no recurring charge
           charge anywhere                        at the church
mail       ``outgoing_mail``: no mail sent        ``mail_paused``: no mail sent for the church
=========  =====================================  ==========================================

**Each change is audited** in the church's own log, by the operator's principal
(``PrincipalKind.OPERATOR``, decision D22): a service-wide change writes ``switch.global`` to
**every** church that is not closed (decision 35), after the switch itself has changed (an
off switch takes effect first; a church whose entry could not be written is reported, never
skipped silently); a church's own switch writes ``switch.church`` in the same transaction as
the change and alerts the church's officers (``switch_changed``), since the operator acted on
their church. Turning giving off skips that day's recurring gifts for good (decision 35).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Final

from giving.contracts.audit import JsonValue, SubjectRef
from giving.contracts.authz import Principal, PrincipalKind
from giving.contracts.email import AlertCode, Recipient, RecipientKind, TemplateKind
from giving.contracts.reasons import SwitchReason
from giving.contracts.states import GlobalSwitch, TenantStatus
from giving.contracts.tenancy import Switches, TenantSettings
from giving.core.clock import local_date
from giving.db import service_tx, tenant_tx

if TYPE_CHECKING:
    from giving.core.ids import TenantId
    from giving.db.pool import Conn
    from giving.ops.compose import Services

OPERATOR_LABEL: Final = "operator"


class SwitchName(StrEnum):
    GIVING = "giving"
    RECURRING = "recurring"
    MAIL = "mail"


GLOBAL_SWITCH: Final = {
    SwitchName.GIVING: GlobalSwitch.ALL_GIVING,
    SwitchName.RECURRING: GlobalSwitch.RECURRING_RUNS,
    SwitchName.MAIL: GlobalSwitch.OUTGOING_MAIL,
}


def operator(tenant_id: TenantId) -> Principal:
    """The operator acting on one church (its entries go in that church's log)."""
    return Principal(kind=PrincipalKind.OPERATOR, tenant_id=tenant_id, label=OPERATOR_LABEL)


@dataclass
class GlobalChange:
    """A service-wide change: the churches whose log has its entry, and those it failed for."""

    switch: GlobalSwitch
    off: bool
    audited: list[TenantId] = field(default_factory=list)
    failed: list[TenantId] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class ChurchSwitches:
    slug: str
    status: TenantStatus
    giving_enabled: bool
    recurring_paused: bool
    mail_paused: bool


@dataclass(frozen=True, slots=True)
class SwitchStatus:
    service: Switches
    churches: tuple[ChurchSwitches, ...]


def set_global(
    s: Services, name: SwitchName, *, off: bool, reason: SwitchReason, at: datetime
) -> GlobalChange:
    """Change a service-wide switch, then write ``switch.global`` to every church that is not
    closed, each in its own transaction (one failure never stops the rest, R2)."""
    switch = GLOBAL_SWITCH[name]
    with service_tx(s.pool) as conn:
        s.tenancy.set_global_switch(
            conn, switch, off=off, reason=reason, changed_by=OPERATOR_LABEL, at=at
        )
        churches = [
            tid
            for tid in s.tenancy.churches_for_mail(conn)
            if _status(s, conn, tid) is not TenantStatus.CLOSED
        ]
    change = GlobalChange(switch=switch, off=off)
    data: dict[str, JsonValue] = {"switch": switch.value, "is_off": off, "reason": reason.value}
    for tenant_id in churches:
        try:
            with tenant_tx(s.pool, tenant_id) as conn:
                s.audit(
                    conn,
                    actor=operator(tenant_id),
                    action="switch.global",
                    subject=SubjectRef(kind="switch", id=switch.value),
                    data=data,
                    occurred_at=at,
                    vault=s.vault,
                )
        except Exception:  # noqa: BLE001 - R1: reported to the operator, never skipped silently
            change.failed.append(tenant_id)
            continue
        change.audited.append(tenant_id)
    return change


def set_church(
    s: Services, tenant_id: TenantId, name: SwitchName, *, off: bool, at: datetime
) -> TenantSettings:
    """Change one church's switch as the operator: the change, its ``switch.church`` entry
    and the officers' alert in one transaction."""
    with tenant_tx(s.pool, tenant_id) as conn:
        if name is SwitchName.GIVING:
            settings = s.tenancy.set_church_switches(conn, at=at, giving_enabled=not off)
            data: dict[str, JsonValue] = {"giving_enabled": not off}
        elif name is SwitchName.RECURRING:
            settings = s.tenancy.set_church_switches(conn, at=at, recurring_paused=off)
            data = {"recurring_paused": off}
        else:
            settings = s.tenancy.set_church_switches(conn, at=at, mail_paused=off)
            data = {"mail_paused": off}
        s.audit(
            conn,
            actor=operator(tenant_id),
            action="switch.church",
            subject=SubjectRef(kind="switch", id=name.value),
            data=data,
            occurred_at=at,
            vault=s.vault,
        )
        s.outbox(
            conn,
            kind=TemplateKind.OFFICER_ALERT,
            recipient=Recipient(RecipientKind.OFFICERS),
            params={
                "alert": AlertCode.SWITCH_CHANGED.value,
                # Which switch, which way, and that the operator did it (R4 finding 19):
                # ``notify.templates.switch_sentence`` reads it back.
                "subject_id": f"{name.value}.{'off' if off else 'on'}.operator",
                "day": local_date(at, settings.time_zone).isoformat(),
            },
            vault=s.vault,
            at=at,
        )
    return settings


def status(s: Services) -> SwitchStatus:
    """Every switch: the service-wide ones and each church's (no giver data)."""
    with service_tx(s.pool) as conn:
        service = s.tenancy.switches(conn)
        records = [s.tenancy.tenant_by_id(conn, tid) for tid in s.tenancy.churches_for_mail(conn)]
    churches = []
    for record in records:
        if record is None:  # pragma: no cover - a church is never deleted
            continue
        with tenant_tx(s.pool, record.id) as conn:  # the switches only: no key is opened
            settings = s.tenancy.get_switch_settings(conn)
        churches.append(
            ChurchSwitches(
                slug=record.slug,
                status=record.status,
                giving_enabled=settings.giving_enabled,
                recurring_paused=settings.recurring_paused,
                mail_paused=settings.mail_paused,
            )
        )
    return SwitchStatus(service=service, churches=tuple(churches))


def _status(s: Services, conn: Conn, tenant_id: TenantId) -> TenantStatus | None:
    record = s.tenancy.tenant_by_id(conn, tenant_id)
    return None if record is None else record.status
