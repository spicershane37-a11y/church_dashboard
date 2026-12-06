# SPDX-License-Identifier: AGPL-3.0-or-later
"""Churches, their settings and the off switches: what P01 (``giving.tenancy``) provides to
every other package (decisions D25, D26, D31; review B1, B8).

**Scopes.** A church's own transaction (``tenant_tx``) can read its own ``tenants`` row,
its settings and both global switches, so ``require_giving_enabled`` and every M9 re-check
happen in the same transaction as the work they guard. Functions marked *service* take a
``service_tx`` connection: they are for the operator's command line (I1) and the jobs that
loop over churches.

**Ownership.** P01 is the only writer of ``tenant_settings`` and ``service_switches``, and
the only caller of the database functions ``create_tenant`` and ``set_tenant_status``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Final, Protocol

from giving.contracts.authz import Action, ChurchPolicy
from giving.contracts.settings import ChurchProfile, Features, FeeRates, Limits
from giving.contracts.states import GlobalSwitch, TenantStatus

if TYPE_CHECKING:
    from giving.contracts.reasons import SwitchReason
    from giving.core.ids import TenantId
    from giving.db.pool import Conn


@dataclass(frozen=True, slots=True)
class TenantRecord:
    """One church (``tenants``). ``slug`` is its address (``/c/<slug>/...``)."""

    id: TenantId
    slug: str
    display_name: str
    status: TenantStatus
    created_at: datetime


@dataclass(frozen=True, slots=True)
class TenantSettings:
    """One church's settings (``tenant_settings``), every JSON column already typed.
    ``time_zone`` is the IANA zone in which every "which day" and "which year" of this
    church is worked out (``core.clock.local_date``)."""

    tenant_id: TenantId
    time_zone: str
    profile: ChurchProfile
    policy: ChurchPolicy
    features: Features
    fee_rates: FeeRates
    limits: Limits
    giving_enabled: bool  # the church's own off switch for all new gifts
    recurring_paused: bool  # the church's "pause all recurring" switch
    updated_at: datetime
    mail_paused: bool = False  # the church's "send no mail" switch (migration 0004; ops jobs)


@dataclass(frozen=True, slots=True)
class Switches:
    """The service-wide switches (``service_switches``), read in any transaction."""

    all_giving_off: bool
    recurring_runs_off: bool
    outgoing_mail_off: bool = False  # migration 0004

    def is_off(self, switch: GlobalSwitch) -> bool:
        return {
            GlobalSwitch.ALL_GIVING: self.all_giving_off,
            GlobalSwitch.RECURRING_RUNS: self.recurring_runs_off,
            GlobalSwitch.OUTGOING_MAIL: self.outgoing_mail_off,
        }[switch]


ACTIVATION_ACTION: Final = Action.MANAGE_SETTINGS
"""The action that guards a church's own activation and stepping back to ``pending``
(``ChurchAdmin.set_church_status``; contract-gaps 60), with a fresh code."""


class FirstChurchKeys(Protocol):
    """Makes a new church's first data keys, wrapped (P02's ``vault.first_church_keys``):
    ``(kek_id, kek_version, seal_key_wrapped, index_key_wrapped)``. Pure: no database."""

    def __call__(self, tenant_id: TenantId) -> tuple[str, int, bytes, bytes]: ...


class TenancyApi(Protocol):
    """P01. Errors: ``NotFound``, ``SwitchedOff``, ``Conflict``, ``InvalidInput``,
    ``PermissionDenied`` (a church may not make that status change itself)."""

    def get_tenant(self, conn: Conn) -> TenantRecord:
        """The church of this ``tenant_tx``."""
        ...

    def get_settings(self, conn: Conn) -> TenantSettings:
        """This church's settings, each JSON column read with its ``from_json``."""
        ...

    def get_policy(self, conn: Conn) -> ChurchPolicy: ...
    def get_profile(self, conn: Conn) -> ChurchProfile: ...
    def switches(self, conn: Conn) -> Switches: ...

    def require_giving_enabled(self, conn: Conn, *, recurring: bool = False) -> TenantSettings:
        """**Every package calls this** before starting anything that can take money, in
        the same ``tenant_tx`` as the work (the M9 re-check). Raises ``SwitchedOff`` unless:
        the global ``all_giving`` switch is on; the church is ``active``; its
        ``giving_enabled`` is true; and, with ``recurring=True`` (the scheduler and the
        resolver's replays), also the global ``recurring_runs`` switch is on and the
        church's ``recurring_paused`` is false. Returns the settings it read."""
        ...

    def update_settings(
        self,
        conn: Conn,
        *,
        at: datetime,
        time_zone: str | None = None,
        profile: ChurchProfile | None = None,
        policy: ChurchPolicy | None = None,
        features: Features | None = None,
        fee_rates: FeeRates | None = None,
        limits: Limits | None = None,
    ) -> TenantSettings:
        """Change the given settings (``None`` keeps a setting). The caller has an allowed
        ``MANAGE_SETTINGS`` decision and writes the audit entry."""
        ...

    def set_church_switches(
        self,
        conn: Conn,
        *,
        at: datetime,
        giving_enabled: bool | None = None,
        recurring_paused: bool | None = None,
        mail_paused: bool | None = None,
    ) -> TenantSettings:
        """The church's own switches (``None`` keeps one). ``mail_paused`` stops the mail
        jobs for this church (migration 0004); the caller writes ``switch.church``."""
        ...

    def set_status(
        self, conn: Conn, tenant_id: TenantId, status: TenantStatus, *, at: datetime
    ) -> None:
        """Through ``set_tenant_status``. In a ``tenant_tx`` a church may only move itself
        ``pending -> active`` and ``active -> pending``; every other move is the operator's,
        in a ``service_tx`` (decision D31; migration 0002 enforces it, review tenancy T6).
        ``active`` needs an active processor account with a webhook secret, a complete
        profile, both data keys, and at least one **active** officer (decisions 26, 27); the
        database refuses otherwise. Bad enum values raise ``InvalidInput`` (review T10)."""
        ...

    # Service scope.
    def create_church(
        self,
        conn: Conn,
        *,
        slug: str,
        display_name: str,
        time_zone: str,
        at: datetime,
        profile: ChurchProfile | None = None,
        policy: ChurchPolicy | None = None,
        features: Features | None = None,
        fee_rates: FeeRates | None = None,
        limits: Limits | None = None,
    ) -> TenantId:
        """*Service.* A new ``pending`` church with its settings (defaults where ``None``)
        and rate-check row through ``create_tenant``, **and its first data keys** through
        ``add_first_church_keys`` in the same transaction (decision 26; the keys come from
        ``FirstChurchKeys``, which the implementation is built with). The time zone may be
        changed later only while the church has no succeeded gift (review T9)."""
        ...

    def tenant_by_id(self, conn: Conn, tenant_id: TenantId) -> TenantRecord | None:
        """*Service.* A church by id, whatever its status (for ``SlugLookup``)."""
        ...

    def churches_for_jobs(self, conn: Conn, *, charging: bool) -> list[TenantId]:
        """*Service.* The churches a job visits (decision 28). ``charging=True`` (the daily
        run): ``active`` churches only. ``charging=False`` (the resolver, the event catch-up,
        payout pulls, the self-check, the outbox, expiring abandoned pages): every church that
        is not ``pending`` with no history, i.e. ``active``, ``suspended`` and ``closed``
        churches too, so money already in flight is resolved and recorded. Those jobs never
        start a charge. A church still ``pending`` that was never active is skipped by both
        (lead decision at the integration): nothing of its money can be in flight."""
        ...

    def churches_for_mail(self, conn: Conn) -> list[TenantId]:
        """*Service.* Every church, whatever its status, for the jobs that only send what is
        already queued: outbox delivery and the sign-in request queue (I1). A church still
        ``pending`` must get its first officer's sign-in link, or it could never have the
        active officer its activation needs (decision 27); a closed church's givers still get
        their statements. These jobs move no money (fix-tenancy shared problem 1)."""
        ...

    def tenant_by_slug(self, conn: Conn, slug: str) -> TenantRecord | None:
        """*Service.* How I1 resolves the church from a page address. Webhooks do not use
        it: their address carries the church's id (``contracts.webhooks``)."""
        ...

    def active_tenants(self, conn: Conn) -> list[TenantId]:
        """*Service.* ``active`` churches: ``churches_for_jobs(charging=True)``."""
        ...

    def set_global_switch(
        self,
        conn: Conn,
        switch: GlobalSwitch,
        *,
        off: bool,
        reason: SwitchReason,
        changed_by: str,
        at: datetime,
    ) -> None:
        """*Service.* The operator's off switch. ``changed_by`` is an operator label. The
        operator's command writes ``switch.global`` to **every** non-closed church's audit log
        (decision 35); turning giving off skips that day's recurring gifts for good."""
        ...
