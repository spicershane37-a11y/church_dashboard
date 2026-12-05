# SPDX-License-Identifier: AGPL-3.0-or-later
"""Who may see and do what (BUILD.md 4.5, decision D17, PLAN 5.3, ENGINEERING-STANDARDS S4).

One function decides: ``authz.decide(principal, action, resource, policy) -> Decision``,
built by P10 to the ``DecideFunction`` signature below. No route, query or template makes
its own privacy decision.

The default table (``DEFAULT_PERMISSIONS``) is PLAN 5.3 written as data. A church's policy
(``ChurchPolicy``) can widen or narrow it, role by role; nothing else can.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Final, Protocol

from giving.contracts.reasons import AccessReason
from giving.core.errors import InvalidInput
from giving.core.ids import GiverId, TenantId, UserId

if TYPE_CHECKING:
    from giving.db.pool import Conn

_LABEL = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")


class Role(StrEnum):
    GIVER = "giver"  # a person who gives; sees only their own records
    OFFICER = "officer"  # runs the church's giving: settings, switches, sign-off; sees totals
    STEWARD = "steward"  # opens one giver's record to fix a problem, giving a reason each time
    BOOKKEEPER = "bookkeeper"  # deposits by fund, fees and corrections; no names
    LEADER = "leader"  # leaders and staff: totals by fund and period only
    REVIEWER = "reviewer"  # audit: totals and the access log; off unless the church enables it


CHURCH_ROLES: Final[frozenset[Role]] = frozenset(Role) - {Role.GIVER}
"""Roles held by church users (``user_roles.role``). ``giver`` is never stored there."""


class Action(StrEnum):
    # A giver, about their own records only.
    VIEW_OWN_GIVING = "view_own_giving"  # own gifts, schedules, saved methods (brand, last 4)
    MANAGE_OWN_GIVING = "manage_own_giving"  # change, pause, stop own schedules; remove methods
    VIEW_OWN_STATEMENTS = "view_own_statements"
    # Totals and money, with no names.
    VIEW_TOTALS = "view_totals"  # by fund and period; small groups hidden
    VIEW_DEPOSITS = "view_deposits"  # each payout by fund, fees and corrections
    SIGN_OFF_MONTH = "sign_off_month"
    VIEW_RATE_STATE = "view_rate_state"
    RECORD_RATE_DECISION = "record_rate_decision"  # "Stripe said yes / no"
    # One giver's record (the steward). Reason and fresh sign-in required; always logged.
    LOOK_UP_GIVER = "look_up_giver"
    RESEND_STATEMENT = "resend_statement"
    # The record of who did what.
    VIEW_AUDIT_LOG = "view_audit_log"
    EXPORT_AUDIT_LOG = "export_audit_log"
    # Running the church's giving.
    MANAGE_SETTINGS = "manage_settings"  # profile, limits, features, wording, this policy
    MANAGE_FUNDS = "manage_funds"
    MANAGE_USERS = "manage_users"  # invite people, grant and remove roles
    MANAGE_PROCESSOR = "manage_processor"  # paste or replace keys, run the capability probe
    OPERATE_SWITCHES = "operate_switches"  # the church's off switch, pause all recurring
    EXPORT_CHURCH_DATA = "export_church_data"  # everything, names included: granted to nobody
    #                                            by default; the church's policy must add it
    # The program itself.
    SEND_MESSAGE = "send_message"  # open a giver's or user's address to send them an email


OWN_RECORD_ACTIONS: Final[frozenset[Action]] = frozenset(
    {Action.VIEW_OWN_GIVING, Action.MANAGE_OWN_GIVING, Action.VIEW_OWN_STATEMENTS}
)
"""Actions about the principal's own records; the resource's ``owner_giver_id`` must match.
These are the only actions the ``giver`` role can ever hold."""

REASON_REQUIRED: Final[frozenset[Action]] = frozenset(
    {
        Action.LOOK_UP_GIVER,
        Action.RESEND_STATEMENT,
        Action.EXPORT_AUDIT_LOG,
        Action.EXPORT_CHURCH_DATA,
    }
)
"""The principal must give a reason: ``Principal.reason_code`` (a
``contracts.reasons.AccessReason``), plus their own words in ``Principal.reason_note`` when
the code is in ``REASON_NOTE_REQUIRED``. The code goes in the audit log; the words are
sealed there (decision D27)."""

STEP_UP_REQUIRED: Final[frozenset[Action]] = frozenset(
    {
        Action.LOOK_UP_GIVER,
        Action.RESEND_STATEMENT,
        Action.EXPORT_AUDIT_LOG,
        Action.EXPORT_CHURCH_DATA,
        Action.MANAGE_SETTINGS,
        Action.MANAGE_USERS,
        Action.MANAGE_PROCESSOR,
        Action.OPERATE_SWITCHES,
    }
)
"""The principal must have confirmed a fresh authenticator code (decision D16, S13)."""

MIN_REASON_LENGTH: Final = 10

MIN_SMALL_GROUP_THRESHOLD: Final = 3
"""A total from fewer givers than this is always hidden; no church policy can lower it."""

SYSTEM_ACTIONS: Final[frozenset[Action]] = frozenset({Action.SEND_MESSAGE})
"""The only actions a ``SYSTEM`` principal is ever allowed, and only a system principal:
P11 opening a recipient's address to send them a message. No role holds them."""

AUDITED: Final[frozenset[Action]] = frozenset(Action) - OWN_RECORD_ACTIONS - SYSTEM_ACTIONS
"""Every allowed action by a church user is written to the church's audit log."""


DEFAULT_PERMISSIONS: Final[Mapping[Role, frozenset[Action]]] = {
    Role.GIVER: OWN_RECORD_ACTIONS,
    Role.LEADER: frozenset({Action.VIEW_TOTALS}),
    Role.BOOKKEEPER: frozenset({Action.VIEW_TOTALS, Action.VIEW_DEPOSITS}),
    Role.STEWARD: frozenset({Action.LOOK_UP_GIVER, Action.RESEND_STATEMENT}),
    Role.REVIEWER: frozenset({Action.VIEW_TOTALS, Action.VIEW_AUDIT_LOG, Action.EXPORT_AUDIT_LOG}),
    Role.OFFICER: frozenset(
        {
            Action.VIEW_TOTALS,
            Action.VIEW_DEPOSITS,
            Action.SIGN_OFF_MONTH,
            Action.VIEW_RATE_STATE,
            Action.RECORD_RATE_DECISION,
            Action.VIEW_AUDIT_LOG,
            Action.MANAGE_SETTINGS,
            Action.MANAGE_FUNDS,
            Action.MANAGE_USERS,
            Action.MANAGE_PROCESSOR,
            Action.OPERATE_SWITCHES,
        }
    ),
}
"""PLAN 5.3 as data. Notes:

* Nobody but a giver (about themselves) and the steward (with a reason) sees a name or an
  individual amount. The bookkeeper sees deposit lines with amounts but no names.
* ``officer`` is not a row in PLAN 5.3; this build gives officers the running of the church's
  giving (settings, switches, sign-off, the monthly log summary) and totals, no names.
* ``reviewer`` holds nothing unless ``ChurchPolicy.reviewer_enabled`` is true.
* An officer can grant roles to others and is logged doing so. **An officer may never grant
  themselves the steward role** (decision D34): the database refuses a ``user_roles`` row for
  ``steward`` whose ``granted_by`` is missing or is the user themselves, so a second officer
  must do it. P10 refuses it first with a clear message.
"""


class PrincipalKind(StrEnum):
    GIVER = "giver"
    USER = "user"  # a church person signed in with link and authenticator code
    OPERATOR = "operator"  # the service operator, command line only (decision D22)
    SYSTEM = "system"  # the program itself: scheduler, webhooks, reconcile
    ANONYMOUS = "anonymous"  # not signed in (the public giving page)


@dataclass(frozen=True, slots=True)
class Principal:
    """Who is asking, for one request.

    ``giver_id`` is set exactly for ``giver``; ``user_id`` exactly for ``user``. ``roles`` is
    ``{giver}`` for a giver, the church roles held for a user, and empty otherwise.
    ``stepped_up``: a fresh authenticator code was confirmed within
    ``contracts.auth.STEP_UP_MAX_AGE``. ``reason_code`` / ``reason_note``: why the person is
    doing this, for ``REASON_REQUIRED`` actions (the note is their own words; it is hidden
    from ``repr`` and only ever stored sealed). ``label`` names an operator or system actor
    (for example ``"scheduler"``): lower-case letters, digits, ``_ . -``.

    How a request gets its principal is ``contracts.auth.AuthApi.principal_for``: the session row
    names a giver or a user; a user's roles are read from ``user_roles`` on every request,
    never kept in the session.
    """

    kind: PrincipalKind
    tenant_id: TenantId | None
    giver_id: GiverId | None = None
    user_id: UserId | None = None
    roles: frozenset[Role] = frozenset()
    stepped_up: bool = False
    reason_code: AccessReason | None = None
    reason_note: str | None = field(default=None, repr=False)
    label: str | None = None

    def __post_init__(self) -> None:
        if self.label is not None and not _LABEL.match(self.label):
            raise InvalidInput("a label is lower-case letters, digits and _ . -")
        if self.reason_note is not None and self.reason_code is None:
            raise InvalidInput("a reason note goes with a reason code")
        if (self.kind is PrincipalKind.GIVER) != (self.giver_id is not None):
            raise InvalidInput("giver_id is set exactly for a giver")
        if (self.kind is PrincipalKind.USER) != (self.user_id is not None):
            raise InvalidInput("user_id is set exactly for a church user")
        if self.kind is PrincipalKind.GIVER and self.roles != {Role.GIVER}:
            raise InvalidInput("a giver holds exactly the giver role")
        if self.kind is PrincipalKind.USER and not self.roles <= CHURCH_ROLES:
            raise InvalidInput("a church user holds only church roles")
        if self.kind not in {PrincipalKind.GIVER, PrincipalKind.USER} and self.roles:
            raise InvalidInput("only givers and church users hold roles")
        if self.kind in {PrincipalKind.OPERATOR, PrincipalKind.SYSTEM} and not self.label:
            raise InvalidInput("an operator or system principal needs a label")

    @property
    def actor_id(self) -> str:
        """How this principal is named in the audit log (never a name or email)."""
        if self.giver_id is not None:
            return str(self.giver_id)
        if self.user_id is not None:
            return str(self.user_id)
        return self.label or "anonymous"


class ResourceKind(StrEnum):
    GIFT = "gift"
    SCHEDULE = "schedule"
    STATEMENT = "statement"
    PAYMENT_METHOD = "payment_method"
    GIVER_RECORD = "giver_record"
    TOTALS = "totals"
    DEPOSIT = "deposit"
    AUDIT_LOG = "audit_log"
    SETTINGS = "settings"
    FUND = "fund"
    USER = "user"
    PROCESSOR_ACCOUNT = "processor_account"
    RATE_STATE = "rate_state"
    MONTH_SIGNOFF = "month_signoff"
    SWITCH = "switch"
    CHURCH_EXPORT = "church_export"


@dataclass(frozen=True, slots=True)
class Resource:
    """What is being asked about.

    ``owner_giver_id``: whose record it is, for giver-owned kinds (gift, schedule, statement,
    payment method, giver record). ``group_size``: for ``totals``, how many distinct givers
    are behind the figure, so that small groups can be hidden. ``ref``: our id of the thing,
    if there is one.
    """

    kind: ResourceKind
    tenant_id: TenantId
    owner_giver_id: GiverId | None = None
    group_size: int | None = None
    ref: str | None = None


class Effect(StrEnum):
    ALLOW = "allow"
    DENY = "deny"


class Field(StrEnum):
    """Things a decision can require to be withheld from what is shown or downloaded."""

    GIVER_NAME = "giver_name"
    GIVER_EMAIL = "giver_email"
    GIVER_ID = "giver_id"
    INDIVIDUAL_AMOUNT = "individual_amount"
    PAYMENT_METHOD = "payment_method"  # brand and last four
    TOTAL_FIGURE = "total_figure"  # a total from a group smaller than the threshold


class DenyReason(StrEnum):
    WRONG_CHURCH = "wrong_church"
    NOT_PERMITTED = "not_permitted"
    NOT_OWNER = "not_owner"
    REASON_REQUIRED = "reason_required"
    STEP_UP_REQUIRED = "step_up_required"
    REVIEWER_DISABLED = "reviewer_disabled"


@dataclass(frozen=True, slots=True)
class Decision:
    """The answer. When ``effect`` is ``deny``, ``deny_reason`` says why and the caller shows
    "not found" (for another church's or another giver's records) or "not allowed"; it never
    shows the record. When ``allow``, every field in ``redact`` must be withheld, and if
    ``must_audit`` the caller writes the audit entry in the same transaction before
    returning anything."""

    effect: Effect
    redact: frozenset[Field] = frozenset()
    must_audit: bool = False
    deny_reason: DenyReason | None = None

    def __post_init__(self) -> None:
        if (self.effect is Effect.DENY) != (self.deny_reason is not None):
            raise InvalidInput("deny_reason is set exactly when the decision is deny")

    @property
    def allowed(self) -> bool:
        return self.effect is Effect.ALLOW


@dataclass(frozen=True, slots=True)
class ChurchPolicy:
    """The church's choices about privacy (PLAN 1.7 and 5.5). Stored as JSON in
    ``tenant_settings.policy`` using ``to_json``.

    ``widen`` and ``narrow`` change the default table role by role: effective permissions
    are ``(DEFAULT_PERMISSIONS[role] | widen[role]) - narrow[role]``. The ``giver`` role can
    never be widened beyond ``OWN_RECORD_ACTIONS``. ``small_group_threshold``: a total from
    fewer givers than this is hidden (default 3, the floor: a church may raise it but never
    lower it below ``MIN_SMALL_GROUP_THRESHOLD``; decision D26, the database checks it too).
    ``signoffs_required``: how many different people sign each month.
    """

    widen: Mapping[Role, frozenset[Action]] = field(default_factory=dict)
    narrow: Mapping[Role, frozenset[Action]] = field(default_factory=dict)
    reviewer_enabled: bool = False
    small_group_threshold: int = 3
    signoffs_required: int = 1

    def __post_init__(self) -> None:
        if not self.widen.get(Role.GIVER, frozenset()) <= OWN_RECORD_ACTIONS:
            raise InvalidInput("the giver role can only ever act on the giver's own records")
        if not MIN_SMALL_GROUP_THRESHOLD <= self.small_group_threshold <= 100:
            raise InvalidInput("small_group_threshold must be from 3 to 100")
        if not 1 <= self.signoffs_required <= 5:
            raise InvalidInput("signoffs_required must be from 1 to 5")

    def permissions(self, role: Role) -> frozenset[Action]:
        """The effective permissions of ``role`` under this policy (before
        ``reviewer_enabled``, which ``decide`` applies)."""
        base = DEFAULT_PERMISSIONS[role] | self.widen.get(role, frozenset())
        return base - self.narrow.get(role, frozenset())

    def to_json(self) -> dict[str, object]:
        """The exact JSON object stored in ``tenant_settings.policy``. Lists are sorted."""
        return {
            "version": 1,
            "widen": {r.value: sorted(a.value for a in acts) for r, acts in self.widen.items()},
            "narrow": {r.value: sorted(a.value for a in acts) for r, acts in self.narrow.items()},
            "reviewer_enabled": self.reviewer_enabled,
            "small_group_threshold": self.small_group_threshold,
            "signoffs_required": self.signoffs_required,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, object]) -> ChurchPolicy:
        """Read back ``to_json`` output. An empty object gives the defaults."""
        if data.get("version", 1) != 1:
            raise InvalidInput("unknown policy version")

        def table(name: str) -> dict[Role, frozenset[Action]]:
            raw = data.get(name, {})
            if not isinstance(raw, Mapping):
                raise InvalidInput(f"policy.{name} must be an object")
            try:
                return {
                    Role(role): frozenset(Action(a) for a in actions)
                    for role, actions in raw.items()
                }
            except (ValueError, TypeError) as exc:
                raise InvalidInput(f"policy.{name} names an unknown role or action") from exc

        reviewer = data.get("reviewer_enabled", False)
        if not isinstance(reviewer, bool):
            raise InvalidInput("policy.reviewer_enabled must be true or false")
        return cls(
            widen=table("widen"),
            narrow=table("narrow"),
            reviewer_enabled=reviewer,
            small_group_threshold=_whole(
                data.get("small_group_threshold", 3), "small_group_threshold"
            ),
            signoffs_required=_whole(data.get("signoffs_required", 1), "signoffs_required"),
        )


def _whole(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise InvalidInput(f"policy.{name} must be a whole number")
    return value


class DecideFunction(Protocol):
    """The signature of ``authz.decide``. Pure: no database, no clock, no input or output.

    Rules it must apply, in order: a resource of another church is denied (``wrong_church``);
    a ``SYSTEM`` principal is allowed exactly ``SYSTEM_ACTIONS`` (with no redaction and no
    audit) and nothing else, and no other principal is ever allowed them;
    a reviewer is denied while ``reviewer_enabled`` is false; the action must be in the
    effective permissions of one of the principal's roles; own-record actions need
    ``resource.owner_giver_id == principal.giver_id``; ``REASON_REQUIRED`` actions need a
    ``reason_code``, and for a code in ``REASON_NOTE_REQUIRED`` a ``reason_note`` of at least
    ``MIN_REASON_LENGTH`` characters (``reason_required`` otherwise); ``STEP_UP_REQUIRED``
    actions need ``stepped_up``. Allowed decisions set ``must_audit`` for ``AUDITED`` actions and
    redact by role: identity fields for everyone but the steward and the record's own
    giver; ``total_figure`` when ``group_size`` is below ``small_group_threshold``.
    """

    def __call__(
        self, principal: Principal, action: Action, resource: Resource, policy: ChurchPolicy
    ) -> Decision: ...


class RolesApi(Protocol):
    """Granting and removing church roles (``user_roles``): P10, after ``decide`` allowed
    ``MANAGE_USERS`` for ``by``. The only writer of ``user_roles``."""

    def grant_role(
        self, conn: Conn, user_id: UserId, role: Role, *, by: Principal, at: datetime
    ) -> None:
        """Grant ``role`` (never ``giver``). Refuses (``PermissionDenied``) ``steward`` for
        ``by``'s own user id (decision D34; the database refuses it too). Audited."""
        ...

    def remove_role(
        self, conn: Conn, user_id: UserId, role: Role, *, by: Principal, at: datetime
    ) -> None: ...
