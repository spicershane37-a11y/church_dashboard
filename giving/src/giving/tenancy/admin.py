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
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, cast

from psycopg.types.json import Jsonb

from giving.authz import check_policy_change, describe_policy_change
from giving.contracts.audit import AuditFunction, JsonValue, SubjectRef, canonical_json
from giving.contracts.authz import (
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

PROPOSAL_LIFETIME: Final = timedelta(hours=72)
"""How long a proposed policy change waits for a second officer before it lapses."""

# Migration 0007 (fix-round-2 C4): proposals have their own table, written only through
# these database functions, which write the policy.* entry in the same statement.
_PROPOSE: Final = "select policy_propose(%s, %s, %s, %s, %s, %s, %s, %s)"
_DECIDE: Final = "select policy_decide(%s, %s, %s, %s, %s, %s)"
_PROPOSAL_ROWS: Final = (
    "select seq, proposed_by, proposed_at, expires_at, policy, base_hash, status"
    " from policy_proposals order by seq"
)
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


@dataclass(frozen=True, slots=True)
class ProcessorAdded:
    """The outcome of ``add_processor``: the new ``pending`` account and the address the
    officer registers as its webhook endpoint at the processor (``contracts.webhooks``)."""

    account_id: ProviderAccountId
    webhook_path: str


@dataclass(frozen=True, slots=True)
class ProcessorConnected:
    """The outcome of ``activate_processor``: the account, what its key proved able to do,
    and whether it is now the church's active account."""

    account_id: ProviderAccountId
    capabilities: Capabilities

    @property
    def active(self) -> bool:
        return self.capabilities.is_usable()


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
            changed.append("profile")
        if policy is not None:
            check_policy_change(before.policy, policy, by=actor, second=second)
            changed += policy_changes(before.policy, policy)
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
        self._record(conn, actor, "settings.update", "settings", tenant_id, at, changed=changed)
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
        expires = at + PROPOSAL_LIFETIME
        changed: list[JsonValue] = list(policy_changes(before, policy))
        data = canonical_json(
            {
                "policy": _json(policy.to_json()),
                "base_hash": policy_hash(before),
                "expires_at": expires.isoformat(),
                "changed": changed,
            }
        )
        ((seq,),) = conn.execute(
            _PROPOSE,
            (_user(actor), actor.kind.value, actor.actor_id, Jsonb(policy.to_json()),
             policy_hash(before), expires, data, at),
        ).fetchall()  # fmt: skip
        self._policy_alert(conn, AlertCode.POLICY_PROPOSED, int(seq), at)
        return PolicyProposal(
            int(seq), _user(actor), at, expires, policy, policy_hash(before), "pending"
        )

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
            )
            for seq, by, proposed_at, expires_at, policy, base_hash, status in conn.execute(
                _PROPOSAL_ROWS
            )
        ]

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
        settings = self._tenancy.update_settings(conn, at=at, policy=proposal.policy)
        changed: list[JsonValue] = list(policy_changes(before, proposal.policy))
        self._record(conn, approver, "settings.update", "settings", tenant_id, at, changed=changed)
        conn.execute(_DECIDE, (seq, _user(approver), approver.kind.value, approver.actor_id,
                               "approved", at))  # fmt: skip
        self._policy_alert(conn, AlertCode.POLICY_APPROVED, seq, at)
        return settings

    def withdraw_policy(self, conn: Conn, actor: Principal, seq: int, *, at: datetime) -> None:
        """Any officer (with a fresh code) withdraws a pending proposal; recorded."""
        tenant_id = self._allow(conn, actor, Action.MANAGE_SETTINGS, ResourceKind.SETTINGS)
        conn.execute(_PROPOSAL_LOCK, (str(tenant_id),))
        self._pending(conn, seq, at)
        conn.execute(_DECIDE, (seq, _user(actor), actor.kind.value, actor.actor_id,
                               "withdrawn", at))  # fmt: skip

    def _pending(self, conn: Conn, seq: int, at: datetime) -> PolicyProposal:
        for proposal in self.policy_proposals(conn, at=at):
            if proposal.seq == seq:
                if proposal.status != "pending":
                    raise Conflict(f"this proposal is {proposal.status}")
                return proposal
        raise NotFound("no such proposal")

    def _policy_alert(self, conn: Conn, code: AlertCode, seq: int, at: datetime) -> None:
        zone = self._tenancy.get_settings(conn).time_zone
        self._enqueue_email(
            conn,
            kind=TemplateKind.OFFICER_ALERT,
            recipient=Recipient(RecipientKind.OFFICERS),
            params={
                "alert": code.value,
                "subject_id": f"policy-proposal-{seq}",
                "day": local_date(at, zone).isoformat(),
            },
            vault=self._vault,
            at=at,
        )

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
            capabilities = self._accounts.activate_probed(conn, probed, at=at)
            outcome = ProcessorConnected(account_id, capabilities)
            self._record(
                conn,
                actor,
                "processor.connect",
                "processor_account",
                account_id,
                at,
                provider_account_id=str(account_id),
                usable=outcome.active,
            )
        return outcome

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


def _user(principal: Principal) -> UserId:
    """The church user ``decide`` just allowed ``MANAGE_SETTINGS`` (only church users hold
    roles, and every church user has an id)."""
    return cast("UserId", principal.user_id)


def _active_officer(conn: Conn, user_id: UserId, at: datetime) -> bool:
    ((active,),) = conn.execute(_ACTIVE_OFFICER, (user_id, at)).fetchall()
    return bool(active)


def _json(value: object) -> JsonValue:
    """A policy's stored JSON as audit data (codes, whole numbers and booleans only)."""
    loaded: JsonValue = json.loads(json.dumps(value))
    return loaded
