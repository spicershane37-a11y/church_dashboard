# SPDX-License-Identifier: AGPL-3.0-or-later
"""``Tenancy``: P01's implementation of ``contracts.tenancy.TenancyApi``.

Churches, their settings, the church and global off switches, and the one gate every
package calls before taking money (``require_giving_enabled``). It holds no state but the
``FirstChurchKeys`` it is built with: every call works in the transaction it is given, and
every time it writes comes from the caller's injected clock (``at``).

What it adds to the contract, each for a stated reason:

* A setting is stored only after it has passed its type's ``from_json`` on exactly the JSON
  that is written (``rules.checked_json``); a stored setting is read back the same way.
* ``set_status`` in a church's own transaction allows only ``rules.CHURCH_STATUS_MOVES``,
  checked here **and** by the database function (migration 0002, review T6): the check here
  refuses before the database is asked, and the database's own refusal becomes the same
  ``PermissionDenied`` for a caller that goes round this class. Every ``set_status`` first
  takes the church's ``LockName.TENANT_STATUS`` transaction lock, so the status the church's
  check reads cannot be changed underneath it by an operator's change still in flight.
* ``require_giving_enabled`` locks the church's settings row ``for share`` (review T7): a
  change to the church's own switches waits until every transaction that already passed the
  gate has ended, so the caller must keep that transaction open until its gift row is
  written. The **global** switches stay point-in-time: an operator's switch that commits
  after a charge's transaction passed the gate does not stop that one charge.
* The time zone cannot change once the church has a succeeded gift (review T9): every "which
  day" and "which year" of a gift already given would move.
* The service-scope functions refuse to run in a church's transaction (``PermissionDenied``)
  instead of quietly answering for that one church, or changing nothing.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING, Any

from psycopg import errors as pg

from giving.contracts.authz import ChurchPolicy
from giving.contracts.reasons import SwitchReason
from giving.contracts.settings import ChurchProfile, Features, FeeRates, Limits
from giving.contracts.states import GlobalSwitch, TenantStatus
from giving.contracts.tenancy import FirstChurchKeys, Switches, TenantRecord, TenantSettings
from giving.core.errors import (
    Conflict,
    InvalidInput,
    NotFound,
    PermissionDenied,
    SwitchedOff,
)
from giving.core.ids import TenantId
from giving.db.pool import Conn
from giving.integrity import manifest
from giving.integrity.policy import LOCKED_POLICY, stored_policy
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
    known,
    switches_from_rows,
)

if TYPE_CHECKING:
    from giving.contracts.vault import KeyVault
    from giving.integrity.rows import Bound

Report = Callable[[Conn, TenantId, "Bound"], None]
"""Record a row that failed its check and alert everyone (``Outbox.report_hostile``)."""

_NO_CHURCH = "no church in this transaction"
_OPERATOR_ONLY = "only the operator can make this status change"
NOT_READY_TO_ACTIVATE = (
    "a church becomes active only with a verified, safe processor account, a complete"
    " profile, its data keys and at least one active officer"
)
TIME_ZONE_FIXED = (
    "the time zone cannot change once the church has received a gift: the day and year of"
    " every gift already given would move"
)


class Tenancy:
    """``TenancyApi`` (P01). Errors: ``NotFound``, ``SwitchedOff``, ``Conflict``,
    ``InvalidInput``, and ``PermissionDenied`` for a call made in the wrong scope or a status
    change the church may not make itself.

    ``first_keys`` makes each new church's first data keys in ``create_church``'s transaction
    (decision 26); the program is always built with P02's. Built without it, ``create_church``
    makes a church with no keys, which the database refuses to activate until
    ``ensure_church_keys`` has given it some (migration 0002); only tests build it so."""

    def __init__(
        self, first_keys: FirstChurchKeys | None = None, *, vault: KeyVault | None = None
    ) -> None:
        self._first_keys = first_keys
        self._vault = vault
        self._report: Report | None = None

    def on_hostile(self, report: Report) -> None:
        """Where a policy that fails its MAC is reported (``Outbox.report_hostile``: recorded
        once, everyone alerted). Wired once the outbox exists (``ops.compose``)."""
        self._report = report

    def _checked(self, conn: Conn, policy: ChurchPolicy) -> ChurchPolicy:
        """The stored policy when its MAC checks (``integrity.policy``); otherwise the
        narrowest policy, and the row is reported. Built without a vault (only tests that
        never read a policy the program wrote), the stored policy as it is."""
        if self._vault is None:
            return policy
        tenant_id = _church_id(conn)
        failed = stored_policy(conn, tenant_id, vault=self._vault)
        if failed is None:
            try:  # and it is the policy the church's manifest signed (an older one put back)
                manifest.check(conn, tenant_id, ("policy",), vault=self._vault)
            except manifest.Broken as broken:
                failed = broken.bound
        if failed is None:
            return policy
        if self._report is not None:
            self._report(conn, tenant_id, failed)
        return LOCKED_POLICY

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
        settings = _settings(row)
        return replace(settings, policy=self._checked(conn, settings.policy))

    def get_switch_settings(self, conn: Conn) -> TenantSettings:
        """The settings for showing the church's switches (``giving status``), read without
        opening the church's keys: the policy in it is never checked, so it is the locked
        policy, never the stored one."""
        row = repo.settings(conn)
        if row is None:
            raise NotFound(_NO_CHURCH)
        return replace(_settings(row), policy=LOCKED_POLICY)

    def get_policy(self, conn: Conn) -> ChurchPolicy:
        row = repo.policy(conn)
        if row is None:
            raise NotFound(_NO_CHURCH)
        return self._checked(conn, ChurchPolicy.from_json(row[0]))

    def get_profile(self, conn: Conn) -> ChurchProfile:
        row = repo.profile(conn)
        if row is None:
            raise NotFound(_NO_CHURCH)
        return ChurchProfile.from_json(row[0])

    def switches(self, conn: Conn) -> Switches:
        return switches_from_rows(repo.switch_rows(conn))

    def require_giving_enabled(self, conn: Conn, *, recurring: bool = False) -> TenantSettings:
        row = repo.settings_and_status_for_share(conn)
        if row is None:
            raise NotFound(_NO_CHURCH)
        settings, status = _settings(row[:-1]), TenantStatus(row[-1])
        settings = replace(settings, policy=self._checked(conn, settings.policy))
        reason = block_reason(
            self.switches(conn),
            status,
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
            if time_zone != self.get_settings(conn).time_zone and repo.has_succeeded_gift(conn):
                raise Conflict(TIME_ZONE_FIXED)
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
        mail_paused: bool | None = None,
    ) -> TenantSettings:
        check_instant(at)
        values: dict[str, object] = {}
        for name, value in (
            ("giving_enabled", giving_enabled),
            ("recurring_paused", recurring_paused),
            ("mail_paused", mail_paused),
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
        status = known(TenantStatus, status, "church status")
        if repo.is_service(conn):
            repo.lock_status(conn, tenant_id)
        else:
            if self.get_tenant(conn).id != tenant_id:
                raise NotFound("no such church")
            repo.lock_status(conn, tenant_id)
            # Read again under the lock: an operator's change may have committed meanwhile.
            current = self.get_tenant(conn).status
            if (current, status) not in CHURCH_STATUS_MOVES:
                raise PermissionDenied(_OPERATOR_ONLY)
        try:
            repo.set_tenant_status(conn, tenant_id, status.value, at)
        except pg.NoDataFound as exc:
            raise NotFound("no such church") from exc
        except pg.InsufficientPrivilege as exc:
            # The database's own rule (migration 0002), for a caller that skipped the one above.
            raise PermissionDenied(_OPERATOR_ONLY) from exc
        except pg.RaiseException as exc:
            if status is TenantStatus.ACTIVE and "becomes active only" in str(exc):
                raise Conflict(NOT_READY_TO_ACTIVATE) from exc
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
            new_id = TenantId(
                repo.create_tenant(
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
            )
        except pg.UniqueViolation as exc:
            raise Conflict("that church address is already taken") from exc
        except pg.CheckViolation as exc:
            raise InvalidInput("the database refused these church settings") from exc
        if self._first_keys is not None:
            # Decision 26: in this same transaction, so a failure here leaves no church.
            kek_id, kek_version, seal_wrapped, index_wrapped = self._first_keys(new_id)
            repo.add_first_church_keys(
                conn,
                new_id,
                kek_id=kek_id,
                kek_version=kek_version,
                seal_wrapped=seal_wrapped,
                index_wrapped=index_wrapped,
                at=at,
            )
        return new_id

    def tenant_by_id(self, conn: Conn, tenant_id: TenantId) -> TenantRecord | None:
        self._require_service(conn)
        row = repo.tenant_by_id(conn, tenant_id)
        return None if row is None else _tenant(row)

    def tenant_by_slug(self, conn: Conn, slug: str) -> TenantRecord | None:
        self._require_service(conn)
        row = repo.tenant_by_slug(conn, slug)
        return None if row is None else _tenant(row)

    def churches_for_jobs(self, conn: Conn, *, charging: bool) -> list[TenantId]:
        self._require_service(conn)
        if not isinstance(charging, bool):
            raise InvalidInput("charging must be true or false")
        return [TenantId(tid) for tid in repo.church_ids_for_jobs(conn, charging=charging)]

    def active_tenants(self, conn: Conn) -> list[TenantId]:
        return self.churches_for_jobs(conn, charging=True)

    def churches_for_mail(self, conn: Conn) -> list[TenantId]:
        self._require_service(conn)
        return [TenantId(tid) for tid in repo.all_church_ids(conn)]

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
        """The operator's switch. Turning ``all_giving`` off also skips that day's recurring
        gifts for good (decision 35); the operator's command (I1) writes ``switch.global`` to
        every non-closed church's audit log."""
        self._require_service(conn)
        check_instant(at)
        check_label(changed_by)
        switch = known(GlobalSwitch, switch, "switch")
        reason = known(SwitchReason, reason, "switch reason")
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
        except pg.InsufficientPrivilege as exc:
            # Migration 0009: a policy change that needs a second officer, or a new contact
            # address, goes through its confirmed-change function, never a plain update.
            raise PermissionDenied("this change needs the confirmed-change rules") from exc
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


def _church_id(conn: Conn) -> TenantId:
    row = repo.own_tenant(conn)
    if row is None:  # pragma: no cover - the settings row was just read in this church
        raise NotFound(_NO_CHURCH)
    return TenantId(row[0])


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
        mail_paused,
    ) = row
    return TenantSettings(
        tenant_id=TenantId(tenant_id),
        time_zone=time_zone,
        profile=ChurchProfile.from_json(profile),
        policy=ChurchPolicy.from_json(policy),
        features=Features.from_json(features),
        fee_rates=FeeRates.from_json(fee_rates),
        limits=Limits.from_json(limits),
        giving_enabled=giving_enabled,
        recurring_paused=recurring_paused,
        updated_at=updated_at,
        mail_paused=mail_paused,
    )
