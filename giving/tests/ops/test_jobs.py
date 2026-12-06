# SPDX-License-Identifier: AGPL-3.0-or-later
"""The job runner (``ops.jobs``) on the real services: every job runs, one failing church
never blocks the others (R2), failures are counted, set aside and alerted (R1), one runner
per job, the off switches and the church lists of the lead's decision."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from giving.audit.verify import Problem, Verification
from giving.contracts.reasons import SwitchReason
from giving.contracts.stuck import SET_ASIDE_AFTER_TRIES, StuckKind
from giving.core.errors import Conflict
from giving.core.ids import TenantId
from giving.db import service_tx, tenant_tx
from giving.db.stuck import stuck_items
from giving.notify.statements import YearReport
from giving.notify.summary import queue_weekly_digest
from giving.ops import jobs, repository, switches
from giving.ops.jobs import JOBS, Churches, Job, JobRunner, StepFailed
from giving.ops.switches import SwitchName
from giving.scheduler.runner import Outcome, RunReport
from tests.fixtures.factories import fake_sealed, make_church
from tests.fixtures.real_stack import ReadyChurch, ready_church
from tests.ops.conftest import Ops

pytestmark = pytest.mark.db


def _alerts(ops: Ops, tid: TenantId, alert: str) -> int:
    """Officer alerts of one kind queued for a church (their parameters are sealed, so the
    count of rows whose de-duplication key names the alert)."""
    with tenant_tx(ops.services.pool, tid) as conn:
        row = conn.execute(
            "select count(*) from outbox_emails where kind = 'officer_alert'"
            " and dedupe_key like %s",
            (f"%{alert}%",),
        )
        return int(row.fetchall()[0][0])


def _queued(ops: Ops, tid: TenantId) -> int:
    with tenant_tx(ops.services.pool, tid) as conn:
        row = conn.execute("select count(*) from outbox_emails where status = 'queued'")
        return int(row.fetchall()[0][0])


def _church(ops: Ops) -> ReadyChurch:
    return ready_church(ops.services)  # type: ignore[arg-type]


def test_every_job_runs_cleanly_on_a_ready_church(ops: Ops) -> None:
    church = _church(ops)
    runner = JobRunner(ops.services)
    for job in JOBS:
        report = runner.run(job.name)
        assert report.ok, (job.name, report)
        assert not report.locked
    with service_tx(ops.services.pool) as conn:
        states = {row.job: row for row in repository.job_states(conn)}
    assert set(states) == {job.name for job in JOBS}
    assert all(row.last_outcome == "ok" and row.running_since is None for row in states.values())
    assert runner.run("outbox").ok
    assert _queued(ops, church.tenant_id) == 0  # the outbox job sends what the others queued


def test_the_daily_run_charges_only_today_in_the_churchs_zone(ops: Ops) -> None:
    church = _church(ops)
    ops.clock.set(datetime(2026, 12, 2, 3, 0, tzinfo=UTC))  # still Dec 1 in New York
    assert JobRunner(ops.services).run("daily_run").ok
    with tenant_tx(ops.services.pool, church.tenant_id) as conn:
        dates = conn.execute("select run_date from scheduler_runs").fetchall()
    assert [d[0].isoformat() for d in dates] == ["2026-12-01"]


def test_one_failing_church_never_blocks_the_others_and_is_set_aside_then_resolved(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second, third = _church(ops), _church(ops), _church(ops)
    calls: list[TenantId] = []
    broken = {second.tenant_id}

    def step(s: Any, tid: TenantId, now: datetime) -> None:
        calls.append(tid)
        if tid in broken:
            raise Conflict("this church's step fails")

    job = Job("test_job", timedelta(hours=1), Churches.EVER_ACTIVE, step, "a test job")
    runner = JobRunner(ops.services, [job])
    for attempt in range(1, SET_ASIDE_AFTER_TRIES + 1):
        report = runner.run("test_job")
        assert report.failed == [(second.tenant_id, "conflict")]
        assert report.visited == 3
        assert not report.ok
        with tenant_tx(ops.services.pool, second.tenant_id) as conn:
            row = conn.execute(
                "select tries, status from stuck_items where kind = 'ops_job'"
                " and subject_id = 'test_job'"
            ).fetchone()
        assert row == (attempt, "set_aside" if attempt == SET_ASIDE_AFTER_TRIES else "failing")
    assert calls.count(first.tenant_id) == calls.count(third.tenant_id) == SET_ASIDE_AFTER_TRIES
    assert _alerts(ops, second.tenant_id, "item_set_aside") == 1  # once, when set aside
    assert _alerts(ops, first.tenant_id, "item_set_aside") == 0
    with service_tx(ops.services.pool) as conn:
        state = {row.job: row for row in repository.job_states(conn)}["test_job"]
    assert (state.last_outcome, state.last_ok_at, state.churches_failed) == ("failed", None, 1)
    broken.clear()
    assert runner.run("test_job").ok
    with tenant_tx(ops.services.pool, second.tenant_id) as conn:
        assert not stuck_items.is_set_aside(conn, kind=StuckKind.OPS_JOB, subject_id="test_job")


def test_a_failure_that_cannot_even_be_recorded_is_still_reported(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    church = _church(ops)

    def step(s: Any, tid: TenantId, now: datetime) -> None:
        raise StepFailed("broken_step")

    def cannot_record(*args: Any, **kwargs: Any) -> None:
        raise Conflict("the database refused")

    monkeypatch.setattr(jobs.stuck_items, "record_failure", cannot_record)
    job = Job("test_job", timedelta(hours=1), Churches.ALL, step, "a test job")
    report = JobRunner(ops.services, [job]).run("test_job")
    assert report.failed == [(church.tenant_id, "broken_step")]


def test_a_failing_service_step_fails_the_run(ops: Ops) -> None:
    def service_step(s: Any, now: datetime) -> None:
        raise Conflict("refused")

    job = Job("test_job", timedelta(hours=1), Churches.ALL, lambda s, t, n: None, "a test job",
              service_step=service_step)  # fmt: skip
    report = JobRunner(ops.services, [job]).run("test_job")
    assert (report.ok, report.service_failed) == (False, "conflict")


def test_only_one_runner_runs_a_job_at_once(ops: Ops) -> None:
    _church(ops)
    runner = JobRunner(ops.services)
    with ops.services.pool.connection() as other:
        assert repository.try_lock_job(other, "resolver")
        try:
            report = runner.run("resolver")
        finally:
            repository.unlock_job(other, "resolver")
    assert report.locked
    assert report.visited == 0
    assert runner.run("resolver").ok  # and the lock was let go


def test_a_job_can_run_for_one_church_only(ops: Ops) -> None:
    one, other = _church(ops), _church(ops)
    seen: list[TenantId] = []
    job = Job("test_job", timedelta(hours=1), Churches.ALL,
              lambda s, t, n: seen.append(t), "a test job")  # fmt: skip
    JobRunner(ops.services, [job]).run("test_job", only=other.tenant_id)
    assert seen == [other.tenant_id]
    assert one.tenant_id not in seen


def test_jobs_that_could_touch_money_skip_a_church_never_active_and_mail_does_not(
    ops: Ops,
) -> None:
    """Lead decision at the integration: a church still pending that was never active is
    visited only by the jobs that send what is already queued."""
    active = _church(ops)
    pending = make_church(ops.services.pool, ops.clock).tenant_id
    seen: dict[str, list[TenantId]] = {}
    jobs_ = [
        Job(f"test_{which.value}", timedelta(hours=1), which,
            lambda s, t, n, w=which: seen.setdefault(w.value, []).append(t), "a test job")
        for which in Churches
    ]  # fmt: skip
    runner = JobRunner(ops.services, jobs_)
    for job in jobs_:
        runner.run(job.name)
    assert seen["charging"] == [active.tenant_id]
    assert seen["ever_active"] == [active.tenant_id]
    assert set(seen["all"]) == {active.tenant_id, pending}
    names = {job.name: job.churches for job in JOBS}
    assert {n for n, c in names.items() if c is Churches.ALL} == {
        "sign_in_queue", "outbox", "purge", "audit_chain", "apply_changes",
        "integrity",  # the integrity round: every church's protected rows are looked at
    }  # fmt: skip
    assert {n for n, c in names.items() if c is Churches.CHARGING} == {"daily_run", "reprobe"}


def _queue_receipt_like(ops: Ops, tid: TenantId) -> None:
    """A message a church's mail switch holds back: the weekly digest to its officers."""
    with tenant_tx(ops.services.pool, tid) as conn:
        queue_weekly_digest(ops.services.outbox, conn, "2026-W49", audit=ops.services.audit,
                            vault=ops.services.vault, at=ops.clock.now())  # fmt: skip


def _queued_kinds(ops: Ops, tid: TenantId) -> list[str]:
    with tenant_tx(ops.services.pool, tid) as conn:
        rows = conn.execute(
            "select kind from outbox_emails where status = 'queued' order by kind"
        ).fetchall()
    return [str(r[0]) for r in rows]


def test_the_mail_jobs_honour_both_mail_switches(ops: Ops) -> None:
    """A church's own mail switch holds back everything but sign-in links, officer alerts
    and operator notices (fix B item 6; R4 finding 19); the service-wide one holds back
    everything. Removal proof (fix-B.md): with the church switch skipping the whole outbox
    again, the alert about the switch itself stays queued here."""
    quiet, loud = _church(ops), _church(ops)
    now = ops.clock.now()
    switches.set_church(ops.services, quiet.tenant_id, SwitchName.MAIL, off=True, at=now)
    switches.set_church(ops.services, loud.tenant_id, SwitchName.GIVING, off=False, at=now)
    _queue_receipt_like(ops, quiet.tenant_id)
    runner = JobRunner(ops.services)
    report = runner.run("outbox")
    assert report.ok
    assert report.skipped == []
    # The alert went out; the digest (to the officer and the contact address) is held.
    assert _queued_kinds(ops, quiet.tenant_id) == ["audit_digest", "audit_digest"]
    assert _queued(ops, loud.tenant_id) == 0
    switches.set_church(ops.services, loud.tenant_id, SwitchName.MAIL, off=False, at=now)
    switches.set_global(ops.services, SwitchName.MAIL, off=True, reason=SwitchReason.TEST, at=now)
    report = runner.run("sign_in_queue")
    assert {t for t, why in report.skipped if why == "mail_switched_off"} == {
        quiet.tenant_id, loud.tenant_id
    }  # fmt: skip
    assert _queued(ops, loud.tenant_id) > 0  # queued, not sent, while mail is off
    switches.set_global(
        ops.services, SwitchName.MAIL, off=False, reason=SwitchReason.RESOLVED, at=now
    )
    switches.set_church(ops.services, quiet.tenant_id, SwitchName.MAIL, off=False, at=now)
    assert runner.run("outbox").ok
    assert _queued(ops, quiet.tenant_id) == _queued(ops, loud.tenant_id) == 0


def test_due_jobs_follow_their_cadence(ops: Ops) -> None:
    _church(ops)
    runner = JobRunner(ops.services)
    assert [j.name for j in runner.due(ops.clock.now())] == [j.name for j in JOBS]
    assert len(runner.run_due()) == len(JOBS)
    assert runner.due(ops.clock.now()) == []
    assert runner.run_due() == []
    ops.clock.advance(timedelta(minutes=5))
    assert [j.name for j in runner.due(ops.clock.now())] == ["sign_in_queue", "outbox"]
    ops.clock.advance(timedelta(days=1))
    assert len(runner.due(ops.clock.now())) == len(JOBS)
    assert runner.job("outbox").mail
    assert runner.jobs == list(JOBS)
    with pytest.raises(KeyError):
        runner.job("no_such_job")


def test_a_resolver_item_that_failed_fails_its_step(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hardening fix A item 8: the resolver goes on past one attempt's error, and the run
    still reports it."""
    church = _church(ops)

    class Report:
        errors = 1

    monkeypatch.setattr(ops.services.scheduler, "resolve", lambda tenant_id: Report())
    report = JobRunner(ops.services).run("resolver")
    assert report.failed == [(church.tenant_id, "resolver_items_failed_1")]


def test_a_broken_audit_chain_is_alerted_at_once(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    church = _church(ops)
    broken = Verification(checked=3, head=None, problem=Problem.HASH, bad_seq=4)
    monkeypatch.setattr(jobs, "verify_chain", lambda conn, tenant_id, vault: broken)
    report = JobRunner(ops.services).run("audit_chain")
    assert report.failed == [(church.tenant_id, "audit_chain_broken")]
    assert _alerts(ops, church.tenant_id, "self_check_failed") == 1


def test_a_self_check_with_findings_fails_its_step(ops: Ops) -> None:
    church = _church(ops)
    with tenant_tx(ops.services.pool, church.tenant_id) as conn:
        stuck = None
        for _ in range(SET_ASIDE_AFTER_TRIES):
            stuck = stuck_items.record_failure(
                conn, kind=StuckKind.PAYOUT, subject_id="po_FAKE1", error_code="x",
                at=ops.clock.now(),
            )  # fmt: skip
        assert stuck is not None
        assert stuck.set_aside
    report = JobRunner(ops.services).run("self_check")
    assert report.failed == [(church.tenant_id, "self_check_found_1")]


def test_a_scheduler_run_that_failed_fails_its_step(ops: Ops) -> None:
    church = _church(ops)

    class FailedRun:
        def run(self, tenant_id: TenantId, *, run_date: object) -> RunReport:
            return RunReport(Outcome.FAILED, error_code="item_failed")

    services = dataclasses.replace(ops.services, scheduler=FailedRun())  # type: ignore[arg-type]
    report = JobRunner(services).run("daily_run")
    assert report.failed == [(church.tenant_id, "item_failed")]
    services = dataclasses.replace(ops.services, scheduler=type("F", (), {
        "run": lambda self, tenant_id, run_date: RunReport(Outcome.FAILED)})())  # fmt: skip
    assert JobRunner(services).run("daily_run").failed == [
        (church.tenant_id, "scheduler_run_failed")
    ]


def test_last_years_statements_are_made_in_january_once_settled(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    church = _church(ops)
    runner = JobRunner(ops.services)
    report = runner.run("statements_year")
    assert report.skipped == [(church.tenant_id, "not_january")]
    ops.clock.set(datetime(2027, 1, 4, 15, 0, tzinfo=UTC))
    monkeypatch.setattr(ops.services.ledger, "unsettled_gifts_in_year", lambda *a, **k: 2)
    assert runner.run("statements_year").skipped == [(church.tenant_id, "gifts_not_settled")]
    monkeypatch.undo()
    asked: list[int] = []
    real = ops.services.statements.issue_year_in_turns

    def issue(pool: Any, tenant_id: TenantId, year: int, **kw: Any) -> YearReport:
        asked.append(year)
        return real(pool, tenant_id, year, **kw)

    monkeypatch.setattr(ops.services.statements, "issue_year_in_turns", issue)
    assert runner.run("statements_year").ok
    assert asked == [2026]
    monkeypatch.setattr(repository, "year_has_statements", lambda conn, year: True)
    assert runner.run("statements_year").skipped == [(church.tenant_id, "already_issued")]
    monkeypatch.undo()
    failed = YearReport(year=2026, failed=[church.officer])  # type: ignore[list-item]
    monkeypatch.setattr(ops.services.statements, "issue_year_in_turns", lambda *a, **k: failed)
    assert runner.run("statements_year").failed == [(church.tenant_id, "statements_set_aside_1")]


def test_the_reprobe_job_probes_every_active_account(ops: Ops) -> None:
    church = _church(ops)
    fake = ops.fakes.get(church.tenant_id, church.account_id)
    before = fake._calls.count("probe_capabilities")
    assert JobRunner(ops.services).run("reprobe").ok
    assert fake._calls.count("probe_capabilities") == before + 1


def _broken_second_account(ops: Ops, church: ReadyChurch) -> None:
    """A replaced (disabled) processor account whose key no longer opens: the events catch-up
    visits it and fails, as R4 finding 7's account the program could not open."""
    now = ops.clock.now()
    with tenant_tx(ops.services.pool, church.tenant_id) as conn:
        conn.execute(
            "insert into provider_accounts (tenant_id, processor, mode, key_sealed,"
            " webhook_secret_sealed, status, created_at, updated_at)"
            " values (%s, 'stripe', 'test', %s, %s, 'disabled', %s, %s)",
            (church.tenant_id, fake_sealed(), fake_sealed(), now, now),
        )


def test_the_events_catch_up_reports_an_account_that_failed(ops: Ops) -> None:
    """Fix B item 5 (R4 finding 7): the webhooks package isolates the failing account (the
    other accounts and churches go on) but the job no longer says ``ok``. Removal proof
    (fix-B.md): without ``_items_failed`` this run is ``ok, 0 failed``."""
    broken, fine = _church(ops), _church(ops)
    _broken_second_account(ops, broken)
    report = JobRunner(ops.services).run("events_catch_up")
    assert report.failed == [(broken.tenant_id, "items_failed_1")]
    assert not report.ok
    assert report.visited == 2
    with service_tx(ops.services.pool) as conn:
        state = {row.job: row for row in repository.job_states(conn)}["events_catch_up"]
    assert (state.last_outcome, state.last_ok_at) == ("failed", None)
    with tenant_tx(ops.services.pool, broken.tenant_id) as conn:
        kinds = conn.execute("select kind from stuck_items order by kind").fetchall()
    assert kinds == [("events_catch_up",)]  # no second ops_job item for the same failure
    with tenant_tx(ops.services.pool, fine.tenant_id) as conn:
        assert conn.execute("select count(*) from stuck_items").fetchone() == (0,)
    ops.clock.advance(timedelta(hours=1))
    with tenant_tx(ops.services.pool, broken.tenant_id) as conn:
        conn.execute("update provider_accounts set status = 'pending' where status = 'disabled'")
    assert JobRunner(ops.services).run("events_catch_up").ok  # nothing failed this time


def test_every_job_that_isolates_items_names_their_kinds() -> None:
    """The jobs whose packages record their own items' failures, each with its kinds."""
    named = {job.name: job.items for job in jobs.JOBS if job.items}
    assert named == {
        "sign_in_queue": (StuckKind.SIGN_IN_REQUEST,),
        "outbox": (StuckKind.OUTBOX_EMAIL,),
        "resolver": (StuckKind.UNKNOWN_ATTEMPT,),
        "events_catch_up": (StuckKind.EVENTS_CATCH_UP, StuckKind.PROVIDER_EVENT),
        "abandoned_pages": (StuckKind.CHECKOUT_EXPIRY,),
        "daily_run": (StuckKind.SCHEDULED_GIFT,),
        "payouts": (StuckKind.PAYOUT, StuckKind.PAYOUT_ACCOUNT),
        "statements_reissue": (StuckKind.STATEMENT,),
    }
