# SPDX-License-Identifier: AGPL-3.0-or-later
"""``ChurchAdmin``: the church's own settings screen, as code (P01).

``TenancyApi.update_settings`` and its siblings trust their caller to have asked
``authz.decide`` and to write the audit entry. This class is that caller for the settings
screen: each method reads the church's current policy, asks ``decide`` for the action,
refuses on a denial, makes the change, and writes the audit entry, all in the caller's
``tenant_tx`` so the change and its record commit or roll back together. (``authz.guard``'s
``require`` is not used: it would write a second entry for the same change.)

The web routes (I1) call these methods; they never call ``Tenancy``'s writers directly.

Each method, the action it asks ``decide`` for, and the audit action it writes:

* ``change_settings``: ``manage_settings``; ``settings.update``.
* ``set_church_switches``: ``operate_switches``; ``switch.church``.
* ``set_church_status``: ``ACTIVATION_ACTION`` (``manage_settings``); ``church.status``.
* ``add_processor``, ``set_processor_webhook_secret``: ``manage_processor``;
  ``manage_processor`` with ``change`` ``added`` or ``webhook_secret_set``.
* ``activate_processor``: ``manage_processor``; ``processor.connect``.

Connecting a processor is three steps (contract-gaps 14), because the processor issues the
webhook secret only once the endpoint is registered, and the endpoint's address holds the
new account's id: add the account (the screen shows ``ProcessorAdded.webhook_path``), store
the secret the processor then shows, and probe the key and activate the account.

Audit data holds codes, booleans, statuses, ids, basis points and cents only (decision D27);
the keys are those of ``contracts.audit.AUDIT_ACTIONS``.
"""

from __future__ import annotations

import hashlib
import json
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final, cast
from uuid import UUID

from psycopg import errors as pg
from psycopg.types.json import Jsonb

from giving.audit.macs import sealing_database_entries
from giving.auth.tokens import is_token_shaped, token_mac
from giving.authz import check_policy_change, describe_policy_change
from giving.contracts.audit import AuditFunction, JsonValue, SubjectRef, canonical_json
from giving.contracts.authz import (
    NO_SECOND_OFFICER_WAIT,
    Action,
    ChurchPolicy,
    DecideFunction,
    DenyReason,
    Principal,
    PrincipalKind,
    Resource,
    ResourceKind,
    Role,
)
from giving.contracts.email import AlertCode, EnqueueEmail, Recipient, RecipientKind, TemplateKind
from giving.contracts.provider import (
    Capabilities,
    KeyKind,
    ProviderAccountsApi,
    classify_key,
)
from giving.contracts.settings import ChurchProfile, Features, FeeRates, Limits
from giving.contracts.states import ProcessorName, ProviderMode, TenantStatus
from giving.contracts.tenancy import ACTIVATION_ACTION, TenancyApi, TenantSettings
from giving.contracts.vault import KeyVault
from giving.contracts.webhooks import WEBHOOK_PATH
from giving.core.clock import local_date
from giving.core.errors import Conflict, InvalidInput, NotFound, PermissionDenied
from giving.core.ids import ProviderAccountId, TenantId, UserId
from giving.db.pool import Conn, Pool
from giving.db.tx import tenant_tx
from giving.integrity import events as integrity_events
from giving.integrity import manifest, recipients
from giving.integrity import policy as integrity_policy
from giving.integrity import rows as integrity_rows
from giving.integrity.changes import (
    seal_applied,
    seal_approval,
    seal_proposal,
    the_change,
)
from giving.integrity.users import seal_contact, seal_user_status
from giving.tenancy.rules import fee_rate_changes, known, policy_changes

SWITCH_OFF_WORDING: Final = (
    "DRAFT. Turning giving off stops every new gift at once. Recurring gifts that fall due"
    " while it is off are skipped, not made up later: each schedule carries on at its next"
    " due date once giving is back on. Gifts already being processed still finish."
)
"""What the switch screen says beside the church's off switch and "pause all recurring"
(decision 35). The operator's global switch has the same effect on every church."""


PROPOSER_CANNOT_APPROVE: Final = "proposer_cannot_approve"
"""The refusal (``PermissionDenied``) of an officer approving their own proposal."""

CONTACT_NEEDS_CHANGE: Final = "contact_address_needs_a_confirmed_change"
"""The refusal (``PermissionDenied``) of a settings change that would change a contact
address already set: use ``propose_contact``."""

INTEGRITY_REFUSED: Final = "a_record_failed_its_check"
"""The refusal (``PermissionDenied``) of a change while a record it depends on (an officer's
role or status, the contact address, another change) fails its MAC (fix-integrity item 2)."""

NOT_ELIGIBLE: Final = "not_eligible_to_approve"
"""The refusal (``PermissionDenied``) of an officer who may not be the second person on this
change: an officer for less than 7 days, or brought in by the proposer within 30 days
(hardening fix A item 2)."""

PROPOSAL_LIFETIME: Final = timedelta(hours=72)
"""How long a proposed policy change waits for a second officer before it lapses."""

# Migration 0007 (fix-round-2 C4): proposals have their own table, written only through
# these database functions, which write the policy.* entry in the same statement.
_PROPOSE: Final = "select policy_propose(%s, %s, %s, %s, %s, %s, %s, %s, %s)"
_DECIDE: Final = "select policy_decide(%s, %s, %s, %s, %s, %s)"
_APPLY_POLICY: Final = "select policy_apply(%s, %s)"
_PROPOSAL_ROWS: Final = (
    "select seq, proposed_by, proposed_at, expires_at, policy, base_hash, status, mode,"
    " effective_at from policy_proposals order by seq"
)
_HAS_ELIGIBLE: Final = "select has_eligible_officer(%s, %s)"
_ELIGIBLE: Final = "select officer_eligible(%s, %s, %s)"
_CHANGE_PROPOSE: Final = "select church_change_propose(%s, %s, %s, %s, %s, %s, %s, %s)"
_CHANGE_DECIDE: Final = "select church_change_decide(%s, %s, %s, %s, %s, %s)"
_REMOVAL_PROPOSE: Final = "select church_change_propose_removal(%s, %s, %s, %s, %s, %s)"
_SELF_REMOVAL: Final = "select officer_self_removal(%s, %s, %s, %s, %s)"
_STOP: Final = "select church_change_stop(%s, %s, %s)"
_RESET_PROPOSE: Final = "select church_change_propose_reset(%s, %s, %s, %s, %s)"
_NO_TOKEN: Final = bytes(32)
_NO_STOP_ROW: Final = (
    UUID(int=0),
    _NO_TOKEN,
    UUID(int=0),
    "contact",
    datetime(2000, 1, 1, tzinfo=UTC),
    bytes([2, 0, 0, 0, 1]) + bytes(32),
)
"""A stand-in for a token that is not there, checked like a real one (it never checks)."""
_STOP_ROW: Final = (
    "select id, token_mac, change_id, recipient, created_at, row_mac from stop_tokens"
    " where token_mac = %s"
)
_CHANGE_ROWS: Final = (
    "select id, seq, kind, mode, proposed_by, proposed_at, account_id,"
    " case when status in ('pending', 'approved') and mode in ('two_officer', 'wait')"
    " and expires_at <= greatest(%s, db_now()) then 'lapsed' else status end,"
    " approved_by, effective_at, expires_at, payload ->> 'contact_email', account_ref,"
    " subject_user, removal"
    " from church_changes order by proposed_at, seq"
)
_ACCOUNT_STATUS: Final = "select status, mode = 'live' from provider_accounts where id = %s"
_LAST_CHANGE_MODE: Final = (
    "select mode from church_changes where account_id = %s and status = 'applied'"
    " order by applied_at desc limit 1"
)
WAIT_LIFETIME: Final = timedelta(days=14)
"""How long a privacy change left to wait (no eligible second officer) stays open: its
7 days, then a week for the job to apply it."""
_ACTIVE_OFFICER: Final = "select is_active_officer(%s, %s)"
_PROPOSAL_LOCK: Final = "select pg_advisory_xact_lock(hashtext('giving-policy-proposal:' || %s))"
_SETTINGS_LOCK: Final = "select 1 from tenant_settings where tenant_id = %s for update"


def policy_hash(policy: ChurchPolicy) -> str:
    """The SHA-256 of a policy's stored JSON (sorted keys): what a proposal was made from."""
    text = json.dumps(policy.to_json(), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class PolicyProposal:
    """A sensitive policy change one officer proposed and a second must approve
    (``ChurchAdmin.propose_policy``). ``seq`` is its entry in the church's record: the
    proposal lives in the record itself (append-only, hash-chained), not in a table of its
    own. ``status``: ``pending``, ``approved``, ``withdrawn`` or ``lapsed``."""

    seq: int
    proposed_by: UserId
    proposed_at: datetime
    expires_at: datetime
    policy: ChurchPolicy
    base_hash: str
    status: str
    mode: str = "two_officer"
    effective_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ProcessorAdded:
    """The outcome of ``add_processor``: the new ``pending`` account and the address the
    officer registers as its webhook endpoint at the processor (``contracts.webhooks``)."""

    account_id: ProviderAccountId
    webhook_path: str


@dataclass(frozen=True, slots=True)
class ProcessorConnected:
    """The outcome of ``activate_processor``: the account, what its key proved able to do,
    and what happened (``state``): ``active`` (in use now: the church's first account, or a
    new key for the account it already uses), ``proposed`` (a different account: it waits
    for the change rules, ``ChurchChange``), or ``unusable`` (the key can do more than take
    gifts, or is of the wrong mode)."""

    account_id: ProviderAccountId
    capabilities: Capabilities
    state: str = "active"

    @property
    def active(self) -> bool:
        return self.state == "active"


@dataclass(frozen=True, slots=True)
class ChurchChange:
    """A change to where the church's money goes (``processor_account``) or to its contact
    address (``contact_email``), as migration 0009's ``church_changes`` holds it.

    ``mode``: ``first`` (the church's first account ever) and ``same_account`` (a new key for
    the account it uses) take effect at once; ``two_officer`` waits for an eligible second
    officer (then, for an account, 72 hours more); ``wait`` (no eligible second officer)
    takes effect 7 days after it was proposed. ``status``: ``pending``, ``approved``,
    ``cancelled``, ``applied`` or ``lapsed`` (not approved within 7 days)."""

    id: UUID
    seq: int
    kind: str
    mode: str
    proposed_by: UserId | None
    proposed_at: datetime
    account_id: ProviderAccountId | None
    status: str
    approved_by: UserId | None
    effective_at: datetime | None
    expires_at: datetime
    contact_email: str | None
    account_ref: str | None = None
    subject_user: UserId | None = None
    removal: str | None = None

    @property
    def open(self) -> bool:
        return self.status in {"pending", "approved"}


class ChurchAdmin:
    """The settings screen's actions, each behind ``decide`` and written to the audit log."""

    def __init__(
        self,
        *,
        tenancy: TenancyApi,
        decide: DecideFunction,
        audit: AuditFunction,
        vault: KeyVault,
        accounts: ProviderAccountsApi,
        enqueue_email: EnqueueEmail,
    ) -> None:
        self._enqueue_email = enqueue_email
        self._tenancy = tenancy
        self._decide = decide
        self._audit = audit
        self._vault = vault
        self._accounts = accounts

    def change_settings(
        self,
        conn: Conn,
        actor: Principal,
        *,
        at: datetime,
        time_zone: str | None = None,
        profile: ChurchProfile | None = None,
        policy: ChurchPolicy | None = None,
        features: Features | None = None,
        fee_rates: FeeRates | None = None,
        limits: Limits | None = None,
        second: Principal | None = None,
    ) -> TenantSettings:
        """Change the given settings (``None`` keeps one).

        A policy change goes through P10's ``check_policy_change`` first (review authz F11):
        one that widens who sees names or grants roles, or lowers the small-group threshold,
        needs ``second``, a different stepped-up officer of the church (``PermissionDenied``
        and nothing changed without one); every policy change that is stored alerts the
        officers (``AlertCode.POLICY_CHANGED``). The policy that decides is the
        church's policy **before** the change. The audit entry's ``changed`` lists each
        setting that differs; for the policy and the fee rates, each change itself, as codes
        (``rules.policy_changes``, ``rules.fee_rate_changes``; review T8). A setting given
        unchanged is not written; if nothing differs, nothing is written or recorded.

        Refused with ``InvalidInput`` and nothing changed: a fee rate above the limits of
        decision 10, a policy that takes settings, the off switch or roles from officers
        (decision 18), and any other value its type refuses; with ``Conflict``: a new time
        zone once the church has a succeeded gift."""
        tenant_id = self._allow(conn, actor, Action.MANAGE_SETTINGS, ResourceKind.SETTINGS)
        before = self._tenancy.get_settings(conn)
        changed: list[JsonValue] = []
        if time_zone is not None and time_zone != before.time_zone:
            changed.append("time_zone")
        if profile is not None and profile != before.profile:
            old_contact = before.profile.contact_email
            if old_contact is not None and profile.contact_email != old_contact:
                # Fix A item 2: once set, the contact address changes only through
                # propose_contact (a second officer or the 7-day wait, the old address told).
                raise PermissionDenied(CONTACT_NEEDS_CHANGE)
            changed.append("profile")
        if policy is not None:
            check_policy_change(before.policy, policy, by=actor, second=second)
            changed += policy_changes(before.policy, policy)
            if policy != before.policy:
                _session(actor)  # a policy is changed only in a signed-in session
        if features is not None and features != before.features:
            changed.append("features")
        if fee_rates is not None:
            changed += fee_rate_changes(before.fee_rates, fee_rates)
        if limits is not None and limits != before.limits:
            changed.append("limits")
        if not changed:
            return before
        settings = self._tenancy.update_settings(
            conn,
            at=at,
            time_zone=time_zone,
            profile=profile,
            policy=policy,
            features=features,
            fee_rates=fee_rates,
            limits=limits,
        )
        if policy is not None and policy != before.policy:
            # Its MAC, as one officer set it in this session (fix-integrity-2 item 2).
            integrity_policy.seal_policy(
                conn, tenant_id, set_by=integrity_policy.by_officer(_user(actor), _session(actor)),
                vault=self._vault, at=at,
            )  # fmt: skip
        self._record(conn, actor, "settings.update", "settings", tenant_id, at, changed=changed)
        if profile is not None and profile.contact_email != before.profile.contact_email:
            # The church's first contact address (one already set changes only by a change):
            # its MAC, so the alerts that must reach it can trust it (fix-integrity item 2).
            seal_contact(
                conn, tenant_id, profile.contact_email, set_by_change=None, vault=self._vault,
                at=at,
            )  # fmt: skip
        if policy is not None and policy != before.policy:
            self._enqueue_email(
                conn,
                kind=TemplateKind.OFFICER_ALERT,
                recipient=Recipient(RecipientKind.OFFICERS),
                params={
                    "alert": AlertCode.POLICY_CHANGED.value,
                    "subject_id": str(tenant_id),
                    "day": local_date(at, settings.time_zone).isoformat(),
                },
                vault=self._vault,
                at=at,
            )
        return settings

    # --- The two-officer step for a sensitive policy change (screens.md item 1) ----------

    def propose_policy(
        self, conn: Conn, actor: Principal, policy: ChurchPolicy, *, at: datetime
    ) -> PolicyProposal:
        """One officer proposes a change that needs a second officer (``authz``'s
        ``check_policy_change`` would refuse it alone: it widens who sees names, grants roles
        or exports, turns the reviewer on, or lowers the small-group threshold). Nothing
        changes yet. The proposal is written to the record (``policy.proposed``: the whole
        new policy as codes, the hash of the policy it changes, when it lapses) and every
        officer is alerted (``POLICY_PROPOSED``). Refused: a change that needs no second
        officer (``InvalidInput``: make it directly), or while another proposal is
        pending (``Conflict``)."""
        tenant_id = self._allow(conn, actor, Action.MANAGE_SETTINGS, ResourceKind.SETTINGS)
        conn.execute(_PROPOSAL_LOCK, (str(tenant_id),))
        before = self._tenancy.get_policy(conn)
        if not describe_policy_change(before, policy).needs_second_officer:
            raise InvalidInput("this change needs no second officer: make it directly")
        if self.pending_policy(conn, at=at) is not None:
            raise Conflict("another proposed change is waiting for a second officer")
        # Hardening fix A item 2: with no officer eligible to approve (an officer of at least
        # 7 days whom the proposer did not bring in within 30 days), the change waits 7
        # days instead, every officer and the contact address told; any officer withdraws.
        waits = not _has_eligible(conn, _user(actor), at)
        mode = "wait" if waits else "two_officer"
        expires = at + (WAIT_LIFETIME if waits else PROPOSAL_LIFETIME)
        changed: list[JsonValue] = list(policy_changes(before, policy))
        data = canonical_json(
            {
                "policy": _json(policy.to_json()),
                "base_hash": policy_hash(before),
                "expires_at": expires.isoformat(),
                "changed": changed,
            }
        )
        session = _session(actor)
        with self._sealing(conn, at):
            ((seq,),) = conn.execute(
                _PROPOSE,
                (_user(actor), actor.kind.value, actor.actor_id, Jsonb(policy.to_json()),
                 policy_hash(before), expires, data, at, mode),
            ).fetchall()  # fmt: skip
        integrity_policy.seal_proposed(
            conn, tenant_id, int(seq), session=session, vault=self._vault, at=at
        )
        if waits:
            self._policy_alert(
                conn, AlertCode.POLICY_WAITING, int(seq), at, RecipientKind.OFFICERS_AND_CONTACT
            )
        else:
            self._policy_alert(conn, AlertCode.POLICY_PROPOSED, int(seq), at)
        return PolicyProposal(
            int(seq), _user(actor), at, expires, policy, policy_hash(before), "pending", mode,
            at + NO_SECOND_OFFICER_WAIT if waits else None,
        )  # fmt: skip

    def policy_proposals(self, conn: Conn, *, at: datetime) -> list[PolicyProposal]:
        """Every proposal, oldest first, with its status now (a pending one whose time has
        passed is ``lapsed``)."""
        return [
            PolicyProposal(
                seq=int(seq),
                proposed_by=UserId(by),
                proposed_at=proposed_at,
                expires_at=expires_at,
                policy=ChurchPolicy.from_json(policy),
                base_hash=str(base_hash),
                status="lapsed" if status == "pending" and at >= expires_at else str(status),
                mode=str(mode),
                effective_at=effective_at,
            )
            for (seq, by, proposed_at, expires_at, policy, base_hash, status, mode,
                 effective_at) in conn.execute(_PROPOSAL_ROWS)
        ]  # fmt: skip

    def pending_policy(self, conn: Conn, *, at: datetime) -> PolicyProposal | None:
        """The proposal waiting for a second officer now, if any."""
        pending = [p for p in self.policy_proposals(conn, at=at) if p.status == "pending"]
        return pending[-1] if pending else None

    def approve_policy(
        self, conn: Conn, approver: Principal, seq: int, *, at: datetime
    ) -> TenantSettings:
        """A **different** officer, with a fresh code, approves a pending proposal. Refused
        (``PermissionDenied``) for the officer who proposed it; refused (``Conflict``) once
        it lapsed, was withdrawn or approved, or when the policy changed since it was
        proposed (it would no longer be the change the officers were told of). The change
        then goes through ``check_policy_change`` with the proposer as the first officer and
        the approver as the second, is stored and recorded (``settings.update``,
        ``policy.approved``), and every officer is alerted (``POLICY_APPROVED``)."""
        tenant_id = self._allow(conn, approver, Action.MANAGE_SETTINGS, ResourceKind.SETTINGS)
        conn.execute(_PROPOSAL_LOCK, (str(tenant_id),))
        conn.execute(_SETTINGS_LOCK, (tenant_id,))
        proposal = self._pending(conn, seq, at)
        session = _session(approver)
        self._signed(conn)
        self._trusted_proposal(conn, tenant_id, seq)
        if _user(approver) == proposal.proposed_by:
            raise PermissionDenied(PROPOSER_CANNOT_APPROVE)
        before = self._tenancy.get_policy(conn)
        if policy_hash(before) != proposal.base_hash:
            raise Conflict("the policy changed since this was proposed")
        # Both still active officers now (fix-round-2 C4; the database checks it again).
        if not _active_officer(conn, proposal.proposed_by, at):
            raise Conflict("the officer who proposed this is no longer an active officer")
        if not _active_officer(conn, _user(approver), at):
            raise PermissionDenied("only an active officer approves a proposed change")
        proposer = Principal(
            kind=PrincipalKind.USER,
            tenant_id=tenant_id,
            user_id=proposal.proposed_by,
            roles=frozenset({Role.OFFICER}),
        )
        check_policy_change(before, proposal.policy, by=proposer, second=approver)
        if proposal.mode != "two_officer":
            raise Conflict("this change waits its 7 days: it is not approved")
        if not _eligible(conn, _user(approver), proposal.proposed_by, at):
            raise PermissionDenied(NOT_ELIGIBLE)
        changed: list[JsonValue] = list(policy_changes(before, proposal.policy))
        self._record(conn, approver, "settings.update", "settings", tenant_id, at, changed=changed)
        # Migration 0009: policy_decide applies the policy itself (R2 F2), and checks again
        # that the approver is an eligible second officer (fix A item 2).
        with self._sealing(conn, at):
            conn.execute(_DECIDE, (seq, _user(approver), approver.kind.value,
                                   approver.actor_id, "approved", at))  # fmt: skip
        integrity_policy.seal_decided(conn, tenant_id, seq, session=session, vault=self._vault,
                                      at=at)  # fmt: skip
        integrity_policy.seal_policy(
            conn, tenant_id, set_by=integrity_policy.by_approval(seq, _user(approver), session),
            vault=self._vault, at=at,
        )  # fmt: skip
        self._policy_alert(conn, AlertCode.POLICY_APPROVED, seq, at)
        return self._tenancy.get_settings(conn)

    def apply_waiting_policies(self, conn: Conn, *, at: datetime) -> list[int]:
        """The change-applying job: every privacy change left to wait (no eligible second
        officer) whose 7 days have passed takes effect (``policy_apply``, which writes
        ``policy.applied``); the officers are told (``POLICY_CHANGED``). A proposal whose
        proposer is no longer an officer is left to lapse. Returns the applied numbers."""
        applied: list[int] = []
        for proposal in self.policy_proposals(conn, at=at):
            if not (proposal.status == "pending" and proposal.mode == "wait"):
                continue
            if proposal.effective_at is None or proposal.effective_at > at:
                continue
            if not _active_officer(conn, proposal.proposed_by, at):
                continue
            tenant_id = self._church(conn)
            if not self._proposal_checks(conn, tenant_id, proposal.seq, at):
                continue  # recorded and alerted; never applied
            with self._sealing(conn, at):
                conn.execute(_APPLY_POLICY, (proposal.seq, at))
            integrity_policy.seal_applied(conn, tenant_id, proposal.seq, vault=self._vault, at=at)
            integrity_policy.seal_policy(
                conn, tenant_id, set_by=integrity_policy.by_wait(proposal.seq), vault=self._vault,
                at=at,
            )  # fmt: skip
            self._policy_alert(conn, AlertCode.POLICY_CHANGED, proposal.seq, at)
            applied.append(proposal.seq)
        return applied

    def withdraw_policy(self, conn: Conn, actor: Principal, seq: int, *, at: datetime) -> None:
        """Any officer (with a fresh code) withdraws a pending proposal; recorded."""
        tenant_id = self._allow(conn, actor, Action.MANAGE_SETTINGS, ResourceKind.SETTINGS)
        conn.execute(_PROPOSAL_LOCK, (str(tenant_id),))
        self._pending(conn, seq, at)
        session = _session(actor)
        self._signed(conn)
        with self._sealing(conn, at):
            conn.execute(_DECIDE, (seq, _user(actor), actor.kind.value, actor.actor_id,
                                   "withdrawn", at))  # fmt: skip
        # A proposal whose own MAC fails can be withdrawn too: that clears it.
        integrity_policy.seal_decided(conn, tenant_id, seq, session=session, vault=self._vault,
                                      at=at)  # fmt: skip

    def _proposal_checks(self, conn: Conn, tenant_id: TenantId, seq: int, at: datetime) -> bool:
        """Whether the program made proposal ``seq`` (its MAC checks); a proposal it did not
        make is recorded and everyone alerted (fix-integrity-2 item 2)."""
        row = integrity_policy.proposal(conn, seq)
        if row is None:  # pragma: no cover - the caller just read it
            return False
        if integrity_policy.proposal_trusted(conn, tenant_id, row, vault=self._vault):
            return True
        self._hostile(conn, tenant_id, integrity_policy.proposed(row), at)
        return False

    def _trusted_proposal(self, conn: Conn, tenant_id: TenantId, seq: int) -> None:
        """Refuse to approve a proposal the program did not make (the refusal rolls the
        transaction back; the daily sweep records and alerts the row)."""
        row = integrity_policy.proposal(conn, seq)
        if row is None or not integrity_policy.proposal_trusted(
            conn, tenant_id, row, vault=self._vault
        ):
            raise PermissionDenied(INTEGRITY_REFUSED)

    def _pending(self, conn: Conn, seq: int, at: datetime) -> PolicyProposal:
        for proposal in self.policy_proposals(conn, at=at):
            if proposal.seq == seq:
                if proposal.status != "pending":
                    raise Conflict(f"this proposal is {proposal.status}")
                return proposal
        raise NotFound("no such proposal")

    def _policy_alert(
        self,
        conn: Conn,
        code: AlertCode,
        seq: int,
        at: datetime,
        to: RecipientKind = RecipientKind.OFFICERS,
    ) -> None:
        self._alert(conn, code, f"policy-proposal-{seq}", at, to)

    def _alert(
        self,
        conn: Conn,
        code: AlertCode,
        subject_id: str,
        at: datetime,
        to: RecipientKind = RecipientKind.OFFICERS_AND_CONTACT,
    ) -> None:
        zone = self._tenancy.get_settings(conn).time_zone
        self._enqueue_email(
            conn,
            kind=TemplateKind.OFFICER_ALERT,
            recipient=Recipient(to),
            params={
                "alert": code.value,
                "subject_id": subject_id,
                "day": local_date(at, zone).isoformat(),
            },
            vault=self._vault,
            at=at,
        )

    # --- Changes to where the money goes and to the contact address (fix A) --------------

    def changes(self, conn: Conn, *, at: datetime) -> list[ChurchChange]:
        """Every change of the church, oldest first, with its status now (a change still
        waiting for its second officer past its time shows as ``lapsed``)."""
        return [
            ChurchChange(
                id=UUID(str(cid)),
                seq=int(seq),
                kind=str(kind),
                mode=str(mode),
                proposed_by=None if by is None else UserId(by),
                proposed_at=proposed_at,
                account_id=None if account is None else ProviderAccountId(account),
                status=str(status),
                approved_by=None if approved is None else UserId(approved),
                effective_at=effective_at,
                expires_at=expires_at,
                contact_email=contact,
                account_ref=ref,
                subject_user=None if subject is None else UserId(subject),
                removal=removal,
            )
            for (cid, seq, kind, mode, by, proposed_at, account, status, approved,
                 effective_at, expires_at, contact, ref, subject, removal)
            in conn.execute(_CHANGE_ROWS, (at,))
        ]  # fmt: skip

    def open_changes(self, conn: Conn, *, at: datetime) -> list[ChurchChange]:
        return [c for c in self.changes(conn, at=at) if c.open]

    def propose_contact(
        self, conn: Conn, actor: Principal, contact_email: str, *, at: datetime
    ) -> ChurchChange:
        """A new contact address for a church that has one (fix A item 2): proposed, and
        every officer **and the current (old) address** told at once
        (``CONTACT_CHANGE_PROPOSED``). It takes effect when an eligible second officer
        approves it, or, with none, 7 days later; any officer may cancel it meanwhile.
        ``contact_email`` is checked as the profile checks it."""
        self._allow(conn, actor, Action.MANAGE_SETTINGS, ResourceKind.SETTINGS)
        checked = ChurchProfile(contact_email=contact_email).contact_email
        change_id = self._propose(conn, actor, "contact_email", None, checked, at)
        self._alert(conn, AlertCode.CONTACT_CHANGE_PROPOSED, str(change_id), at)
        return self._change(conn, change_id, at)

    def approve_change(
        self, conn: Conn, approver: Principal, change_id: UUID, *, at: datetime
    ) -> ChurchChange:
        """An eligible second officer, with a fresh code, approves a change (the database
        checks eligibility again). A processor account then waits at least 72 hours after the
        approval is delivered (``ACCOUNT_CHANGE_APPROVED``), a contact address at least 7
        days (``CONTACT_CHANGE_APPROVED``): migration 0012. Refused: the proposer, or an
        officer who is not eligible (``PermissionDenied``); a change no longer open
        (``Conflict``)."""
        change = self._change(conn, change_id, at)
        action = (
            Action.MANAGE_PROCESSOR
            if change.kind == "processor_account"
            else Action.MANAGE_SETTINGS
        )
        kind = (
            ResourceKind.PROCESSOR_ACCOUNT
            if change.kind == "processor_account"
            else ResourceKind.SETTINGS
        )
        self._allow(conn, approver, action, kind)
        if (
            change.status != "pending"
            or change.mode != "two_officer"
            or change.kind == "officer_removal"
        ):
            raise Conflict(f"this change is {change.status}, decided by {change.mode}")
        if _user(approver) == change.proposed_by:
            raise PermissionDenied(PROPOSER_CANNOT_APPROVE)
        if not _eligible(conn, _user(approver), change.proposed_by, at):
            raise PermissionDenied(NOT_ELIGIBLE)
        self._decide_change(conn, approver, change_id, "approved", at)
        seal_approval(
            conn, self._church(conn), change_id, session=_session(approver), vault=self._vault,
            at=at,
        )  # fmt: skip
        if change.kind == "processor_account":
            self._alert(conn, AlertCode.ACCOUNT_CHANGE_APPROVED, str(change_id), at)
        else:
            # CONFIRM N1: a contact address never changes at once; it waits 7 days after
            # this approval is delivered to everyone, the old address included.
            self._alert(conn, AlertCode.CONTACT_CHANGE_APPROVED, str(change_id), at)
        return self._change(conn, change_id, at)

    def cancel_change(
        self, conn: Conn, actor: Principal, change_id: UUID, *, at: datetime
    ) -> ChurchChange:
        """Any officer, with a fresh code, cancels an open change before it takes effect;
        every officer and the contact address are told (``CHANGE_CANCELLED``)."""
        self._allow(conn, actor, Action.MANAGE_SETTINGS, ResourceKind.SETTINGS)
        change = self._change(conn, change_id, at)
        if not change.open:
            raise Conflict(f"this change is {change.status}")
        self._decide_change(conn, actor, change_id, "cancelled", at)
        self._alert(conn, AlertCode.CHANGE_CANCELLED, str(change_id), at)
        return self._change(conn, change_id, at)

    # --- Removing an officer, and the stop link (CONFIRM N2, N1) ---------------------------

    def remove_officer(
        self, conn: Conn, actor: Principal, user_id: UserId, removal: str, *, at: datetime
    ) -> ChurchChange:
        """Disable another officer (``disable``) or take their officer role away
        (``remove_role``). Proposed, never at once: it takes effect 24 hours after every
        officer (the one affected too) and the contact address were emailed, with a stop
        link, and any officer may cancel it meanwhile (``OFFICER_REMOVAL_PROPOSED``). An
        officer removing themselves is ``leave``. Refused: ``PermissionDenied`` for the actor
        themselves or one who may not manage users; ``NotFound`` for someone who is not an
        officer; ``Conflict`` while their removal is already waiting."""
        self._allow(conn, actor, Action.MANAGE_USERS, ResourceKind.USER)
        if user_id == _user(actor):
            raise PermissionDenied("an officer removes themselves with leave")
        change_id = self._propose_officer_change(
            conn, actor, _REMOVAL_PROPOSE,
            (user_id, removal, _user(actor), actor.kind.value, actor.actor_id, at), at,
        )  # fmt: skip
        self._alert(conn, AlertCode.OFFICER_REMOVAL_PROPOSED, str(change_id), at)
        return self._change(conn, change_id, at)

    def reset_officer(
        self, conn: Conn, actor: Principal, user_id: UserId, *, at: datetime
    ) -> ChurchChange:
        """Reset another officer's authenticator (CONFIRM-2 X3). Like a removal it is a
        change, never at once: it takes effect 24 hours after every officer (the one affected
        too) and the contact address were emailed with a stop link
        (``OFFICER_RESET_PROPOSED``), and anyone can stop it. The reset officer stays an
        officer for every alert, stop link and the 30-day rules. An officer's own lost
        authenticator is reset by another officer this way; a church's only officer is
        reset by the operator (``ops``)."""
        self._allow(conn, actor, Action.MANAGE_USERS, ResourceKind.USER)
        if user_id == _user(actor):
            raise PermissionDenied("another officer resets your authenticator")
        change_id = self._propose_officer_change(
            conn, actor, _RESET_PROPOSE,
            (user_id, _user(actor), actor.kind.value, actor.actor_id, at), at,
        )  # fmt: skip
        self._alert(conn, AlertCode.OFFICER_RESET_PROPOSED, str(change_id), at)
        return self._change(conn, change_id, at)

    def _propose_officer_change(
        self,
        conn: Conn,
        actor: Principal,
        statement: str,
        args: tuple[object, ...],
        at: datetime,
    ) -> UUID:
        session = _session(actor)
        told = self._told_now(conn, at)
        try:
            with conn.transaction(), self._sealing(conn, at):
                ((made,),) = conn.execute(statement, args).fetchall()
                seal_proposal(
                    conn, self._church(conn), made, session=session, recipients=told,
                    vault=self._vault, at=at,
                )  # fmt: skip
        except pg.UniqueViolation as exc:
            raise Conflict("a change to this officer is already waiting") from exc
        except pg.NoDataFound as exc:
            raise NotFound("not an officer") from exc
        except pg.InsufficientPrivilege as exc:
            raise PermissionDenied("only another active officer proposes this") from exc
        return UUID(str(made))

    def leave(self, conn: Conn, actor: Principal, removal: str, *, at: datetime) -> UUID:
        """An officer disables themselves or gives up the officer role: at once, and every
        officer and the contact address are told (``OFFICER_REMOVED``). Recorded as a
        change, so the 30-day rules see it. ``Conflict`` if they are the last active
        officer."""
        self._allow(conn, actor, Action.MANAGE_USERS, ResourceKind.USER)
        me = _user(actor)
        session = _session(actor)
        told = self._told_now(conn, at)
        tenant_id = self._church(conn)
        try:
            with conn.transaction(), self._sealing(conn, at):
                ((change_id,),) = conn.execute(
                    _SELF_REMOVAL, (me, removal, actor.kind.value, actor.actor_id, at)
                ).fetchall()
                seal_proposal(
                    conn, tenant_id, change_id, session=session, recipients=told,
                    vault=self._vault, at=at,
                )  # fmt: skip
                seal_applied(conn, tenant_id, change_id, vault=self._vault, at=at)
                if removal == "disable":
                    seal_user_status(conn, tenant_id, me, "disabled", vault=self._vault, at=at)
                # The officer's own status and roles, as the function left them.
                manifest.touch(conn, tenant_id, f"users/{me}", f"roles/{me}/",
                               vault=self._vault, at=at)  # fmt: skip
        except pg.NoDataFound as exc:
            raise NotFound("not an officer") from exc
        except pg.RaiseException as exc:
            raise Conflict("a church always keeps at least one active officer") from exc
        self._alert(conn, AlertCode.OFFICER_REMOVED, str(change_id), at)
        return UUID(str(change_id))

    def stop_by_link(self, conn: Conn, token: str, *, at: datetime) -> bool:
        """Someone used a "Stop this change" link (no sign-in): if the token is one of this
        church's, unused, and its change is still open, the change is cancelled and every
        officer, recent former officer and the contact address are told
        (``CHANGE_STOPPED``). False for anything else; the caller answers the same way."""
        if not is_token_shaped(token):
            return False
        # The same work for a wrong, used or expired token (CONFIRM-2 X4): one keyed MAC,
        # one look-up, one row-MAC check (of a stand-in row when there is none), one call.
        stored = token_mac(self._vault, token)
        found = conn.execute(_STOP_ROW, (stored,)).fetchone()
        token_id, _, change, recipient, created_at, mac = found or _NO_STOP_ROW
        bound = integrity_rows.stop_token(
            token_id, token_mac=stored, change_id=change, recipient=recipient,
            created_at=created_at,
        )  # fmt: skip
        tenant_id = self._church(conn)
        right = integrity_rows.checks(conn, tenant_id, bound, mac, vault=self._vault)
        if found is not None and not right:
            self._hostile(conn, tenant_id, bound, at)
        # The contact address's stop holds a change only when every input of that rule is
        # what the church's manifest signed (CONFIRM-3 Y5); otherwise it cancels. A stop works
        # whatever state the rows are in: with the manifest broken it is not signed again (the
        # church is held and alerted until it is recovered).
        try:
            manifest.verify(conn, tenant_id, vault=self._vault)
            signed = True
        except manifest.Broken:
            signed = False
        with self._sealing(conn, at):
            ((change_id,),) = conn.execute(
                _STOP, (stored if right else _NO_TOKEN, at, signed)
            ).fetchall()
        if change_id is None:
            return False
        if signed:
            manifest.touch(conn, tenant_id, f"changes/{change_id}", vault=self._vault, at=at)
        row = the_change(conn, change_id)  # the database just stopped or held it
        if row.status in {"pending", "approved"}:
            code = AlertCode.CHANGE_OVERRIDING_STOPS
        elif row.stopped_by == "contact":
            code = AlertCode.CHANGE_PAUSED
        else:
            code = AlertCode.CHANGE_STOPPED
        self._alert(conn, code, str(change_id), at)
        return True

    def _change(self, conn: Conn, change_id: UUID, at: datetime) -> ChurchChange:
        for change in self.changes(conn, at=at):
            if change.id == change_id:
                return change
        raise NotFound("no such change")

    def _decide_change(
        self, conn: Conn, actor: Principal, change_id: UUID, status: str, at: datetime
    ) -> None:
        self._signed(conn)
        manifest.touch(conn, self._church(conn), f"changes/{change_id}", vault=self._vault, at=at)
        try:
            with conn.transaction(), self._sealing(conn, at):
                conn.execute(
                    _CHANGE_DECIDE,
                    (change_id, status, _user(actor), actor.kind.value, actor.actor_id, at),
                )
        except pg.InsufficientPrivilege as exc:
            raise PermissionDenied(NOT_ELIGIBLE) from exc
        except pg.RaiseException as exc:
            raise Conflict("this change is no longer open") from exc

    def _propose(
        self,
        conn: Conn,
        actor: Principal,
        kind: str,
        account_id: ProviderAccountId | None,
        contact_email: str | None,
        at: datetime,
    ) -> UUID:
        """Propose a change decided by a second officer, or, with no eligible one, by the
        7-day wait. ``Conflict`` while another change of the same kind is open."""
        mode = "two_officer" if _has_eligible(conn, _user(actor), at) else "wait"
        session = _session(actor)
        told = self._told_now(conn, at)
        try:
            with conn.transaction(), self._sealing(conn, at):
                ((change_id,),) = conn.execute(
                    _CHANGE_PROPOSE,
                    (kind, mode, _user(actor), actor.kind.value, actor.actor_id, account_id,
                     contact_email, at),
                ).fetchall()  # fmt: skip
                seal_proposal(
                    conn, self._church(conn), change_id, session=session, recipients=told,
                    vault=self._vault, at=at,
                )  # fmt: skip
        except pg.UniqueViolation as exc:
            raise Conflict("another change of this kind is waiting") from exc
        return UUID(str(change_id))

    # --- Integrity (fix-integrity items 2, 6, 8) -----------------------------------------

    def _church(self, conn: Conn) -> TenantId:
        return self._tenancy.get_tenant(conn).id

    def _sealing(self, conn: Conn, at: datetime) -> AbstractContextManager[None]:
        """Around a database function that writes audit entries itself: each gets its MAC
        in this transaction (``audit.sealing_database_entries``; CONFIRM-2 X6)."""
        return sealing_database_entries(conn, self._church(conn), vault=self._vault, at=at)

    def _told_now(self, conn: Conn, at: datetime) -> str:
        """Who must be told of a change proposed now, to bind into its proposal. A row that
        fails its check refuses the proposal (``PermissionDenied``); the change-applying job
        and the daily sweep record and alert it."""
        try:
            return recipients.snapshot(conn, self._church(conn), vault=self._vault)
        except recipients.Hostile as exc:
            raise PermissionDenied(INTEGRITY_REFUSED) from exc

    def _signed(self, conn: Conn) -> None:
        """Before the program changes a change or a proposal: the church's rows are what its
        manifest signed (fix-integrity-2 item 5), so the change never signs what someone else
        did to that row. Refused otherwise (``PermissionDenied``; the daily check alerts)."""
        try:
            manifest.verify(conn, self._church(conn), vault=self._vault)
        except manifest.Broken as exc:
            raise PermissionDenied(INTEGRITY_REFUSED) from exc

    def _hostile(
        self, conn: Conn, tenant_id: TenantId, bound: integrity_rows.Bound, at: datetime
    ) -> None:
        def alert(conn: Conn, subject_id: str) -> None:
            self._alert(conn, AlertCode.INTEGRITY_FAILED, subject_id, at)

        integrity_events.hostile(conn, tenant_id, bound, vault=self._vault, at=at, alert=alert)

    def set_church_switches(
        self,
        conn: Conn,
        actor: Principal,
        *,
        at: datetime,
        giving_enabled: bool | None = None,
        recurring_paused: bool | None = None,
        mail_paused: bool | None = None,
    ) -> TenantSettings:
        """The church's own off switch, its "pause all recurring" switch and its "send no
        mail" switch (the screen shows ``SWITCH_OFF_WORDING``)."""
        tenant_id = self._allow(conn, actor, Action.OPERATE_SWITCHES, ResourceKind.SWITCH)
        data: dict[str, JsonValue] = {}
        if giving_enabled is not None:
            data["giving_enabled"] = giving_enabled
        if recurring_paused is not None:
            data["recurring_paused"] = recurring_paused
        if mail_paused is not None:
            data["mail_paused"] = mail_paused
        if not data:
            return self._tenancy.get_settings(conn)
        settings = self._tenancy.set_church_switches(
            conn,
            at=at,
            giving_enabled=giving_enabled,
            recurring_paused=recurring_paused,
            mail_paused=mail_paused,
        )
        self._record(conn, actor, "switch.church", "switch", tenant_id, at, **data)
        return settings

    def set_church_status(
        self, conn: Conn, actor: Principal, status: TenantStatus, *, at: datetime
    ) -> None:
        """Start taking gifts (``active``) or step back (``pending``), guarded by
        ``ACTIVATION_ACTION`` with a fresh code (contract-gaps 60). The database refuses
        ``active`` without a safe, active processor account, a complete profile, the
        church's data keys and an active officer (decisions 26, 27), and ``Tenancy.set_status``
        refuses every other move in a church's own transaction."""
        tenant_id = self._allow(conn, actor, ACTIVATION_ACTION, ResourceKind.SETTINGS)
        target = known(TenantStatus, status, "church status")
        before = self._tenancy.get_tenant(conn).status
        self._tenancy.set_status(conn, tenant_id, target, at=at)
        self._record(
            conn,
            actor,
            "church.status",
            "church",
            tenant_id,
            at,
            from_status=before.value,
            to_status=target.value,
        )

    def add_processor(
        self,
        conn: Conn,
        actor: Principal,
        *,
        processor: ProcessorName,
        mode: ProviderMode,
        api_key: str,
        at: datetime,
    ) -> ProcessorAdded:
        """Step 1: store the restricted key (sealed, by P04) as a new ``pending`` account and
        return the webhook address to register at the processor. Nothing is probed yet."""
        tenant_id = self._allow(
            conn, actor, Action.MANAGE_PROCESSOR, ResourceKind.PROCESSOR_ACCOUNT
        )
        if classify_key(api_key) is not KeyKind.RESTRICTED:
            raise InvalidInput("only a restricted key (rk_...) is accepted")
        account_id = self._accounts.add_account(
            conn, processor=processor, mode=mode, api_key=api_key, at=at
        )
        self._processor_change(conn, actor, account_id, at, "added")
        return ProcessorAdded(
            account_id,
            WEBHOOK_PATH.format(tenant_id=tenant_id, provider_account_id=account_id),
        )

    def set_processor_webhook_secret(
        self,
        conn: Conn,
        actor: Principal,
        account_id: ProviderAccountId,
        *,
        webhook_secret: str,
        at: datetime,
    ) -> None:
        """Step 2: store the secret the processor showed for the registered endpoint
        (``ProviderAccountsApi.set_webhook_secret``: a ``pending`` account, once)."""
        self._allow(conn, actor, Action.MANAGE_PROCESSOR, ResourceKind.PROCESSOR_ACCOUNT)
        self._accounts.set_webhook_secret(conn, account_id, webhook_secret, at=at)
        self._processor_change(conn, actor, account_id, at, "webhook_secret_set")

    def activate_processor(
        self,
        pool: Pool,
        tenant_id: TenantId,
        actor: Principal,
        account_id: ProviderAccountId,
        *,
        at: datetime,
    ) -> ProcessorConnected:
        """Step 3: probe what the key can do and make the account active only if it is safe
        and can take gifts. An unsafe key is recorded as unusable and the church's active
        account, if any, stays. Activating the church itself is ``set_church_status``.

        R5: no transaction is held while the processor is asked. ``decide`` is asked first in
        a short transaction (a refused actor opens no key), P04 opens the key in its own and
        probes with none open, then ``decide`` is asked again and the result is stored and
        recorded together in a last transaction. ``tenant_id`` is the church whose screen
        asked (the request's church), not the actor's: ``decide`` refuses an actor of another."""
        with tenant_tx(pool, tenant_id) as conn:
            self._allow(conn, actor, Action.MANAGE_PROCESSOR, ResourceKind.PROCESSOR_ACCOUNT)
        # P04 refuses (Conflict) an account that is not pending or has no webhook secret yet
        # (step 2), before any key is opened; that refusal reaches the screen as it is.
        probed = self._accounts.probe(pool, tenant_id, account_id)
        with tenant_tx(pool, tenant_id) as conn:
            self._allow(conn, actor, Action.MANAGE_PROCESSOR, ResourceKind.PROCESSOR_ACCOUNT)
            capabilities = self._accounts.activate_probed(conn, probed, at=at, by=actor)
            outcome = self._after_probe(conn, actor, account_id, capabilities, at)
            self._record(
                conn,
                actor,
                "processor.connect",
                "processor_account",
                account_id,
                at,
                provider_account_id=str(account_id),
                usable=outcome.state != "unusable",
            )
        return outcome

    def _after_probe(
        self,
        conn: Conn,
        actor: Principal,
        account_id: ProviderAccountId,
        capabilities: Capabilities,
        at: datetime,
    ) -> ProcessorConnected:
        """Hardening fix A item 1. The providers package made the account active only if it
        may be at once (the church's first account, told to every officer and the contact
        address; or a new key for the same processor account, an ordinary change). A
        different usable account is **proposed**: every officer and the contact address are
        told now that the account receiving the gifts is about to change; the old account
        keeps receiving until the change takes effect (``tenancy.changes``)."""
        ((status, live),) = conn.execute(_ACCOUNT_STATUS, (account_id,)).fetchall()
        if status == "active":
            ((mode,),) = conn.execute(_LAST_CHANGE_MODE, (account_id,)).fetchall()
            code = (
                AlertCode.ACCOUNT_CONNECTED if mode == "first" else AlertCode.ACCOUNT_KEY_REPLACED
            )
            self._alert(conn, code, str(account_id), at)
            return ProcessorConnected(account_id, capabilities, "active")
        if not (capabilities.is_usable() and capabilities.livemode == bool(live)):
            return ProcessorConnected(account_id, capabilities, "unusable")
        change_id = self._propose(conn, actor, "processor_account", account_id, None, at)
        self._alert(conn, AlertCode.ACCOUNT_CHANGE_PROPOSED, str(change_id), at)
        return ProcessorConnected(account_id, capabilities, "proposed")

    # --- Helpers -------------------------------------------------------------------------

    def _allow(self, conn: Conn, actor: Principal, action: Action, kind: ResourceKind) -> TenantId:
        tenant_id = self._tenancy.get_tenant(conn).id
        policy = self._tenancy.get_policy(conn)
        decision = self._decide(actor, action, Resource(kind, tenant_id), policy)
        if decision.allowed:
            return tenant_id
        if decision.deny_reason is DenyReason.WRONG_CHURCH:
            raise NotFound("not found")
        raise PermissionDenied(str(decision.deny_reason))

    def _processor_change(
        self,
        conn: Conn,
        actor: Principal,
        account_id: ProviderAccountId,
        at: datetime,
        change: str,
    ) -> None:
        self._record(
            conn,
            actor,
            "manage_processor",
            "processor_account",
            account_id,
            at,
            provider_account_id=str(account_id),
            change=change,
        )

    def _record(
        self,
        conn: Conn,
        actor: Principal,
        action: str,
        subject_kind: str,
        subject_id: object,
        at: datetime,
        **data: JsonValue,
    ) -> None:
        self._audit(
            conn,
            actor=actor,
            action=action,
            subject=SubjectRef(subject_kind, str(subject_id)),
            data=data,
            occurred_at=at,
            vault=self._vault,
        )


def _session(principal: Principal) -> UUID:
    """The session a person proposes or approves a change in: a change made with none (a
    principal not from a signed-in session) is refused (fix-integrity item 2)."""
    if principal.session_id is None:
        raise PermissionDenied("a change is made only in a signed-in session")
    return principal.session_id


def _user(principal: Principal) -> UserId:
    """The church user ``decide`` just allowed ``MANAGE_SETTINGS`` (only church users hold
    roles, and every church user has an id)."""
    return cast("UserId", principal.user_id)


def _active_officer(conn: Conn, user_id: UserId, at: datetime) -> bool:
    ((active,),) = conn.execute(_ACTIVE_OFFICER, (user_id, at)).fetchall()
    return bool(active)


def _has_eligible(conn: Conn, proposer: UserId, at: datetime) -> bool:
    """Whether another officer of the church may be the second person on ``proposer``'s
    change (migration 0009's ``officer_eligible``: an officer for at least 7 days, not
    brought in by the proposer within 30 days)."""
    ((found,),) = conn.execute(_HAS_ELIGIBLE, (proposer, at)).fetchall()
    return bool(found)


def _eligible(conn: Conn, candidate: UserId, proposer: UserId | None, at: datetime) -> bool:
    ((ok,),) = conn.execute(_ELIGIBLE, (candidate, proposer, at)).fetchall()
    return bool(ok)


def _json(value: object) -> JsonValue:
    """A policy's stored JSON as audit data (codes, whole numbers and booleans only)."""
    loaded: JsonValue = json.loads(json.dumps(value))
    return loaded
