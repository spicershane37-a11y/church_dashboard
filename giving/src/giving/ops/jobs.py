# SPDX-License-Identifier: AGPL-3.0-or-later
"""The operations jobs and the runner that runs them (BUILD.md I1; the jobs table in
``docs/dev/package-contracts.md``; the "others must know" sections of every ``fix-*.md``).

**The table.** ``JOBS`` names every job, how often it is due, which churches it visits and
what it calls for each. Two church lists (lead decision at the integration):

* jobs that could touch money visit ``TenancyApi.churches_for_jobs``: ``charging=True``
  (``active`` churches) for the daily run and the key re-probe, ``charging=False`` (every
  church that was ever active, suspended and closed included: decision 28) for the rest;
* the two mail jobs (outbox delivery, the sign-in queue), the session purge and the audit
  chain visit ``churches_for_mail``: every church, a new ``pending`` one too, whose first
  officer must get a sign-in link before it can ever be activated (decision 27).

**The off switches are honoured by every job.** The ones that could take money ask P01's
``require_giving_enabled`` themselves (the scheduler, its resolver's replays, checkout); the
runner adds nothing there, so a switched-off day is recorded as the scheduler records it
(decision 35). The jobs that send mail (``mail=True``) do nothing at all while the global
``outgoing_mail`` switch is on (the operator's emergency stop). A church's own
``mail_paused`` holds back its receipts, notices and statements, but **never** its sign-in
links, officer alerts or operator notices (``ALWAYS_SENT``; hardening fix B item 6, R4
finding 19): otherwise an officer who turned mail off could not sign back in to turn it on,
and nobody would be told of a security change. What is held back stays queued and goes when
the switch is turned back.

**R2: one failing church never blocks the others.** Each church is its own step. A step that
raises is recorded for that church as a stuck item (``StuckKind.OPS_JOB``, subject the job's
name), alerted to its officers once it is set aside after ``SET_ASIDE_AFTER_TRIES`` failures
(``item_set_aside``), and the runner goes on to the next church. A later success resolves it.
**R1: nothing fails silently.** A run with any failed church ends ``failed`` in ``job_state``
and in the report, which the command line turns into a non-zero exit; the self-check counts
the set-aside items every day.

**A job tells the truth about the items inside it (hardening fix B item 5; R4 finding 7).**
Several packages isolate their own items (a processor account in the events catch-up, an
email, a sign-in request, an unknown charge, a payout) and record each failure in
``stuck_items`` without raising, so one bad item never blocks the rest (R2). The job used to
report ``ok`` all the same. Now each job names the item kinds its step records
(``Job.items``); if any of them failed for a church during that church's step, the church
is reported as failed (code ``items_failed_<n>``), the run ends ``failed`` and ``run-due``
exits 1. The item itself is already counted and alerted by its package, so no second
``ops_job`` item is recorded for it.

**One runner per job.** A job takes ``LockName.OPS_JOB`` (a session advisory lock on a
connection held for the whole run). A second runner of the same job finds it taken and does
nothing (``JobReport.locked``). Every job is safe to run twice: each package call is itself
idempotent or locked per church.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Final

from giving.audit.verify import verify_chain
from giving.contracts.email import AlertCode, Recipient, RecipientKind, TemplateKind
from giving.contracts.states import GlobalSwitch
from giving.contracts.stuck import StuckKind
from giving.core.clock import local_date
from giving.db import service_tx, tenant_tx
from giving.db.stuck import stuck_items
from giving.integrity.sweep import sweep
from giving.notify.summary import iso_week, queue_monthly_summary, queue_weekly_digest
from giving.ops import repository as repo
from giving.scheduler.runner import Outcome
from giving.tenancy.changes import ChangeApplier

if TYPE_CHECKING:
    from giving.core.ids import TenantId
    from giving.db.pool import Conn
    from giving.integrity.rows import Bound
    from giving.ops.compose import Services

log = logging.getLogger(__name__)

PAYOUT_LOOKBACK: Final = timedelta(days=40)
"""How far back the daily payout pull reads (the jobs table)."""


class Churches(StrEnum):
    """Which churches a job visits."""

    CHARGING = "charging"  # churches_for_jobs(charging=True): active churches
    EVER_ACTIVE = "ever_active"  # churches_for_jobs(charging=False)
    ALL = "all"  # churches_for_mail: every church


class Skipped(Exception):  # noqa: N818 - a step's answer, not an error
    """A step that had nothing to do for this church; ``reason`` is a code."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class StepFailed(Exception):  # noqa: N818 - a step's answer, recorded like any failure
    """A step that ran and found something wrong (``code``), already alerted if needed."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class ItemsFailed(StepFailed):
    """The step ran, but items it isolates failed during it (module docstring): reported as
    a failure of the church, not recorded again as an ``ops_job`` item."""


type Step = Callable[["Services", "TenantId", datetime], None]
type ServiceStep = Callable[["Services", datetime], None]


@dataclass(frozen=True, slots=True)
class Job:
    """One job: its name, how often it is due, which churches it visits, the call per
    church, and whether it sends mail (and so stops while mail is switched off)."""

    name: str
    every: timedelta
    churches: Churches
    step: Step
    about: str
    mail: bool = False
    service_step: ServiceStep | None = None  # once per run, in service scope
    items: tuple[StuckKind, ...] = ()  # the stuck item kinds the step records (docstring)


@dataclass
class JobReport:
    """How one run of a job went. ``failed`` and ``skipped`` hold ``(church id, code)``."""

    job: str
    locked: bool = False  # another runner had the job: nothing was done
    visited: int = 0
    failed: list[tuple[TenantId, str]] = field(default_factory=list)
    skipped: list[tuple[TenantId, str]] = field(default_factory=list)
    service_failed: str | None = None

    @property
    def ok(self) -> bool:
        return not self.failed and self.service_failed is None


def error_code(exc: BaseException) -> str:
    """An exception as a code: its class name in lower case words, never its message."""
    if isinstance(exc, StepFailed):
        return exc.code
    return re.sub(r"(?<!^)(?=[A-Z])", "_", type(exc).__name__).lower()


# --- The steps -----------------------------------------------------------------------------


def _zone(s: Services, tenant_id: TenantId) -> str:
    with tenant_tx(s.pool, tenant_id) as conn:
        return s.tenancy.get_settings(conn).time_zone


def daily_run(s: Services, tenant_id: TenantId, now: datetime) -> None:
    """The scheduler's run for the church's today, and only today (decision 3)."""
    report = s.scheduler.run(tenant_id, run_date=local_date(now, _zone(s, tenant_id)))
    if report.outcome is Outcome.FAILED:  # the run recorded it and alerted (R1); so do we
        raise StepFailed(report.error_code or "scheduler_run_failed")


def resolve_unknown(s: Services, tenant_id: TenantId, now: datetime) -> None:
    """The resolver isolates each attempt (R2); any that failed makes the step fail too, so
    the run reports it (R1; hardening fix A item 8)."""
    report = s.scheduler.resolve(tenant_id)
    if report.errors:
        raise StepFailed(f"resolver_items_failed_{report.errors}")


def events_catch_up(s: Services, tenant_id: TenantId, now: datetime) -> None:
    s.webhooks.catch_up(tenant_id)


def held_payments(s: Services, tenant_id: TenantId, now: datetime) -> None:
    """Ask the processor again about every held payment (one that failed and could not be
    shown canceled) and retry its cancel; release it once final (follow-ups note, item 4).
    Each held item is asked about at the next run after it was held, then once a day; it
    never charges."""
    del now  # the service reads its own clock
    s.webhooks.settle_held(tenant_id)


def apply_changes(s: Services, tenant_id: TenantId, now: datetime) -> None:
    """Hardening fix A: changes to where the money goes, to the contact address and to the
    privacy policy take effect once their wait is over (``tenancy.changes``). A new account's
    key is probed again first, with no transaction open (R5)."""
    ChangeApplier(
        pool=s.pool, admin=s.church_admin, accounts=s.accounts, tenancy=s.tenancy,
        scheduler=s.scheduler, givers=s.givers, enqueue_email=s.outbox, vault=s.vault,
    ).apply_due(tenant_id, at=now)  # fmt: skip


def expire_abandoned(s: Services, tenant_id: TenantId, now: datetime) -> None:
    s.checkout.expire_abandoned(tenant_id, at=now)


def pull_payouts(s: Services, tenant_id: TenantId, now: datetime) -> None:
    today = local_date(now, _zone(s, tenant_id))
    s.reconciler.pull_payouts(tenant_id, since=today - PAYOUT_LOOKBACK)
    decide_deposit_splits(s, tenant_id, now)


def decide_deposit_splits(s: Services, tenant_id: TenantId, now: datetime) -> None:
    """Decide, once, how each deposit now ready is shown (by fund or total only; follow-ups
    note item 1): after the payouts are pulled and after a totals snapshot is published,
    either of which can make a deposit ready."""
    with tenant_tx(s.pool, tenant_id) as conn:
        s.auth.fill_giver_indexes(conn, vault=s.vault)  # R3 F5, as in publish_totals
        settings = s.tenancy.get_settings(conn)
        s.deposits.decide_splits(conn, policy=settings.policy, zone=settings.time_zone, at=now)


def check_integrity(s: Services, tenant_id: TenantId, now: datetime) -> None:
    """Every protected row of the church checked against its MAC (fix-integrity item 2):
    one that fails is recorded and alerted to every officer and the contact address, even if
    nothing used it today."""
    with tenant_tx(s.pool, tenant_id) as conn:

        def report(conn: Conn, bound: Bound) -> None:
            s.outbox.report_hostile(conn, tenant_id, bound, vault=s.vault, at=now)

        failed = sweep(conn, tenant_id, vault=s.vault, report=report)
    if failed:
        raise StepFailed(f"integrity_failed_{failed}")


def self_check(s: Services, tenant_id: TenantId, now: datetime) -> None:
    """The reconcile self-check; it alerts the officers itself. A failed check is a failed
    step here too, so the operator's summary shows it."""
    report = s.reconciler.run_self_check(tenant_id)
    if not report.ok:
        raise StepFailed("self_check_found_" + str(len(report.findings)))


def reprobe(s: Services, tenant_id: TenantId, now: datetime) -> None:
    """Probe every active processor account again (decision 29); one that is no longer safe
    goes back to pending and the officers are alerted by P04."""
    with tenant_tx(s.pool, tenant_id) as conn:
        accounts = repo.active_accounts(conn)
    for account_id in accounts:
        s.accounts.reprobe(s.pool, tenant_id, account_id, at=now)


ALWAYS_SENT: Final = frozenset(
    {
        TemplateKind.USER_SIGN_IN_LINK,
        TemplateKind.GIVER_SIGN_IN_LINK,
        TemplateKind.OFFICER_ALERT,
        TemplateKind.OPERATOR_ACCESS_NOTICE,
    }
)
"""What a church's own mail switch never holds back (module docstring)."""


def deliver_outbox(s: Services, tenant_id: TenantId, now: datetime) -> None:
    with tenant_tx(s.pool, tenant_id) as conn:
        paused = s.tenancy.get_settings(conn).mail_paused
    s.delivery.deliver_due(s.pool, tenant_id, kinds=ALWAYS_SENT if paused else None)


def sign_in_queue(s: Services, tenant_id: TenantId, now: datetime) -> None:
    with tenant_tx(s.pool, tenant_id) as conn:
        s.auth.process_sign_in_requests(conn, vault=s.vault, at=now)


def purge_expired(s: Services, tenant_id: TenantId, now: datetime) -> None:
    with tenant_tx(s.pool, tenant_id) as conn:
        s.auth.purge_expired(conn, at=now)


def purge_global_buckets(s: Services, now: datetime) -> None:
    """The rate-limit buckets kept across churches (fix-auth shared problem 6)."""
    with service_tx(s.pool) as conn:
        s.limiter.purge(conn, at=now)


def publish_totals(s: Services, tenant_id: TenantId, now: datetime) -> None:
    """A totals snapshot of the church's year in progress and of the year before (decision
    12; fix-round-2 C1: a snapshot counts only money paid out in pulled deposits, so the
    last deposits of December arrive in January); each published only when the church's
    cadence allows and enough new givers are in the new deposits (P10's own rule)."""
    with tenant_tx(s.pool, tenant_id) as conn:
        # R3 F5: every church user's address indexed as a giver's, so the count of people
        # leaves the church's own out (users made before migration 0011).
        s.auth.fill_giver_indexes(conn, vault=s.vault)
        settings = s.tenancy.get_settings(conn)
        year = local_date(now, settings.time_zone).year
        for which in (year - 1, year):
            s.totals.publish_snapshot(
                conn, year=which, policy=settings.policy, zone=settings.time_zone, at=now
            )
    decide_deposit_splits(s, tenant_id, now)


def verify_audit_chain(s: Services, tenant_id: TenantId, now: datetime) -> None:
    """Re-check the church's whole audit chain. A break is alerted at once
    (``self_check_failed``): it may mean someone changed the record behind the program."""
    with tenant_tx(s.pool, tenant_id) as conn:
        result = verify_chain(conn, tenant_id=tenant_id, vault=s.vault)
        if result.ok:
            return
        _alert(s, conn, AlertCode.SELF_CHECK_FAILED, str(tenant_id), now)
    raise StepFailed("audit_chain_broken")


def audit_digests(s: Services, tenant_id: TenantId, now: datetime) -> None:
    """The weekly digest (with ``audit.head_sent``) and the monthly summary, each queued once
    per week or month by the outbox's own key; running daily catches a missed day."""
    with tenant_tx(s.pool, tenant_id) as conn:
        today = local_date(now, s.tenancy.get_settings(conn).time_zone)
        queue_weekly_digest(s.outbox, conn, iso_week(today), audit=s.audit, vault=s.vault, at=now)
        queue_monthly_summary(s.outbox, conn, f"{today:%Y-%m}", vault=s.vault, at=now)


def issue_statements(s: Services, tenant_id: TenantId, now: datetime) -> None:
    """Last year's statements, in January (church time), once every gift of that year has
    settled (decision 11); run daily until they are made."""
    with tenant_tx(s.pool, tenant_id) as conn:
        zone = s.tenancy.get_settings(conn).time_zone
        today = local_date(now, zone)
        year = today.year - 1
        if today.month != 1:
            raise Skipped("not_january")
        if repo.year_has_statements(conn, year):
            raise Skipped("already_issued")
        if s.ledger.unsettled_gifts_in_year(conn, year=year, zone=zone):
            raise Skipped("gifts_not_settled")
    report = s.statements.issue_year_in_turns(s.pool, tenant_id, year, vault=s.vault, at=now)
    if report.failed:
        raise StepFailed("statements_set_aside_" + str(len(report.failed)))


def reissue_statements(s: Services, tenant_id: TenantId, now: datetime) -> None:
    """Re-issue any statement a correction changed (contract-gaps 78; review N2)."""
    with tenant_tx(s.pool, tenant_id) as conn:
        s.statements.reissue_all(conn, vault=s.vault, at=now)


_MINUTE, _HOUR, _DAY = timedelta(minutes=1), timedelta(hours=1), timedelta(days=1)

JOBS: Final[tuple[Job, ...]] = (
    Job("sign_in_queue", _MINUTE, Churches.ALL, sign_in_queue,
        "seal and queue the sign-in links people asked for", mail=True,
        items=(StuckKind.SIGN_IN_REQUEST,)),
    Job("outbox", 5 * _MINUTE, Churches.ALL, deliver_outbox, "send the emails that are due",
        mail=True, items=(StuckKind.OUTBOX_EMAIL,)),
    Job("resolver", 10 * _MINUTE, Churches.EVER_ACTIVE, resolve_unknown,
        "settle charges whose result is unknown", items=(StuckKind.UNKNOWN_ATTEMPT,)),
    Job("events_catch_up", _HOUR, Churches.EVER_ACTIVE, events_catch_up,
        "read processor events that never arrived",
        items=(StuckKind.EVENTS_CATCH_UP, StuckKind.PROVIDER_EVENT)),
    Job("abandoned_pages", _HOUR, Churches.EVER_ACTIVE, expire_abandoned,
        "close checkout pages that were never finished", items=(StuckKind.CHECKOUT_EXPIRY,)),
    Job("held_payments", _HOUR, Churches.EVER_ACTIVE, held_payments,
        "ask again about held payments and retry their cancel (each once a day)"),
    Job("apply_changes", _HOUR, Churches.ALL, apply_changes,
        "make confirmed changes take effect once their wait is over (account, contact,"
        " privacy)"),
    Job("daily_run", _HOUR, Churches.CHARGING, daily_run,
        "charge today's recurring gifts (church time; today only)",
        items=(StuckKind.SCHEDULED_GIFT,)),
    Job("payouts", _DAY, Churches.EVER_ACTIVE, pull_payouts,
        "pull and match the processor's payouts",
        items=(StuckKind.PAYOUT, StuckKind.PAYOUT_ACCOUNT)),
    Job("self_check", _DAY, Churches.EVER_ACTIVE, self_check,
        "check the books against themselves and the processor"),
    Job("reprobe", _DAY, Churches.CHARGING, reprobe,
        "check every processor key still cannot move money"),
    Job("purge", _DAY, Churches.ALL, purge_expired,
        "delete expired links, sessions and rate counters",
        service_step=purge_global_buckets),
    Job("totals", _DAY, Churches.EVER_ACTIVE, publish_totals,
        "publish the totals snapshots (deposits already pulled; this year and last)"),
    Job("audit_chain", _DAY, Churches.ALL, verify_audit_chain,
        "re-check each church's audit chain"),
    Job("integrity", _DAY, Churches.ALL, check_integrity,
        "check every sign-in, role, change, link and the contact address against its MAC",
        mail=True),
    Job("audit_digests", _DAY, Churches.EVER_ACTIVE, audit_digests,
        "queue the weekly digest and monthly summary with the chain head"),
    Job("statements_reissue", _DAY, Churches.EVER_ACTIVE, reissue_statements,
        "re-issue statements a correction changed", items=(StuckKind.STATEMENT,)),
    Job("statements_year", _DAY, Churches.EVER_ACTIVE, issue_statements,
        "make last year's statements in January, once every gift has settled"),
)  # fmt: skip
"""Every job, in the order ``run_due`` runs them (payouts before the self-check)."""

JOBS_BY_NAME: Final = {job.name: job for job in JOBS}


def _alert(s: Services, conn: Conn, code: AlertCode, subject: str, now: datetime) -> None:
    zone = s.tenancy.get_settings(conn).time_zone
    s.outbox(
        conn,
        kind=TemplateKind.OFFICER_ALERT,
        recipient=Recipient(RecipientKind.OFFICERS),
        params={
            "alert": code.value,
            "subject_id": subject,
            "day": local_date(now, zone).isoformat(),
        },
        vault=s.vault,
        at=now,
    )


# --- The runner ----------------------------------------------------------------------------


class JobRunner:
    """Runs the jobs of ``jobs`` (default ``JOBS``) against ``services`` (module docstring)."""

    def __init__(self, services: Services, jobs: Sequence[Job] = JOBS) -> None:
        self._s = services
        self._jobs = {job.name: job for job in jobs}

    @property
    def jobs(self) -> list[Job]:
        return list(self._jobs.values())

    def job(self, name: str) -> Job:
        """The job called ``name`` (``KeyError`` for none)."""
        return self._jobs[name]

    def due(self, now: datetime) -> list[Job]:
        """The jobs whose last start is at least ``every`` ago (or that never ran)."""
        with service_tx(self._s.pool) as conn:
            started = {row.job: row.last_started_at for row in repo.job_states(conn)}
        return [
            job
            for job in self._jobs.values()
            if job.name not in started or now - started[job.name] >= job.every
        ]

    def run_due(self) -> list[JobReport]:
        """Run every due job once, in table order."""
        return [self.run(job.name) for job in self.due(self._s.clock.now())]

    def run(self, name: str, *, only: TenantId | None = None) -> JobReport:
        """Run one job now, for every church it visits (or only ``only``, if it is one)."""
        job = self.job(name)
        report = JobReport(job=name)
        with self._s.pool.connection() as lock_conn:
            if not repo.try_lock_job(lock_conn, name):
                report.locked = True
                return report
            try:
                self._run_locked(job, report, only)
            finally:
                repo.unlock_job(lock_conn, name)
        return report

    def _run_locked(self, job: Job, report: JobReport, only: TenantId | None) -> None:
        started = self._s.clock.now()
        with service_tx(self._s.pool) as conn:
            repo.start_job(conn, job.name, at=started)
            churches = self._churches(conn, job.churches)
            mail_off = self._s.tenancy.switches(conn).is_off(GlobalSwitch.OUTGOING_MAIL)
        if only is not None:
            churches = [tid for tid in churches if tid == only]
        for tenant_id in churches:
            self._one(job, tenant_id, report, global_mail_off=mail_off)
        if job.service_step is not None:
            try:
                job.service_step(self._s, self._s.clock.now())
            except Exception as exc:  # noqa: BLE001 - R1: recorded and reported, never lost
                report.service_failed = error_code(exc)
                log.warning("job %s: its service step failed (%s)", job.name, report.service_failed)
        with service_tx(self._s.pool) as conn:
            repo.finish_job(
                conn,
                job.name,
                at=self._s.clock.now(),
                ok=report.ok,
                visited=report.visited,
                failed=len(report.failed),
            )

    def _churches(self, conn: Conn, which: Churches) -> list[TenantId]:
        tenancy = self._s.tenancy
        if which is Churches.ALL:
            return tenancy.churches_for_mail(conn)
        return tenancy.churches_for_jobs(conn, charging=which is Churches.CHARGING)

    def _one(
        self, job: Job, tenant_id: TenantId, report: JobReport, *, global_mail_off: bool
    ) -> None:
        report.visited += 1
        now = self._s.clock.now()
        try:
            if job.mail and global_mail_off:
                raise Skipped("mail_switched_off")
            job.step(self._s, tenant_id, now)
            self._resolve(job, tenant_id, now)
            self._items_failed(job, tenant_id, now)
        except Skipped as skip:
            report.skipped.append((tenant_id, skip.reason))
            return
        except ItemsFailed as exc:  # counted and alerted by the item's own package
            report.failed.append((tenant_id, exc.code))
            log.warning("job %s: church %s failed (%s)", job.name, tenant_id, exc.code)
        except Exception as exc:  # noqa: BLE001 - R2: one church never blocks the next
            code = error_code(exc)
            report.failed.append((tenant_id, code))
            log.warning("job %s: church %s failed (%s)", job.name, tenant_id, code)
            self._record_failure(job, tenant_id, code, now)

    def _items_failed(self, job: Job, tenant_id: TenantId, since: datetime) -> None:
        """Raise ``ItemsFailed`` if any item of the job's kinds failed during its step."""
        if not job.items:
            return
        with tenant_tx(self._s.pool, tenant_id) as conn:
            failed = repo.items_failed_since(conn, job.items, since)
        if failed:
            raise ItemsFailed(f"items_failed_{failed}")

    def _record_failure(self, job: Job, tenant_id: TenantId, code: str, now: datetime) -> None:
        """Count the failure for the church (R2) and alert its officers once it is set aside
        (R1). If even that cannot be written, the report still carries the failure."""
        try:
            with tenant_tx(self._s.pool, tenant_id) as conn:
                state = stuck_items.record_failure(
                    conn, kind=StuckKind.OPS_JOB, subject_id=job.name, error_code=code, at=now
                )
                if state.newly_set_aside:
                    _alert(self._s, conn, AlertCode.ITEM_SET_ASIDE, job.name, now)
        except Exception as exc:  # noqa: BLE001 - the failure is already in the report
            log.warning(
                "job %s: could not record church %s's failure (%s)",
                job.name,
                tenant_id,
                error_code(exc),
            )

    def _resolve(self, job: Job, tenant_id: TenantId, now: datetime) -> None:
        with tenant_tx(self._s.pool, tenant_id) as conn:
            stuck_items.resolve(conn, kind=StuckKind.OPS_JOB, subject_id=job.name, at=now)
