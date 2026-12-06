# SPDX-License-Identifier: AGPL-3.0-or-later
"""Making the church's confirmed changes take effect (hardening fix A items 1 and 2).

``ChurchAdmin`` proposes, approves and cancels changes to where the money goes and to the
church's contact address, and privacy changes left to wait. This module is the job that makes
them **take effect** once their time has come (``ops.jobs``, ``apply_changes``, hourly):

* a privacy change left to wait (no eligible second officer), after its 7 days
  (``ChurchAdmin.apply_waiting_policies``);
* a new contact address left to wait, after its 7 days (``CONTACT_CHANGED`` to every officer
  and the new address; the old one was told when it was proposed);
* a new processor account, 72 hours after a second officer approved it, or 7 days after it
  was proposed when nobody could. Its key is probed **again** first, with no transaction
  open (R5): if it is no longer safe, or now reaches another processor account than the one
  proposed, the change is dropped (``change.cancelled`` with the reason) and everyone told.
  Otherwise the database makes it the active account (``church_change_apply``) and, in the
  same transaction:

  - every active repeating gift is **paused** and its giver told how to set it up again
    (``SCHEDULE_PAUSED``): a saved card or bank account belongs to the old account and is
    never charged on another one without the giver's new permission;
  - every saved method is blocked (a paused gift cannot be resumed on it), and every giver's
    processor customer forgotten (a new one is made at the new account);
  - every officer and the contact address are told (``ACCOUNT_CHANGED``).

  Gifts already started on the old account (a bank debit on its way, a page still open)
  finish there: their attempts name the old account, which the jobs still visit.

Each change is applied in its own transaction; one that fails is recorded and set aside after
its tries (R2: ``ops.jobs`` isolates each church, and this isolates each change).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Final

from giving.contracts.email import AlertCode, Recipient, RecipientKind, TemplateKind
from giving.contracts.ledger import PaymentMethodStatus
from giving.contracts.stuck import StuckKind
from giving.core.clock import local_date
from giving.core.errors import Conflict, GivingError
from giving.db.stuck import stuck_items
from giving.db.tx import tenant_tx

if TYPE_CHECKING:
    from uuid import UUID

    from giving.contracts.email import EnqueueEmail
    from giving.contracts.givers import GiversApi
    from giving.contracts.provider import ProviderAccountsApi
    from giving.contracts.scheduler import SchedulerApi
    from giving.contracts.tenancy import TenancyApi
    from giving.contracts.vault import KeyVault
    from giving.core.ids import TenantId
    from giving.db.pool import Conn, Pool
    from giving.tenancy.admin import ChurchAdmin, ChurchChange

log = logging.getLogger(__name__)

_APPLY: Final = "select church_change_apply(%s, %s)"
_DROP: Final = "select church_change_drop(%s, %s, %s)"
_LIVE: Final = "select mode = 'live' from provider_accounts where id = %s"
_REPAUSE = frozenset({"active"})
_BLOCKABLE = frozenset({PaymentMethodStatus.ACTIVE, PaymentMethodStatus.PENDING_VERIFICATION})


@dataclass(frozen=True, slots=True)
class AppliedChanges:
    """What one run did for one church: privacy changes applied (their numbers), changes
    that took effect, changes dropped, and repeating gifts paused."""

    policies: tuple[int, ...] = ()
    applied: tuple[UUID, ...] = ()
    dropped: tuple[UUID, ...] = ()
    paused: int = 0


def _due(change: ChurchChange, at: datetime) -> bool:
    if change.status == "approved" and change.mode == "two_officer":
        return change.effective_at is not None and change.effective_at <= at
    return (
        change.status == "pending"
        and change.mode == "wait"
        and change.effective_at is not None
        and change.effective_at <= at
    )


class ChangeApplier:
    """The ``apply_changes`` job for one church (module docstring)."""

    def __init__(
        self,
        *,
        pool: Pool,
        admin: ChurchAdmin,
        accounts: ProviderAccountsApi,
        tenancy: TenancyApi,
        scheduler: SchedulerApi,
        givers: GiversApi,
        enqueue_email: EnqueueEmail,
        vault: KeyVault,
    ) -> None:
        self._pool = pool
        self._admin = admin
        self._accounts = accounts
        self._tenancy = tenancy
        self._scheduler = scheduler
        self._givers = givers
        self._enqueue = enqueue_email
        self._vault = vault

    def apply_due(self, tenant_id: TenantId, *, at: datetime) -> AppliedChanges:
        with tenant_tx(self._pool, tenant_id) as conn:
            policies = tuple(self._admin.apply_waiting_policies(conn, at=at))
            due = [c for c in self._admin.open_changes(conn, at=at) if _due(c, at)]
        applied: list[UUID] = []
        dropped: list[UUID] = []
        paused = 0
        for change in due:
            try:
                outcome, count = self._one(tenant_id, change, at)
            except GivingError as exc:
                self._record_failure(tenant_id, change, exc, at)
                continue
            (applied if outcome else dropped).append(change.id)
            paused += count
        return AppliedChanges(policies, tuple(applied), tuple(dropped), paused)

    def _one(self, tenant_id: TenantId, change: ChurchChange, at: datetime) -> tuple[bool, int]:
        if change.kind == "contact_email":
            with tenant_tx(self._pool, tenant_id) as conn:
                conn.execute(_APPLY, (change.id, at))
                self._alert(conn, AlertCode.CONTACT_CHANGED, str(change.id), at)
                stuck_items.resolve(
                    conn, kind=StuckKind.OPS_JOB, subject_id=_subject(change), at=at
                )
            return True, 0
        account_id = change.account_id
        if account_id is None:  # pragma: no cover - the database requires it for this kind
            raise Conflict("a processor change names its account")
        try:
            probed = self._accounts.probe(self._pool, tenant_id, account_id)
        except Conflict:
            probed = None
        with tenant_tx(self._pool, tenant_id) as conn:
            if probed is None:
                return self._drop(conn, change, "account_not_pending", at), 0
            capabilities = self._accounts.activate_probed(conn, probed, at=at)
            ((live,),) = conn.execute(_LIVE, (account_id,)).fetchall()
            if not (capabilities.is_usable() and capabilities.livemode == bool(live)):
                return self._drop(conn, change, "key_unsafe", at), 0
            if probed.account_ref != change.account_ref:
                return self._drop(conn, change, "another_account", at), 0
            conn.execute(_APPLY, (change.id, at))
            count = self._pause_everything(conn, at)
            self._alert(conn, AlertCode.ACCOUNT_CHANGED, str(change.id), at)
            stuck_items.resolve(conn, kind=StuckKind.OPS_JOB, subject_id=_subject(change), at=at)
        return True, count

    def _drop(self, conn: Conn, change: ChurchChange, reason: str, at: datetime) -> bool:
        conn.execute(_DROP, (change.id, reason, at))
        self._alert(conn, AlertCode.CHANGE_CANCELLED, str(change.id), at)
        return False

    def _pause_everything(self, conn: Conn, at: datetime) -> int:
        """Pause every active repeating gift and tell its giver; block every saved method;
        forget every processor customer (module docstring)."""
        zone = self._tenancy.get_settings(conn).time_zone
        day = local_date(at, zone).isoformat()
        paused = 0
        givers = set()
        for giver_id, schedule in self._scheduler.all_schedules(conn):
            givers.add(giver_id)
            if schedule.status not in _REPAUSE:
                continue
            self._scheduler.pause_schedule(conn, schedule.id, at=at)
            self._enqueue(
                conn,
                kind=TemplateKind.SCHEDULE_PAUSED,
                recipient=Recipient(RecipientKind.GIVER, giver_id=giver_id),
                params={"schedule_id": str(schedule.id), "day": day},
                vault=self._vault,
                at=at,
            )
            paused += 1
        for giver_id in sorted(givers, key=str):
            for method in self._givers.list_payment_methods(conn, giver_id):
                if method.status in _BLOCKABLE:
                    self._givers.set_payment_method_status(
                        conn, method.id, PaymentMethodStatus.BLOCKED, at=at
                    )
        self._givers.forget_processor_customers(conn, at=at)
        return paused

    def _alert(self, conn: Conn, code: AlertCode, subject_id: str, at: datetime) -> None:
        zone = self._tenancy.get_settings(conn).time_zone
        self._enqueue(
            conn,
            kind=TemplateKind.OFFICER_ALERT,
            recipient=Recipient(RecipientKind.OFFICERS_AND_CONTACT),
            params={
                "alert": code.value,
                "subject_id": subject_id,
                "day": local_date(at, zone).isoformat(),
            },
            vault=self._vault,
            at=at,
        )

    def _record_failure(
        self, tenant_id: TenantId, change: ChurchChange, exc: GivingError, at: datetime
    ) -> None:
        """R1, R2: the change is recorded as stuck (set aside after its tries, which alerts
        the officers), and the others go on. Only the error's class is logged."""
        log.warning("change %s of church %s not applied: %s", change.id, tenant_id,
                    type(exc).__name__)  # fmt: skip
        with tenant_tx(self._pool, tenant_id) as conn:
            state = stuck_items.record_failure(
                conn,
                kind=StuckKind.OPS_JOB,
                subject_id=_subject(change),
                error_code=type(exc).__name__.lower()[:64],
                at=at,
            )
            if state.newly_set_aside:
                self._alert(conn, AlertCode.ITEM_SET_ASIDE, _subject(change), at)


def _subject(change: ChurchChange) -> str:
    return f"change-{change.id}"
