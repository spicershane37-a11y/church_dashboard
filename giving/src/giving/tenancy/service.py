# SPDX-License-Identifier: AGPL-3.0-or-later
"""``Tenancy``: P01's implementation of ``contracts.tenancy.TenancyApi``.

Churches, their settings, the church and global off switches, and the one gate every
package calls before taking money (``require_giving_enabled``). It holds no state: every
call works in the transaction it is given, and every time it writes comes from the caller's
injected clock (``at``).

What it adds to the contract, each for a stated reason:

* A setting is stored only after it has passed its type's ``from_json`` on exactly the JSON
  that is written (``rules.checked_json``); a stored setting is read back the same way.
* ``set_status`` in a church's own transaction allows only ``rules.CHURCH_STATUS_MOVES``:
  the database lets a church move itself along any allowed transition, which would let a
  suspended church lift its own suspension. Every ``set_status`` first takes a per-church
  transaction lock (``repository.STATUS_LOCK``), so the status the church's check reads
  cannot be changed underneath it by an operator's change still in flight.
* The service-scope functions refuse to run in a church's transaction (``PermissionDenied``)
  instead of quietly answering for that one church, or changing nothing.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from psycopg import errors as pg

from giving.contracts.authz import ChurchPolicy
from giving.contracts.reasons import SwitchReason
from giving.contracts.settings import ChurchProfile, Features, FeeRates, Limits
from giving.contracts.states import GlobalSwitch, TenantStatus
from giving.contracts.tenancy import Switches, TenantRecord, TenantSettings
from giving.core.errors import (
    Conflict,
    InvalidInput,
    NotFound,
    PermissionDenied,
    SwitchedOff,
)
from giving.core.ids import TenantId
from giving.db.pool import Conn
from giving.tenancy import repository as repo
from giving.tenancy.rules import (
    CHURCH_STATUS_MOVES,
    block_reason,
    check_display_name,
    check_instant,
    check_label,
    check_slug,
    check_switch_reason,
    check_time_zone_here,
    checked_json,
    read_policy,
    switches_from_rows,
)

_NO_CHURCH = "no church in this transaction"


# FIX-PHASE(tenancy): implement TenancyApi.tenant_by_id and churches_for_jobs (decision 28);
#   create_church makes the first keys (decision 26).
class Tenancy:
    """``TenancyApi`` (P01). Errors: ``NotFound``, ``SwitchedOff``, ``Conflict``,
    ``InvalidInput``, and ``PermissionDenied`` for a call made in the wrong scope."""

    # --- Reading -------------------------------------------------------------------------

    def get_tenant(self, conn: Conn) -> TenantRecord:
        row = repo.own_tenant(conn)
        if row is None:
            raise NotFound(_NO_CHURCH)
        return _tenant(row)

    def get_settings(self, conn: Conn) -> TenantSettings:
        row = repo.settings(conn)
        if row is None:
            raise NotFound(_NO_CHURCH)
        return _settings(row)

    def get_policy(self, conn: Conn) -> ChurchPolicy:
        row = repo.policy(conn)
        if row is None:
            raise NotFound(_NO_CHURCH)
        return read_policy(row[0])

    def get_profile(self, conn: Conn) -> ChurchProfile:
        row = repo.profile(conn)
        if row is None:
            raise NotFound(_NO_CHURCH)
        return ChurchProfile.from_json(row[0])

    def switches(self, conn: Conn) -> Switches:
        return switches_from_rows(repo.switch_rows(conn))

    def require_giving_enabled(self, conn: Conn, *, recurring: bool = False) -> TenantSettings:
        status = repo.own_status(conn)
        if status is None:
            raise NotFound(_NO_CHURCH)
        settings = self.get_settings(conn)
        reason = block_reason(
            self.switches(conn),
            TenantStatus(status),
            giving_enabled=settings.giving_enabled,
            recurring_paused=settings.recurring_paused,
            recurring=recurring,
        )
        if reason is not None:
            raise SwitchedOff(reason.value)
        return settings

    # --- A church's own changes -------------------------------------------------------------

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
        check_instant(at)
        values: dict[str, object] = {}
        if time_zone is not None:
            values["time_zone"] = self._checked_time_zone(conn, time_zone)
        for name, value in (
            ("profile", profile),
            ("policy", policy),
            ("features", features),
            ("fee_rates", fee_rates),
            ("limits", limits),
        ):
            if value is not None:
                values[name] = checked_json(value)
        return self._write(conn, values, at)

    def set_church_switches(
        self,
        conn: Conn,
        *,
        at: datetime,
        giving_enabled: bool | None = None,
        recurring_paused: bool | None = None,
    ) -> TenantSettings:
        check_instant(at)
        values: dict[str, object] = {}
        for name, value in (
            ("giving_enabled", giving_enabled),
            ("recurring_paused", recurring_paused),
        ):
            if value is not None:
                if not isinstance(value, bool):
                    raise InvalidInput(f"{name} must be true or false")
                values[name] = value
        return self._write(conn, values, at)

    def set_status(
        self, conn: Conn, tenant_id: TenantId, status: TenantStatus, *, at: datetime
    ) -> None:
        check_instant(at)
        status = TenantStatus(status)
        if repo.is_service(conn):
            repo.lock_status(conn, tenant_id)
        else:
            if self.get_tenant(conn).id != tenant_id:
                raise NotFound("no such church")
            repo.lock_status(conn, tenant_id)
            # Read again under the lock: an operator's change may have committed meanwhile.
            current = self.get_tenant(conn).status
            if (current, status) not in CHURCH_STATUS_MOVES:
                raise PermissionDenied("only the operator can make this status change")
        try:
            repo.set_tenant_status(conn, tenant_id, status.value, at)
        except pg.NoDataFound as exc:
            raise NotFound("no such church") from exc
        except pg.RaiseException as exc:
            if status is TenantStatus.ACTIVE and "becomes active only" in str(exc):
                raise Conflict(
                    "a church becomes active only with a verified, safe processor account"
                    " and a complete profile"
                ) from exc
            raise Conflict("this church status change is not allowed") from exc

    # --- Service scope -------------------------------------------------------------------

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
        self._require_service(conn)
        check_instant(at)
        check_slug(slug)
        check_display_name(display_name)
        self._checked_time_zone(conn, time_zone)
        try:
            new_id = repo.create_tenant(
                conn,
                slug=slug,
                display_name=display_name,
                time_zone=time_zone,
                profile=checked_json(profile or ChurchProfile()),
                policy=checked_json(policy or ChurchPolicy()),
                features=checked_json(features or Features()),
                fee_rates=checked_json(fee_rates or FeeRates()),
                limits=checked_json(limits or Limits()),
                at=at,
            )
        except pg.UniqueViolation as exc:
            raise Conflict("that church address is already taken") from exc
        except pg.CheckViolation as exc:
            raise InvalidInput("the database refused these church settings") from exc
        return TenantId(new_id)

    def tenant_by_slug(self, conn: Conn, slug: str) -> TenantRecord | None:
        self._require_service(conn)
        try:
            check_slug(slug)
        except InvalidInput:
            return None
        row = repo.tenant_by_slug(conn, slug)
        return None if row is None else _tenant(row)

    def active_tenants(self, conn: Conn) -> list[TenantId]:
        self._require_service(conn)
        return [TenantId(tenant_id) for tenant_id in repo.active_tenant_ids(conn)]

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
        self._require_service(conn)
        check_instant(at)
        check_label(changed_by)
        switch, reason = GlobalSwitch(switch), SwitchReason(reason)
        check_switch_reason(off=off, reason=reason)
        if not isinstance(off, bool):
            raise InvalidInput("off must be true or false")
        changed = repo.set_global_switch(
            conn, switch.value, off=off, reason=reason.value, changed_by=changed_by, at=at
        )
        if changed != 1:
            raise PermissionDenied("the global switches change only in service scope")

    # --- Helpers -------------------------------------------------------------------------

    @staticmethod
    def _require_service(conn: Conn) -> None:
        if not repo.is_service(conn):
            raise PermissionDenied("this needs service scope (the operator's command line)")

    @staticmethod
    def _checked_time_zone(conn: Conn, name: str) -> str:
        check_time_zone_here(name)
        if not repo.time_zone_known(conn, name):
            raise InvalidInput("unknown time zone")
        return name

    def _write(self, conn: Conn, values: Mapping[str, object], at: datetime) -> TenantSettings:
        if not values:
            return self.get_settings(conn)
        try:
            row = repo.update_settings(conn, values, at)
        except pg.CheckViolation as exc:
            raise InvalidInput("the database refused these settings") from exc
        if row is None:
            raise NotFound(_NO_CHURCH)
        return _settings(row)


def _tenant(row: tuple[Any, ...]) -> TenantRecord:
    tenant_id, slug, display_name, status, created_at = row
    return TenantRecord(
        id=TenantId(tenant_id),
        slug=slug,
        display_name=display_name,
        status=TenantStatus(status),
        created_at=created_at,
    )


def _settings(row: tuple[Any, ...]) -> TenantSettings:
    (
        tenant_id,
        time_zone,
        profile,
        policy,
        features,
        fee_rates,
        limits,
        giving_enabled,
        recurring_paused,
        updated_at,
    ) = row
    return TenantSettings(
        tenant_id=TenantId(tenant_id),
        time_zone=time_zone,
        profile=ChurchProfile.from_json(profile),
        policy=read_policy(policy),
        features=Features.from_json(features),
        fee_rates=FeeRates.from_json(fee_rates),
        limits=Limits.from_json(limits),
        giving_enabled=giving_enabled,
        recurring_paused=recurring_paused,
        updated_at=updated_at,
    )
