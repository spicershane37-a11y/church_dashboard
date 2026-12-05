# SPDX-License-Identifier: AGPL-3.0-or-later
"""``ChurchAdmin``: the church's own settings screen, as code (P01).

``TenancyApi.update_settings`` and its siblings trust their caller to have asked
``authz.decide`` and to write the audit entry. This class is that caller for the settings
screen: each method reads the church's current policy, asks ``decide`` for the action,
refuses on a denial, makes the change, and writes the audit entry, all in the caller's
``tenant_tx`` so the change and its record commit or roll back together.

The web routes (I1) call these methods; they never call ``Tenancy``'s writers directly.

======================  ======================  =====================  ===================
method                  action                  resource               audit action
======================  ======================  =====================  ===================
``change_settings``     ``manage_settings``     ``settings``           ``settings.update``
``set_church_switches`` ``operate_switches``    ``switch``             ``switch.church``
``set_church_status``   ``manage_settings``     ``settings``           ``church.status``
``connect_processor``   ``manage_processor``    ``processor_account``  ``processor.connect``
======================  ======================  =====================  ===================

Audit data holds names of settings, booleans, statuses and ids only (decision D27).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from giving.contracts.audit import AuditFunction, JsonValue, SubjectRef
from giving.contracts.authz import (
    Action,
    ChurchPolicy,
    DecideFunction,
    DenyReason,
    Principal,
    Resource,
    ResourceKind,
)
from giving.contracts.provider import (
    Capabilities,
    KeyKind,
    ProviderAccountsApi,
    classify_key,
)
from giving.contracts.settings import ChurchProfile, Features, FeeRates, Limits
from giving.contracts.states import ProcessorName, ProviderMode, TenantStatus
from giving.contracts.tenancy import TenancyApi, TenantSettings
from giving.contracts.vault import KeyVault
from giving.core.errors import InvalidInput, NotFound, PermissionDenied
from giving.core.ids import ProviderAccountId, TenantId
from giving.db.pool import Conn


@dataclass(frozen=True, slots=True)
class ProcessorConnected:
    """The outcome of ``connect_processor``: the new account, what its key proved able to
    do, and whether it is now the church's active account."""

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
    ) -> None:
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
    ) -> TenantSettings:
        """Change the given settings (``None`` keeps one). The policy that decides is the
        church's policy **before** the change."""
        tenant_id = self._allow(conn, actor, Action.MANAGE_SETTINGS, ResourceKind.SETTINGS)
        given = {
            "time_zone": time_zone,
            "profile": profile,
            "policy": policy,
            "features": features,
            "fee_rates": fee_rates,
            "limits": limits,
        }
        changed: list[JsonValue] = [name for name, value in given.items() if value is not None]
        if not changed:
            return self._tenancy.get_settings(conn)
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
        return settings

    def set_church_switches(
        self,
        conn: Conn,
        actor: Principal,
        *,
        at: datetime,
        giving_enabled: bool | None = None,
        recurring_paused: bool | None = None,
    ) -> TenantSettings:
        """The church's own off switch and its "pause all recurring" switch."""
        tenant_id = self._allow(conn, actor, Action.OPERATE_SWITCHES, ResourceKind.SWITCH)
        data: dict[str, JsonValue] = {}
        if giving_enabled is not None:
            data["giving_enabled"] = giving_enabled
        if recurring_paused is not None:
            data["recurring_paused"] = recurring_paused
        if not data:
            return self._tenancy.get_settings(conn)
        settings = self._tenancy.set_church_switches(
            conn, at=at, giving_enabled=giving_enabled, recurring_paused=recurring_paused
        )
        self._record(conn, actor, "switch.church", "switch", tenant_id, at, **data)
        return settings

    def set_church_status(
        self, conn: Conn, actor: Principal, status: TenantStatus, *, at: datetime
    ) -> None:
        """Start taking gifts (``active``) or step back (``pending``). The database refuses
        ``active`` without a safe, active processor account and a complete profile;
        ``Tenancy.set_status`` refuses every other move in a church's own transaction."""
        tenant_id = self._allow(conn, actor, Action.MANAGE_SETTINGS, ResourceKind.SETTINGS)
        before = self._tenancy.get_tenant(conn).status
        self._tenancy.set_status(conn, tenant_id, status, at=at)
        self._record(
            conn,
            actor,
            "church.status",
            "church",
            tenant_id,
            at,
            from_status=before.value,
            to_status=TenantStatus(status).value,
        )

    def connect_processor(
        self,
        conn: Conn,
        actor: Principal,
        *,
        processor: ProcessorName,
        mode: ProviderMode,
        api_key: str,
        webhook_secret: str,
        at: datetime,
    ) -> ProcessorConnected:
        """The settings screen's processor step: store the key (sealed, by P04), probe what
        it can do, and make the account active only if it is safe and can take gifts. An
        unsafe key is recorded as refused and the church's active account, if any, stays.
        Activating the church itself is a separate step (``set_church_status``)."""
        self._allow(conn, actor, Action.MANAGE_PROCESSOR, ResourceKind.PROCESSOR_ACCOUNT)
        if classify_key(api_key) is not KeyKind.RESTRICTED:
            raise InvalidInput("only a restricted key (rk_...) is accepted")
        account_id = self._accounts.add_account(
            conn,
            processor=processor,
            mode=mode,
            api_key=api_key,
            webhook_secret=webhook_secret,
            at=at,
        )
        capabilities = self._accounts.probe_and_activate(conn, account_id, at=at)
        outcome = ProcessorConnected(account_id, capabilities)
        self._record(
            conn,
            actor,
            "processor.connect",
            "processor_account",
            account_id,
            at,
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
