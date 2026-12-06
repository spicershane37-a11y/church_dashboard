# SPDX-License-Identifier: AGPL-3.0-or-later
"""The pure rules of P01: what a church's address, name and settings must look like, which
status moves a church may make for itself, and when giving is switched off.

No database and no clock here, so every rule can be tested over wide inputs. The database
checks the same things where it can (migration 0001); these checks run first so that a bad
value is refused with ``InvalidInput`` and a plain message, and so that the parts the
database cannot check (for example "the giver role acts only on its own records" inside the
policy JSON) are checked at all.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping
from datetime import datetime
from enum import StrEnum
from typing import Final, Protocol, Self

from giving.contracts.authz import Action, ChurchPolicy, Role
from giving.contracts.reasons import SwitchReason
from giving.contracts.settings import FeeRates
from giving.contracts.states import GlobalSwitch, TenantStatus
from giving.contracts.tenancy import Switches
from giving.core.clock import zone
from giving.core.errors import InvalidInput

SLUG_PATTERN: Final = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
"""The same pattern as the ``tenants.slug`` CHECK (a test compares the two). Always used
with ``fullmatch``: ``$`` alone would accept a trailing newline."""

LABEL_PATTERN: Final = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
"""An operator or system label (``service_switches.changed_by``)."""

MAX_DISPLAY_NAME: Final = 200

CHURCH_STATUS_MOVES: Final[frozenset[tuple[TenantStatus, TenantStatus]]] = frozenset(
    {
        (TenantStatus.PENDING, TenantStatus.ACTIVE),
        (TenantStatus.ACTIVE, TenantStatus.PENDING),
    }
)
"""The only status moves a church may make in its own transaction: start taking gifts once
it is ready, and step back to ``pending`` (for example to replace its processor account).
Suspending, un-suspending and closing are the operator's, in service scope: a suspended
church must not be able to lift its own suspension."""


class BlockReason(StrEnum):
    """Why ``require_giving_enabled`` refused, as a code (it reaches logs; no free text)."""

    ALL_GIVING_OFF = "all_giving_off"
    CHURCH_NOT_ACTIVE = "church_not_active"
    CHURCH_GIVING_OFF = "church_giving_off"
    RECURRING_RUNS_OFF = "recurring_runs_off"
    RECURRING_PAUSED = "recurring_paused"


def check_slug(slug: str) -> str:
    """A church's address part: lower-case letters, digits and inner hyphens, 1 to 63."""
    if not SLUG_PATTERN.fullmatch(slug):
        raise InvalidInput("a church address is 1 to 63 lower-case letters, digits and hyphens")
    return slug


def check_display_name(name: str) -> str:
    """The church's public name: 1 to 200 characters, no surrounding spaces, no control
    characters."""
    if not 1 <= len(name) <= MAX_DISPLAY_NAME or name != name.strip():
        raise InvalidInput("a church name is 1 to 200 characters with no surrounding spaces")
    if any(unicodedata.category(ch).startswith("C") for ch in name):
        raise InvalidInput("a church name cannot hold control characters")
    return name


def check_label(label: str) -> str:
    """An operator or system label: never a person's name."""
    if not LABEL_PATTERN.fullmatch(label):
        raise InvalidInput("a label is lower-case letters, digits and _ . -")
    return label


def check_instant(at: datetime) -> datetime:
    """Every time written comes from the injected clock and is aware (decision D8)."""
    if at.tzinfo is None or at.utcoffset() is None:
        raise InvalidInput("a time must be timezone-aware")
    return at


def check_time_zone_here(name: str) -> str:
    """The zone must be known to this program as well as to the database: every "which day"
    of the church is worked out here with ``core.clock.local_date``."""
    zone(name)
    return name


class _Setting(Protocol):
    def to_json(self) -> Mapping[str, object]: ...

    @classmethod
    def from_json(cls, data: Mapping[str, object]) -> Self: ...


def checked_json[T: _Setting](value: T) -> dict[str, object]:
    """The JSON to store for ``value``, only after it has passed its type's ``from_json``.

    The value is written out and read back, so its checks run again on exactly what will be
    stored. This catches a value whose checks were bypassed after it was made (its mapping
    fields are ordinary dictionaries and can be changed in place). The read-back must equal
    the value; what is returned is the read-back's own JSON."""
    parsed = type(value).from_json(dict(value.to_json()))
    if parsed != value:
        raise InvalidInput(f"{type(value).__name__} does not survive being stored")
    return dict(parsed.to_json())


def known[E: StrEnum](kind: type[E], value: str, label: str) -> E:
    """``value`` as a member of ``kind``, or ``InvalidInput`` (review T10: the operator's
    command line passes plain text, and a bad value is bad input, not a program error)."""
    try:
        return kind(value)
    except ValueError as exc:
        raise InvalidInput(f"unknown {label}") from exc


def _code(value: object) -> str:
    if value is None:
        return "none"
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def policy_changes(before: ChurchPolicy, after: ChurchPolicy) -> list[str]:
    """What a policy change did, as codes only (review T8), for the ``changed`` list of a
    ``settings.update`` audit entry: ``policy.widen.leader+view_deposits`` (an action added
    to a role's widening), ``policy.narrow.reviewer-view_totals`` (removed), and
    ``policy.small_group_threshold:3>5`` (a value, before and after). Empty if equal."""
    changes: list[str] = []
    for table in ("widen", "narrow"):
        old_table: Mapping[Role, frozenset[Action]] = getattr(before, table)
        new_table: Mapping[Role, frozenset[Action]] = getattr(after, table)
        for role in sorted(set(old_table) | set(new_table)):
            old = old_table.get(role, frozenset())
            new = new_table.get(role, frozenset())
            changes += [f"policy.{table}.{role.value}+{a.value}" for a in sorted(new - old)]
            changes += [f"policy.{table}.{role.value}-{a.value}" for a in sorted(old - new)]
    for name in ("reviewer_enabled", "small_group_threshold", "signoffs_required",
                 "totals_cadence"):  # fmt: skip
        was, now = getattr(before, name), getattr(after, name)
        if was != now:
            changes.append(f"policy.{name}:{_code(was)}>{_code(now)}")
    return changes


def fee_rate_changes(before: FeeRates, after: FeeRates) -> list[str]:
    """What a fee-rate change did, in basis points and cents (review T8):
    ``fee_rates.card.pct_bp:290>350``, ``fee_rates.bank.cap_cents:500>none``."""
    changes: list[str] = []
    for method in ("card", "bank"):
        was, now = getattr(before, method).to_json(), getattr(after, method).to_json()
        changes += [
            f"fee_rates.{method}.{key}:{_code(was[key])}>{_code(now[key])}"
            for key in ("pct_bp", "fixed_cents", "cap_cents")
            if was[key] != now[key]
        ]
    return changes


def switches_from_rows(rows: Iterable[tuple[str, bool]]) -> Switches:
    """The global switches from ``service_switches`` rows. A switch whose row is missing
    or unknown counts as **off**: the service fails closed."""
    found = dict(rows)
    return Switches(
        all_giving_off=found.get(GlobalSwitch.ALL_GIVING.value, True) is not False,
        recurring_runs_off=found.get(GlobalSwitch.RECURRING_RUNS.value, True) is not False,
        outgoing_mail_off=found.get(GlobalSwitch.OUTGOING_MAIL.value, True) is not False,
    )


def block_reason(
    switches: Switches,
    status: TenantStatus,
    *,
    giving_enabled: bool,
    recurring_paused: bool,
    recurring: bool,
) -> BlockReason | None:
    """Why giving is off for this church now, or ``None`` if it may go ahead
    (``TenancyApi.require_giving_enabled``). Feature flags are deliberately not consulted:
    turning a feature off stops new gifts of that kind at checkout, but does not stop the
    schedules a giver already has (``contracts.settings.Features``)."""
    if switches.is_off(GlobalSwitch.ALL_GIVING):
        return BlockReason.ALL_GIVING_OFF
    if status is not TenantStatus.ACTIVE:
        return BlockReason.CHURCH_NOT_ACTIVE
    if not giving_enabled:
        return BlockReason.CHURCH_GIVING_OFF
    if recurring and switches.is_off(GlobalSwitch.RECURRING_RUNS):
        return BlockReason.RECURRING_RUNS_OFF
    if recurring and recurring_paused:
        return BlockReason.RECURRING_PAUSED
    return None


def check_switch_reason(*, off: bool, reason: SwitchReason) -> SwitchReason:
    """``resolved`` is the reason for switching back on, never for switching off."""
    if off and reason is SwitchReason.RESOLVED:
        raise InvalidInput("'resolved' is a reason for switching on, not off")
    return reason
