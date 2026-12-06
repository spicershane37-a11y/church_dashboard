# SPDX-License-Identifier: AGPL-3.0-or-later
"""Making the church's confirmed changes take effect (hardening fix A items 1 and 2; the
integrity round, fix-integrity item 3).

``ChurchAdmin`` proposes, approves and cancels changes to where the money goes, to the
church's contact address and to its officers, and privacy changes left to wait. This module
is the job that makes them **take effect** once their time has come (``ops.jobs``,
``apply_changes``, hourly):

* a privacy change left to wait (no eligible second officer), after its 7 days
  (``ChurchAdmin.apply_waiting_policies``);
* a new contact address, 7 days after everyone was told (``CONTACT_CHANGED`` then);
* an officer's removal (disabled, or the officer role taken away) or the reset of their
  authenticator, 24 hours after everyone was told (CONFIRM N2, CONFIRM-2 X3);
* a new processor account, 72 hours after a second officer's approval reached everyone, or
  7 days when nobody could approve (14 after an officer's removal or reset; never while a
  contact address change is open, nor within 30 days of one; 30 days when the contact
  address stopped it three times after two officers approved it each time: CONFIRM-2 X7).
  Its key is probed **again** first, with no transaction open (R5): if it is no longer safe,
  or reaches another processor account than the one proposed, the change is dropped and
  everyone told. Otherwise the database makes it the active account and, in the same
  transaction, every active repeating gift is paused (its giver asked to set it up again 7
  days later, CONFIRM N14), every saved method blocked, every processor customer forgotten,
  everyone told (``ACCOUNT_CHANGED``) and the activation MAC written (CONFIRM N3 b).

**The job re-derives; it never trusts (CONFIRM-2 X1, X2).** Before anything takes effect:

1. the church's whole record must verify with the key vault (``audit.verify_chain``: every
   entry since migration 0013 carries the program's MAC, the anchor checks): an entry
   written by calling the database's functions directly, or a cut, stops every change of
   the church, and is alerted (``INTEGRITY_FAILED``);
2. the change's proposal (and its approval, if it claims one) must carry the program's MAC,
   made when a signed-in, stepped-up officer proposed (or approved) it on the screens; a
   row that does not is set aside (dropped, ``integrity``) and alerted;
3. who had to be told is computed here (``giving.integrity.recipients``): every officer and
   the contact address bound into the proposal when it was made, and as they stand now
   from rows whose MACs check, with officers removed, disabled or reset in the last 30
   days; a row that fails its check holds the change and is alerted;
4. the real alerts are queued to every one of them who has no row of their own (never
   skipped because some row exists: ``Outbox._change_targets``), and the wait is counted
   from the latest of each recipient's first delivery whose MAC checks, of a row whose MAC
   checks, bound to that recipient at their address now and that change
   (``Outbox.announced_at``); a row with the right key and nothing else proves nothing;
5. the due time is computed here from those (``_due``) **and** by the database
   (``church_change_due_at``, on its own clock): both must agree;
6. taking effect re-reads and re-checks all of it inside the transaction that applies it.

Each change is applied in its own transaction; one that fails is recorded and set aside
after its tries (R2).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Final, cast

from giving.audit.macs import sealing_database_entries
from giving.audit.verify import verify_chain
from giving.contracts.email import AlertCode, Recipient, RecipientKind, TemplateKind
from giving.contracts.ledger import PaymentMethodStatus
from giving.contracts.stuck import StuckKind
from giving.core.clock import local_date
from giving.core.errors import Conflict, GivingError
from giving.core.ids import ProviderAccountId
from giving.db.stuck import stuck_items
from giving.db.tx import tenant_tx
from giving.integrity import changes as integrity_changes
from giving.integrity import manifest, recipients
from giving.integrity.users import seal_contact, seal_user_status
from giving.providers.activation import record_activation

if TYPE_CHECKING:
    from uuid import UUID

    from giving.contracts.givers import GiversApi
    from giving.contracts.provider import ProviderAccountsApi
    from giving.contracts.scheduler import SchedulerApi
    from giving.contracts.tenancy import TenancyApi
    from giving.contracts.vault import KeyVault
    from giving.core.ids import TenantId
    from giving.db.pool import Conn, Pool
    from giving.integrity.changes import ChangeRow
    from giving.integrity.rows import Bound
    from giving.notify.outbox import Outbox
    from giving.tenancy.admin import ChurchAdmin

log = logging.getLogger(__name__)

_APPLY: Final = "select church_change_apply(%s, %s)"
_DROP: Final = "select church_change_drop(%s, %s, %s)"
_LIVE: Final = "select mode = 'live' from provider_accounts where id = %s"
_DB_DUE: Final = "select coalesce(church_change_due_at(%s) <= db_now(), false)"
_NOW: Final = "select db_now()"
_CLOSED: Final = (
    "select 1 from audit_log where subject_kind = 'church_change' and subject_id = %s"
    " and (action in ('change.cancelled', 'change.applied')"
    " or (action = 'change.stopped' and coalesce(data::jsonb ->> 'held', '') <> 'yes'))"
    " limit 1"
)
_REPAUSE = frozenset({"active"})
_BLOCKABLE = frozenset({PaymentMethodStatus.ACTIVE, PaymentMethodStatus.PENDING_VERIFICATION})
_OPEN = frozenset({"pending", "approved"})
_REMOVALS = frozenset({"officer_removal", "officer_reset"})
GIVERS_TOLD_AFTER: Final = timedelta(days=7)
"""How long after an account change the givers of paused repeating gifts are asked to set
them up again (CONFIRM N14)."""
HELD_WAIT: Final = timedelta(days=30)
"""How long a change held after the contact address's third stop waits (CONFIRM-2 X7)."""

_ANNOUNCE: Final[dict[str, tuple[AlertCode, AlertCode | None]]] = {
    "processor_account": (AlertCode.ACCOUNT_CHANGE_PROPOSED, AlertCode.ACCOUNT_CHANGE_APPROVED),
    "contact_email": (AlertCode.CONTACT_CHANGE_PROPOSED, AlertCode.CONTACT_CHANGE_APPROVED),
    "officer_removal": (AlertCode.OFFICER_REMOVAL_PROPOSED, None),
    "officer_reset": (AlertCode.OFFICER_RESET_PROPOSED, None),
}
"""The alerts announcing each kind of change (and its approval): their delivery to everyone
starts its wait."""


@dataclass(frozen=True, slots=True)
class AppliedChanges:
    """What one run did for one church: privacy changes applied (their numbers), changes
    that took effect, changes dropped, repeating gifts paused, and changes held because a
    record they depend on failed its check."""

    policies: tuple[int, ...] = ()
    applied: tuple[UUID, ...] = ()
    dropped: tuple[UUID, ...] = ()
    paused: int = 0
    unproven: tuple[UUID, ...] = ()


def announcing(change: ChangeRow) -> list[AlertCode]:
    """The alerts whose delivery to everyone a change's wait counts from."""
    proposed, approved = _ANNOUNCE[change.kind]
    codes = [proposed]
    if approved is not None and change.approved_by is not None:
        codes.append(approved)
    if change.override_from is not None:
        codes.append(AlertCode.CHANGE_OVERRIDING_STOPS)
    return codes


def due(change: ChangeRow, announced: datetime, trusted: list[ChangeRow]) -> datetime | None:
    """When ``change`` may take effect, by the program's own reckoning from rows whose MACs
    checked (``trusted``) and the announcement it proved (the database computes the same
    with ``church_change_due_at``; both must agree)."""
    if change.kind in _REMOVALS:
        wait = timedelta(hours=24)
    elif change.kind == "processor_account" and change.mode == "two_officer":
        wait = timedelta(hours=72)
    else:
        wait = timedelta(days=7)
    when = announced + max(wait, HELD_WAIT if change.override_from is not None else wait)
    if change.kind != "processor_account":
        return when
    if any(c.kind == "contact_email" and c.status in _OPEN for c in trusted):
        return None
    for other in trusted:
        if other.status != "applied" or other.applied_at is None:
            continue
        if other.kind in _REMOVALS and other.applied_at >= change.proposed_at - timedelta(days=30):
            when = max(when, announced + timedelta(days=14))
        if other.kind == "contact_email":
            when = max(when, other.applied_at + timedelta(days=30))
    return when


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
        enqueue_email: Outbox,
        vault: KeyVault,
    ) -> None:
        self._pool = pool
        self._admin = admin
        self._accounts = accounts
        self._tenancy = tenancy
        self._scheduler = scheduler
        self._givers = givers
        self._outbox = enqueue_email
        self._vault = vault

    def apply_due(self, tenant_id: TenantId, *, at: datetime) -> AppliedChanges:
        held: list[UUID] = []
        due_now: list[ChangeRow] = []
        with tenant_tx(self._pool, tenant_id) as conn:
            # Nothing takes effect while the church's protected state is not what its manifest
            # signed (fix-integrity-2 item 5; CONFIRM-3 Y2 to Y4): recorded and alerted.
            try:
                manifest.verify(conn, tenant_id, vault=self._vault)
            except manifest.Broken as broken:
                self._hostile(conn, tenant_id, broken.bound, at)
                open_now = [c.id for c in integrity_changes.all_changes(conn) if c.status in _OPEN]
                return AppliedChanges((), unproven=tuple(open_now))
            policies = tuple(self._admin.apply_waiting_policies(conn, at=at))
            open_changes = [c for c in integrity_changes.all_changes(conn) if c.status in _OPEN]
            if open_changes and not self._record_verifies(conn, tenant_id, at):
                return AppliedChanges(policies, unproven=tuple(c.id for c in open_changes))
            for change in open_changes:
                verdict = self._ready(conn, tenant_id, change, at)
                if verdict is None:
                    held.append(change.id)
                elif verdict:
                    due_now.append(change)
        applied: list[UUID] = []
        dropped: list[UUID] = []
        paused = 0
        for change in due_now:
            try:
                outcome, count = self._one(tenant_id, change, at)
            except GivingError as exc:
                self._record_failure(tenant_id, change, exc, at)
                continue
            if outcome is None:
                held.append(change.id)
                continue
            (applied if outcome else dropped).append(change.id)
            paused += count
        return AppliedChanges(policies, tuple(applied), tuple(dropped), paused, tuple(held))

    # --- Is its time come? ---------------------------------------------------------------

    def _record_verifies(self, conn: Conn, tenant_id: TenantId, at: datetime) -> bool:
        """Item 8: no change proceeds while the church's record does not verify. Alerted
        once a day (the alert is keyed by the day)."""
        if verify_chain(conn, tenant_id=tenant_id, vault=self._vault).ok:
            return True
        log.warning("church %s: the record does not verify; no change takes effect", tenant_id)
        self._alert(conn, AlertCode.INTEGRITY_FAILED, f"record-{tenant_id}", at)
        return False

    def _ready(
        self, conn: Conn, tenant_id: TenantId, change: ChangeRow, at: datetime
    ) -> bool | None:
        """Whether an open change may take effect now (``None``: held, a record it depends
        on failed its check). Announces it to whoever has not been told. A proposal or an
        approval without the program's MAC is set aside (dropped) here."""
        checked = integrity_changes.trust(conn, tenant_id, change, vault=self._vault)
        if checked.proposed and _closed_in_record(conn, change):
            # The row says open, the record (whose MACs and anchor verified) says it was
            # cancelled or stopped: a row put back by someone with the database.
            self._hostile(conn, tenant_id, integrity_changes.proposal(change), at)
            return None
        if not checked.proposed or checked.approved is False:
            bound = (
                integrity_changes.proposal(change)
                if not checked.proposed
                else integrity_changes.approval(change)
            )
            self._outbox.report_hostile(conn, tenant_id, bound, vault=self._vault, at=at)
            self._drop(conn, change, "integrity", at)
            return False
        try:
            trusted = recipients.trusted_changes(conn, tenant_id, vault=self._vault)
            told = recipients.required(conn, tenant_id, change, vault=self._vault)
        except recipients.Hostile as found:
            self._hostile(conn, tenant_id, found.bound, at)
            return None
        if change.mode in {"first", "same_account", "self"} or (
            change.mode == "two_officer" and change.status != "approved"
        ):
            return False
        codes = announcing(change)
        for code in codes:
            self._alert(conn, code, str(change.id), at, day=self._announce_day(conn, code, at))
        announced = self._outbox.announced_at(
            conn, codes=codes, change_id=change.id, told=told, vault=self._vault, at=at
        )
        if announced is None:
            return False
        when = due(change, announced, trusted)
        ((db_time,),) = conn.execute(_NOW).fetchall()
        # The time has come only when both clocks say so: the database's (which its owner
        # could replace) and the program's own (which nobody with the database can move).
        now = min(at, db_time)
        if when is None or when > now or change.expires_at <= now:
            return False
        ((db_due,),) = conn.execute(_DB_DUE, (change.id,)).fetchall()
        return bool(db_due)

    def _announce_day(self, conn: Conn, code: AlertCode, at: datetime) -> str:
        """The day an announcement is keyed by: today, but for a held change's weekly alert
        the Monday of this week (one a week, CONFIRM-2 X7)."""
        today = local_date(at, self._tenancy.get_settings(conn).time_zone)
        if code is AlertCode.CHANGE_OVERRIDING_STOPS:
            today -= timedelta(days=today.weekday())
        return today.isoformat()

    # --- Taking effect -----------------------------------------------------------------------

    def _recheck(self, conn: Conn, tenant_id: TenantId, change_id: UUID, at: datetime) -> bool:
        """Inside the transaction that applies it: the record, the change and its due time,
        all again (module docstring, step 6)."""
        row = integrity_changes.read_change(conn, change_id)
        return (
            row is not None
            and row.status in _OPEN
            and self._record_verifies(conn, tenant_id, at)
            and self._ready(conn, tenant_id, row, at) is True
        )

    def _one(self, tenant_id: TenantId, change: ChangeRow, at: datetime) -> tuple[bool | None, int]:
        if change.kind != "processor_account":
            with tenant_tx(self._pool, tenant_id) as conn:
                if not self._recheck(conn, tenant_id, change.id, at):
                    return None, 0
                with sealing_database_entries(conn, tenant_id, vault=self._vault, at=at):
                    conn.execute(_APPLY, (change.id, at))
                integrity_changes.seal_applied(conn, tenant_id, change.id, vault=self._vault, at=at)
                self._after_people_change(conn, tenant_id, change, at)
                stuck_items.resolve(
                    conn, kind=StuckKind.OPS_JOB, subject_id=_subject(change), at=at
                )
            return True, 0
        if change.account_id is None:  # pragma: no cover - the database requires it
            raise Conflict("a processor change names its account")
        account_id = ProviderAccountId(change.account_id)
        try:
            probed = self._accounts.probe(self._pool, tenant_id, account_id)
        except Conflict:
            probed = None
        with tenant_tx(self._pool, tenant_id) as conn:
            if not self._recheck(conn, tenant_id, change.id, at):
                return None, 0
            if probed is None:
                return self._drop(conn, change, "account_not_pending", at), 0
            capabilities = self._accounts.activate_probed(conn, probed, at=at)
            ((live,),) = conn.execute(_LIVE, (account_id,)).fetchall()
            if not (capabilities.is_usable() and capabilities.livemode == bool(live)):
                return self._drop(conn, change, "key_unsafe", at), 0
            if probed.account_ref != change.account_ref:
                return self._drop(conn, change, "another_account", at), 0
            with sealing_database_entries(conn, tenant_id, vault=self._vault, at=at):
                conn.execute(_APPLY, (change.id, at))
            integrity_changes.seal_applied(conn, tenant_id, change.id, vault=self._vault, at=at)
            record_activation(conn, tenant_id, account_id, change.id, vault=self._vault, at=at)
            count = self._pause_everything(conn, at)
            self._alert(conn, AlertCode.ACCOUNT_CHANGED, str(change.id), at)
            self._alert(
                conn, AlertCode.ACCOUNT_CHANGE_COMPLETE, str(change.id), at,
                send_after=at + GIVERS_TOLD_AFTER,
            )  # fmt: skip
            stuck_items.resolve(conn, kind=StuckKind.OPS_JOB, subject_id=_subject(change), at=at)
        return True, count

    def _after_people_change(
        self, conn: Conn, tenant_id: TenantId, change: ChangeRow, at: datetime
    ) -> None:
        """What a contact address or officer change needs in its own transaction: the new
        MACs of what the database function just changed, the end of a reset or disabled
        officer's sessions and links, and the alert."""
        if change.kind == "contact_email":
            seal_contact(
                conn, tenant_id, change.contact_email, set_by_change=change.id,
                vault=self._vault, at=at,
            )  # fmt: skip
            self._alert(conn, AlertCode.CONTACT_CHANGED, str(change.id), at)
            return
        subject = cast("UUID", change.subject_user)  # the database requires it for these kinds
        # Whatever the database function just changed of the subject (their roles, their
        # status) is part of the church's manifest (fix-integrity-2 item 5).
        manifest.touch(conn, tenant_id, f"users/{subject}", f"roles/{subject}/",
                       vault=self._vault, at=at)  # fmt: skip
        if change.removal in {"disable", "reset"}:
            status = "disabled" if change.removal == "disable" else "invited"
            seal_user_status(conn, tenant_id, subject, status, vault=self._vault, at=at)
            conn.execute(
                "update sessions set revoked_at = %s where user_id = %s and revoked_at is null",
                (at, subject),
            )
            conn.execute(
                "update login_tokens set used_at = %s where user_id = %s and used_at is null"
                " and created_at <= %s",
                (at, subject, at),
            )
        self._alert(conn, AlertCode.OFFICER_REMOVED, str(change.id), at)

    def _drop(self, conn: Conn, change: ChangeRow, reason: str, at: datetime) -> bool:
        tenant_id = self._tenancy.get_tenant(conn).id
        manifest.touch(conn, tenant_id, f"changes/{change.id}", vault=self._vault, at=at)
        with sealing_database_entries(conn, tenant_id, vault=self._vault, at=at):
            conn.execute(_DROP, (change.id, reason, at))
        self._alert(conn, AlertCode.CHANGE_CANCELLED, str(change.id), at)
        return False

    def _hostile(self, conn: Conn, tenant_id: TenantId, bound: Bound, at: datetime) -> None:
        self._outbox.report_hostile(conn, tenant_id, bound, vault=self._vault, at=at)

    def _pause_everything(self, conn: Conn, at: datetime) -> int:
        """Pause every active repeating gift, and queue its giver's notice for 7 days later
        (CONFIRM N14); block every saved method; forget every processor customer (module
        docstring)."""
        zone = self._tenancy.get_settings(conn).time_zone
        day = local_date(at, zone).isoformat()
        paused = 0
        givers = set()
        for giver_id, schedule in self._scheduler.all_schedules(conn):
            givers.add(giver_id)
            if schedule.status not in _REPAUSE:
                continue
            self._scheduler.pause_schedule(conn, schedule.id, at=at)
            self._outbox(
                conn,
                kind=TemplateKind.SCHEDULE_PAUSED,
                recipient=Recipient(RecipientKind.GIVER, giver_id=giver_id),
                params={"schedule_id": str(schedule.id), "day": day},
                vault=self._vault,
                at=at,
                send_after=at + GIVERS_TOLD_AFTER,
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

    def _alert(
        self,
        conn: Conn,
        code: AlertCode,
        subject_id: str,
        at: datetime,
        *,
        send_after: datetime | None = None,
        day: str | None = None,
    ) -> None:
        zone = self._tenancy.get_settings(conn).time_zone
        self._outbox(
            conn,
            kind=TemplateKind.OFFICER_ALERT,
            recipient=Recipient(RecipientKind.OFFICERS_AND_CONTACT),
            params={
                "alert": code.value,
                "subject_id": subject_id,
                "day": day or local_date(at, zone).isoformat(),
            },
            vault=self._vault,
            at=at,
            send_after=send_after,
        )

    def _record_failure(
        self, tenant_id: TenantId, change: ChangeRow, exc: GivingError, at: datetime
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


def _closed_in_record(conn: Conn, change: ChangeRow) -> bool:
    """Whether the church's record holds an entry that closed this change (item 8: the
    change's own trail decides, not its row)."""
    found = conn.execute(_CLOSED, (str(change.id),)).fetchone()
    return found is not None


def _subject(change: ChangeRow) -> str:
    return f"change-{change.id}"
