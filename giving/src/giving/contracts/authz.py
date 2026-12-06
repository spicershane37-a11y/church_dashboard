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
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, Protocol
from uuid import UUID

from giving.contracts.reasons import AccessReason
from giving.core.errors import InvalidInput, PermissionDenied
from giving.core.ids import FundId, GiverId, TenantId, UserId
from giving.core.money import SignedCents

if TYPE_CHECKING:
    from giving.core.ids import PayoutId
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
    EXPORT_CHURCH_DATA = "export_church_data"  # everything; names only when the steward role
    #                                            holds it (decision 19), with a reason; granted
    #                                            to nobody by default
    # Added after the Phase 1 reviews (DECISIONS-AFTER-REVIEW 8, 13, item 82 of contract-gaps).
    VIEW_DEPOSIT_LINES = "view_deposit_lines"  # one deposit's lines, gift by gift: steward only
    SETTLE_UNKNOWN = "settle_unknown"  # an officer settles a gift whose outcome is unknown
    ACKNOWLEDGE_DEPOSIT_LINE = "acknowledge_deposit_line"  # explain a processor line (D-2)
    # Added by the remaining screens (build-notes/screens.md).
    VIEW_ALERTS = "view_alerts"  # the list of past officer alerts: what, when, sent or not
    # Added in fix round 3 (item 4).
    EXPLAIN_UNMATCHED_PAYMENT = "explain_unmatched_payment"  # the steward explains one
    #   payment no gift's in a deposit (refunded, or not a gift): steward only, with a reason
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
        Action.VIEW_DEPOSIT_LINES,
        Action.EXPLAIN_UNMATCHED_PAYMENT,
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
        Action.VIEW_DEPOSIT_LINES,
        Action.SETTLE_UNKNOWN,
        Action.ACKNOWLEDGE_DEPOSIT_LINE,
        Action.EXPLAIN_UNMATCHED_PAYMENT,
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
    Role.STEWARD: frozenset(
        {
            Action.LOOK_UP_GIVER,
            Action.RESEND_STATEMENT,
            Action.VIEW_DEPOSIT_LINES,
            Action.EXPLAIN_UNMATCHED_PAYMENT,
        }
    ),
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
            Action.SETTLE_UNKNOWN,
            Action.ACKNOWLEDGE_DEPOSIT_LINE,
            Action.VIEW_ALERTS,
        }
    ),
}
"""PLAN 5.3 as data. Notes:

* Nobody but a giver (about themselves) and the steward (with a reason) sees a name or an
  individual amount. **Deposits (decision 13)** are shown to officers and the bookkeeper as
  totals by fund per deposit (``DepositView``), never gift by gift; the individual lines
  (``VIEW_DEPOSIT_LINES``) are the steward's only, with a reason, logged. So is explaining
  one payment in a deposit that is no gift's (``EXPLAIN_UNMATCHED_PAYMENT``, fix-round-3
  item 4): officers and the bookkeeper see only that a deposit has something to explain.
* ``officer`` is not a row in PLAN 5.3; this build gives officers the running of the church's
  giving (settings, switches, sign-off, the monthly log summary) and totals, no names.
* ``reviewer`` holds nothing unless ``ChurchPolicy.reviewer_enabled`` is true.
* An officer can grant roles to others and is logged doing so. **An officer may never grant
  themselves the steward role** (decision D34): the database refuses a ``user_roles`` row for
  ``steward`` whose ``granted_by`` is missing or is the user themselves, so a second officer
  must do it. P10 refuses it first with a clear message. **A steward grant takes effect only
  ``STEWARD_GRANT_DELAY`` after it is made** (decision 16), every officer is emailed at once,
  and any officer may cancel it before then (``RolesApi``).
* ``POLICY_FLOOR``: no church policy can take from the officer role the right to manage
  settings, to use the church's off switch, or to manage roles (decision 18).
"""

POLICY_FLOOR: Final[frozenset[Action]] = frozenset(
    {Action.MANAGE_SETTINGS, Action.OPERATE_SWITCHES, Action.MANAGE_USERS}
)
"""Actions the officer role always keeps: ``ChurchPolicy`` refuses to narrow them away
(decision 18), so a church can never lock itself out of its settings, its off switch, or
the granting of roles."""

STEWARD_GRANT_DELAY: Final = timedelta(hours=24)
"""How long after it is granted a steward role takes effect (decision 16). The database
function ``role_grant`` refuses a steward row whose ``effective_at`` is earlier."""

OFFICER_GRANT_DELAY: Final = timedelta(hours=24)
"""How long after an officer makes someone an officer it takes effect (hardening fix A
item 2), except for a church's first officer ever. Every officer and the church's contact
address are told at once; any officer may cancel it before then. ``role_grant`` refuses an
earlier ``effective_at`` (migration 0009)."""

OPERATOR_OFFICER_DELAY: Final = timedelta(hours=72)
"""How long after the operator adds an officer to a church that has had officers but has no
active one (recovery) it takes effect (fix A item 3). The contact address is told, with a
link that cancels it. The operator cannot add an officer to a church that has an active one."""

ELIGIBLE_OFFICER_AGE: Final = timedelta(days=7)
"""An officer may be the second person on another officer's change, or grant a steward, only
once their officer role is this old (fix A item 2; ``officer_eligible``, migration 0009)."""

NOT_BROUGHT_IN_WITHIN: Final = timedelta(days=30)
"""... and only if the proposer (or the steward's grantee) did not invite them or give them
a role within this time, nor the other way round for a steward grant."""

NO_SECOND_OFFICER_WAIT: Final = timedelta(days=7)
"""A sensitive change in a church with no eligible second officer takes effect this long
after every officer and the contact address were told, unless an officer cancels it."""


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
    session_id: UUID | None = None
    """The session a giver or church user is acting in (``principal_for``), so that what a
    person proposes or approves is bound to it (fix-integrity item 2)."""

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
    ALERTS = "alerts"  # the church's past officer alerts (no giver data)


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


class _Minter:
    """The private proof that ``authz`` made a decision. Only ``mint_decision`` holds it."""

    __slots__ = ()


_MINTER: Final = _Minter()


def _binding(
    effect: Effect,
    redact: frozenset[Field],
    must_audit: bool,
    tenant_id: TenantId | None,
    actor_id: str | None,
    action: Action | None,
    resource: Resource | None,
) -> int:
    return hash((_MINTER, effect, redact, must_audit, tenant_id, actor_id, action, resource))


@dataclass(frozen=True, slots=True)
class Decision:
    """The answer. When ``effect`` is ``deny``, ``deny_reason`` says why and the caller shows
    "not found" (for another church's or another giver's records) or "not allowed"; it never
    shows the record. When ``allow``, every field in ``redact`` must be withheld, and if
    ``must_audit`` the caller writes the audit entry in the same transaction before
    returning anything.

    **Bound and mintable only by authz (decision 14; review vault-givers F1, authz F12).**
    An allowing decision names the church (``tenant_id``), the principal (``actor_id``,
    ``Principal.actor_id``), the ``action`` and the one ``resource`` it was made for, and
    carries ``proof``: a value only ``mint_decision`` can make, which also covers every other
    field, so a decision copied with ``dataclasses.replace`` and pointed at another resource
    is refused when it is built. Constructing ``Decision(effect=ALLOW, ...)`` anywhere raises
    ``InvalidInput``; ``mint_decision`` is called only by ``giving.authz`` (a source scan,
    ``tests/security/test_decisions_are_minted_by_authz.py``, fails on any other caller).
    A deny needs no proof and binds nothing. Whoever acts on a decision checks it with
    ``require_decision_for`` (``GiversApi.read_identity`` does, for the one giver).
    """

    effect: Effect
    redact: frozenset[Field] = frozenset()
    must_audit: bool = False
    deny_reason: DenyReason | None = None
    tenant_id: TenantId | None = None
    actor_id: str | None = None
    action: Action | None = None
    resource: Resource | None = None
    proof: int | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if (self.effect is Effect.DENY) != (self.deny_reason is not None):
            raise InvalidInput("deny_reason is set exactly when the decision is deny")
        if self.effect is Effect.DENY:
            return
        if (
            self.tenant_id is None
            or self.actor_id is None
            or self.action is None
            or self.resource is None
        ):
            raise InvalidInput("an allowing decision names its church, actor, action, resource")
        if self.resource.tenant_id != self.tenant_id:
            raise InvalidInput("an allowing decision's resource is in its own church")
        expected = _binding(
            self.effect,
            self.redact,
            self.must_audit,
            self.tenant_id,
            self.actor_id,
            self.action,
            self.resource,
        )
        if self.proof != expected:
            raise InvalidInput("an allowing decision is made only by authz.decide")

    @property
    def allowed(self) -> bool:
        return self.effect is Effect.ALLOW


def mint_decision(
    principal: Principal,
    action: Action,
    resource: Resource,
    *,
    redact: frozenset[Field],
    must_audit: bool,
) -> Decision:
    """Make an allowing ``Decision`` bound to ``principal``, ``action`` and ``resource``.

    **Only ``giving.authz`` calls this** (decision 14; the source scan enforces it). Tests get
    allowing decisions from the real ``authz.decide`` or from ``tests/fixtures/strict.py``.
    """
    if principal.tenant_id is None:
        raise InvalidInput("a decision is made for a principal in a church")
    actor_id = principal.actor_id
    return Decision(
        effect=Effect.ALLOW,
        redact=redact,
        must_audit=must_audit,
        tenant_id=principal.tenant_id,
        actor_id=actor_id,
        action=action,
        resource=resource,
        proof=_binding(
            Effect.ALLOW, redact, must_audit, principal.tenant_id, actor_id, action, resource
        ),
    )


def require_decision_for(
    decision: Decision,
    *,
    tenant_id: TenantId,
    actions: frozenset[Action],
    kind: ResourceKind,
    owner_giver_id: GiverId | None = None,
    ref: str | None = None,
    unredacted: frozenset[Field] = frozenset(),
) -> None:
    """Refuse (``PermissionDenied``) unless ``decision`` allows one of ``actions`` on a
    resource of ``kind`` in ``tenant_id`` (and, when given, owned by ``owner_giver_id`` and
    with our id ``ref``), and redacts none of ``unredacted``.

    The verification every consumer of a ``Decision`` calls before acting on it. For
    example P02's ``read_identity(conn, giver_id, decision=...)`` calls
    ``require_decision_for(decision, tenant_id=<church of conn>,
    actions={LOOK_UP_GIVER, SEND_MESSAGE}, kind=GIVER_RECORD, owner_giver_id=giver_id,
    unredacted={GIVER_NAME, GIVER_EMAIL})``. A decision made for giver X never opens giver Y;
    a decision made in church A never acts in church B; a hand-made one cannot exist.
    """
    resource = decision.resource
    if (
        not decision.allowed
        or decision.tenant_id != tenant_id
        or decision.action not in actions
        or resource is None
        or resource.kind is not kind
        or (owner_giver_id is not None and resource.owner_giver_id != owner_giver_id)
        or (ref is not None and resource.ref != ref)
        or decision.redact & unredacted
    ):
        raise PermissionDenied("not allowed")


class TotalsCadence(StrEnum):
    """How often the totals screen may get a new snapshot (fix-round-2 C1). Each snapshot
    counts only money paid out in deposits already pulled, so its window ends at a deposit;
    ``monthly`` (the default) publishes each year's snapshot at most once per calendar month
    in the church's zone, ``per_deposit`` whenever new deposits hold enough new givers.
    Moving to ``per_deposit`` shows changes more often, so it needs a second officer
    (``authz.policy``)."""

    MONTHLY = "monthly"
    PER_DEPOSIT = "per_deposit"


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
    ``totals_cadence``: how often a totals snapshot may be published (``TotalsCadence``).
    """

    widen: Mapping[Role, frozenset[Action]] = field(default_factory=dict)
    narrow: Mapping[Role, frozenset[Action]] = field(default_factory=dict)
    reviewer_enabled: bool = False
    small_group_threshold: int = 3
    signoffs_required: int = 1
    totals_cadence: TotalsCadence = TotalsCadence.MONTHLY

    def __post_init__(self) -> None:
        object.__setattr__(self, "widen", MappingProxyType(dict(self.widen)))
        object.__setattr__(self, "narrow", MappingProxyType(dict(self.narrow)))
        if self.narrow.get(Role.OFFICER, frozenset()) & POLICY_FLOOR:
            raise InvalidInput(
                "a church's policy cannot take settings, the off switch or roles from officers"
            )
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
        written: dict[str, object] = {
            "version": 1,
            "widen": {r.value: sorted(a.value for a in acts) for r, acts in self.widen.items()},
            "narrow": {r.value: sorted(a.value for a in acts) for r, acts in self.narrow.items()},
            "reviewer_enabled": self.reviewer_enabled,
            "small_group_threshold": self.small_group_threshold,
            "signoffs_required": self.signoffs_required,
        }
        # Written only when not the default (fix-round-2 C1): a policy with the default
        # cadence is exactly what the program before 0007 wrote and reads.
        if self.totals_cadence is not TotalsCadence.MONTHLY:
            written["totals_cadence"] = self.totals_cadence.value
        return written

    @classmethod
    def from_json(cls, data: Mapping[str, object]) -> ChurchPolicy:
        """Read back ``to_json`` output exactly: every key ``to_json`` writes must be there,
        and no other (contract-gaps item 56), like the other settings types.
        ``totals_cadence`` is there only when it is not the default (fix-round-2 C1)."""
        if set(data) not in _POLICY_KEYS:
            raise InvalidInput("a policy has exactly the keys to_json writes")
        if isinstance(data["version"], bool) or data["version"] != 1:
            raise InvalidInput("unknown policy version")
        try:
            cadence = TotalsCadence(str(data.get("totals_cadence", TotalsCadence.MONTHLY.value)))
        except ValueError as exc:
            raise InvalidInput("policy.totals_cadence is not a known cadence") from exc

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
            totals_cadence=cadence,
        )


_POLICY_V1_KEYS: Final = frozenset(
    {"version", "widen", "narrow", "reviewer_enabled", "small_group_threshold", "signoffs_required"}
)
_POLICY_KEYS: Final = (_POLICY_V1_KEYS, _POLICY_V1_KEYS | {"totals_cadence"})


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
    ``MANAGE_USERS`` for ``by``. The only caller of the database functions that write
    ``user_roles``.

    **The program's login cannot write ``user_roles`` directly (decision 16).** Every grant,
    removal and cancellation goes through the ``SECURITY DEFINER`` functions ``role_grant``
    and ``role_remove`` (migration 0002), which write the role row **and** its audit entry
    (``role.granted``, ``role.removed``, ``role.grant_cancelled``) in the same statement, so
    a role can never change without a log entry, whatever the Python does.

    A role is **effective** from ``user_roles.effective_at``; readers (``roles_of``,
    ``AuthApi.principal_for``) count only rows with ``effective_at <= at``.
    """

    def grant_role(
        self, conn: Conn, user_id: UserId, role: Role, *, by: Principal, at: datetime
    ) -> None:
        """Grant ``role`` (never ``giver``). Refuses (``PermissionDenied``) ``steward`` for
        ``by``'s own user id or by anyone but a church user who is an effective officer
        (decision D34; the database refuses it too). A ``steward`` grant takes effect at
        ``at + STEWARD_GRANT_DELAY``; every other role at once. On a steward grant the caller
        (P10) queues an ``officer_alert`` (``AlertCode.STEWARD_GRANTED``) to **every** active
        officer in the same transaction (decision 16)."""
        ...

    def remove_role(
        self, conn: Conn, user_id: UserId, role: Role, *, by: Principal, at: datetime
    ) -> None:
        """Remove a role. Refuses to remove the church's last **active** officer (an officer
        whose user is ``active``; review authz F16). Removing a grant that is not yet effective
        is a cancellation (``role.grant_cancelled``): any officer may cancel a pending steward
        grant before it takes effect (decision 16)."""
        ...

    def roles_of(self, conn: Conn, user_id: UserId, *, at: datetime) -> frozenset[Role]:
        """The roles ``user_id`` holds effectively at ``at``."""
        ...

    def pending_grants(self, conn: Conn, *, at: datetime) -> list[PendingGrant]:
        """Grants made but not yet effective at ``at`` (the officers' screen shows them with a
        cancel button)."""
        ...

    def church_users(self, conn: Conn, *, at: datetime) -> list[ChurchUserRoles]:
        """Every church user with their status, the roles they hold at ``at`` and the grants
        still to take effect, in the order they were invited. Ids only: no name (the names
        are ``AuthApi.user_names``, behind a decision). The caller has had ``decide`` allow
        ``MANAGE_USERS`` or ``MANAGE_SETTINGS`` (the set-up checklist)."""
        ...


@dataclass(frozen=True, slots=True)
class ChurchUserRoles:
    """One church user as the people screen and the set-up checklist read them."""

    user_id: UserId
    status: str
    roles: tuple[Role, ...]
    pending: tuple[tuple[Role, datetime], ...]


@dataclass(frozen=True, slots=True)
class PendingGrant:
    user_id: UserId
    role: Role
    granted_by: UserId | None
    granted_at: datetime
    effective_at: datetime


# --- Totals (decision 12) ------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Period:
    """One period of the standard breakdown: a ``year``; a ``quarter`` (1-4) of it; or a
    ``month`` (1-12) of it, whose ``quarter`` is the month's. Nothing else exists: there are
    no free date ranges (decision 12; review authz F1)."""

    year: int
    quarter: int | None = None
    month: int | None = None

    def __post_init__(self) -> None:
        if not 2000 <= self.year <= 2200:
            raise InvalidInput("year out of range")
        if self.month is not None:
            if not 1 <= self.month <= 12 or self.quarter != (self.month - 1) // 3 + 1:
                raise InvalidInput("a month names its own quarter")
        elif self.quarter is not None and not 1 <= self.quarter <= 4:
            raise InvalidInput("quarter is 1 to 4")


@dataclass(frozen=True, slots=True)
class TotalsCell:
    """One figure of a published snapshot: net cents (gifts less corrections) for ``fund_id``
    (``None``: all funds) in ``period``. ``net_cents`` is ``None`` exactly when ``hidden``."""

    fund_id: FundId | None
    period: Period
    net_cents: SignedCents | None
    hidden: bool

    def __post_init__(self) -> None:
        if self.hidden != (self.net_cents is None):
            raise InvalidInput("a hidden cell has no figure, a shown cell has one")


@dataclass(frozen=True, slots=True)
class TotalsView:
    """What a totals screen shows: the latest **published** snapshot of one church-year,
    never live figures. ``snapshot_seq`` and ``published_at`` say which snapshot; ``None``
    when nothing has been published for the year yet (then ``cells`` is empty)."""

    year: int
    snapshot_seq: int | None
    published_at: datetime | None
    cells: tuple[TotalsCell, ...]


@dataclass(frozen=True, slots=True)
class BreakdownCell:
    """One fund-month of the ledger's standard breakdown (``LedgerApi.breakdown``): net cents
    recorded in the window and the **exact** set of givers behind them. Giver ids stay in
    memory inside ``authz``; they are never shown or stored with the snapshot."""

    fund_id: FundId
    month: int
    net_cents: SignedCents
    giver_ids: frozenset[GiverId]


class TotalsApi(Protocol):
    """Totals by fund and period, small groups hidden (decision 12). Built by P10 in
    ``authz``; the only way any screen, export or report shows a total.

    **One standard breakdown per church**: fund by calendar month in the church's zone,
    rolled up to quarter and year, and all funds together **for the year only** (all funds by
    month or quarter would be a second hierarchy over the same gifts, outside the proof's one
    tree; fix-authz-audit section 5). Figures are net cents
    (``LedgerApi.breakdown``: gifts by the date their success was **recorded**, corrections by
    the date they were recorded), so a month's figures stop changing when it ends.

    **Everything shown comes from a published snapshot** (tables ``totals_snapshots`` and
    ``totals_snapshot_cells``, migration 0002; ADR 0035). ``publish_snapshot`` (a job, run
    for each church at least daily) counts **only money paid out in pulled deposits** that
    are paid and whose books agree (fix-round-2 C1; ``LedgerApi.paid_breakdown``): each
    snapshot's window is the whole deposits not counted before (``totals_payouts``, migration
    0007), so no deposit straddles two windows. It publishes only when the church's
    ``policy.totals_cadence`` allows (monthly by default: at most one snapshot of a year per
    calendar month) and at least ``policy.small_group_threshold`` (k) **distinct givers**
    have money in those deposits (exact count); otherwise they roll into the next window. A
    cell is shown in snapshot n only if all three hold:

    1. the snapshot's own tree passes the small-group rule with exact giver sets (no cell
       from fewer than k givers is shown or can be worked out from shown cells by
       subtraction: complementary hiding, done by the private ``authz.totals._protect`` with
       exact giver sets at **every** node, never lower bounds: review authz F3);
    2. the **change tree** (snapshot n minus snapshot n-1, cell by cell, with each cell's
       exact set of givers who changed it in the window) passes the same rule, a cell that did
       not change counting as safe;
    3. it was shown in snapshot n-1 of the same year (a hidden cell stays hidden until the
       year ends).

    Why no difference between shown figures isolates fewer than k givers: by (3) every cell
    shown in snapshot n was shown in every earlier snapshot of the year, so everything a
    viewer can derive from snapshots 1..n is a combination of the windows' change trees
    restricted to shown cells. The windows cover disjoint sets of recorded gifts and
    corrections, so a quantity about one group of givers is derivable only if its part in
    each window is derivable from that window's shown changes, which (2) refuses for a group
    under k. (1) adds the same guarantee for each snapshot read alone.

    ``view_totals`` decides ``VIEW_TOTALS`` (audited) and returns the latest snapshot for
    ``year``; there is no parameter for a date range, a root, or a tree shape.
    """

    def view_totals(
        self, conn: Conn, principal: Principal, *, year: int, policy: ChurchPolicy, at: datetime
    ) -> TotalsView: ...

    def publish_snapshot(
        self, conn: Conn, *, year: int, policy: ChurchPolicy, zone: str, at: datetime
    ) -> int | None:
        """Publish a new snapshot of ``year`` at ``at`` if the rule above allows, counting
        the deposits of its window; returns its ``seq`` or ``None``. Runs in the church's
        ``tenant_tx`` under the ``LockName.TOTALS_SNAPSHOT`` lock."""
        ...


# --- Deposits (decision 13) ----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DepositFundRow:
    """One row of a deposit: the gross of its gifts in ``fund_id`` (``None``: "other funds",
    where funds given by fewer than the threshold of givers in this deposit are merged)."""

    fund_id: FundId | None
    gross_cents: SignedCents


@dataclass(frozen=True, slots=True)
class DepositView:
    """One payout as officers and the bookkeeper see it (decision 13): totals by fund, fees
    and corrections, never gift by gift, never a name or a giver id. Funds from fewer than
    ``small_group_threshold`` givers in this payout are merged into the "other funds" row; if
    that row would itself come from fewer, the smallest shown fund is merged into it until it
    does not (or only it is left). ``unexplained_cents`` is what the books cannot explain.

    ``total_only``: the payout's split is not shown (follow-ups note item 1: not decided yet,
    or decided hidden for good by ``authz.deposits.plan_splits``). Then only what the bank
    statement shows anyway is given, the arrival date and ``amount_cents``: ``funds`` is
    empty and the fees, corrections and unexplained amounts are ``None``. In a shown split,
    ``corrections_cents`` is ``None`` when the corrections come from fewer than the
    threshold of givers: they are then folded into their funds' rows (follow-ups item 2)."""

    payout_id: str
    arrival_date: date
    amount_cents: SignedCents
    funds: tuple[DepositFundRow, ...]
    fees_cents: SignedCents | None
    corrections_cents: SignedCents | None
    unexplained_cents: SignedCents | None
    total_only: bool = False
    to_explain: bool = False
    """The payout does not match the books (``reconcile_status`` ``mismatch``): something
    on it is not explained yet. Only this flag is shown, never an amount, unless the split
    is shown (whose ``unexplained_cents`` is then never a giver's money: a split is shown
    only when every charge and correction on the payout is a recorded gift or correction,
    follow-ups note). The steward sees the lines."""


class DepositsApi(Protocol):
    """Deposits for church screens (P10 ``authz``, reading P08's ``ReconcileApi``)."""

    def view_deposit(
        self,
        conn: Conn,
        principal: Principal,
        payout_id: str,
        *,
        policy: ChurchPolicy,
        at: datetime,
    ) -> DepositView:
        """Decides ``VIEW_DEPOSITS`` (audited). Never shows a line."""
        ...

    def decide_splits(self, conn: Conn, *, policy: ChurchPolicy, zone: str, at: datetime) -> int:
        """Decide, once and for good, how each payout now ready is shown: by fund or total
        only (``authz.deposits.plan_splits``; follow-ups note item 1). Runs in the church's
        ``tenant_tx`` after the payouts are pulled and after a totals snapshot is published.
        Returns how many were decided."""
        ...

    def deposit_lines(
        self,
        conn: Conn,
        principal: Principal,
        payout_id: str,
        *,
        policy: ChurchPolicy,
        at: datetime,
    ) -> Sequence[object]:
        """The steward's gift-by-gift lines of one payout: decides ``VIEW_DEPOSIT_LINES``
        (steward, reason, fresh code) and writes its audit entry **in its own committed
        transaction before** returning anything (decision 15 applies to every read that shows
        individual amounts)."""
        ...

    def explain_payment(
        self,
        conn: Conn,
        principal: Principal,
        payout_id: str,
        *,
        line_id: str,
        resolution: str,
        policy: ChurchPolicy,
        at: datetime,
    ) -> PayoutId:
        """The steward is about to explain one payment in this payout that is no gift's
        (fix-round-3 item 4): decides ``EXPLAIN_UNMATCHED_PAYMENT`` (the steward alone, a
        reason, a fresh code; anyone else is refused and the refusal logged) and writes its
        audit entry (``payout_id``, ``line_id``, ``resolution``) **in its own committed
        transaction before** the caller records anything. Returns the payout's id. The
        caller then reads the line (``ReconcileApi.unmatched_line``), records the decision
        (``LedgerApi.resolve_unmatched_payment``) and rechecks the payout."""
        ...
