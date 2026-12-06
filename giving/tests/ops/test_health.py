# SPDX-License-Identifier: AGPL-3.0-or-later
"""The readiness data (``ops.health``): database, migrations, each job's last success, and
the oldest item still waiting."""

from __future__ import annotations

import dataclasses
import shutil
from datetime import timedelta
from pathlib import Path

import pytest

from giving.contracts.stuck import StuckKind
from giving.db import tenant_tx
from giving.db.migrate import MIGRATIONS_DIR
from giving.db.pool import make_pool
from giving.db.stuck import stuck_items
from giving.ops.health import OVERDUE_AFTER, check_health
from giving.ops.jobs import JOBS, JobRunner
from tests.fixtures.real_stack import ready_church
from tests.ops.conftest import Ops

pytestmark = pytest.mark.db


def test_a_fresh_program_serves_but_is_not_ready_while_every_job_is_overdue(ops: Ops) -> None:
    """Fix B item 5 (R4 finding 10): ``ready`` includes the jobs; ``serving`` (the web's
    ``/ready``) is the database and the migrations alone."""
    health = check_health(ops.services)
    assert health.serving
    assert not health.ready
    assert health.database
    assert health.migrations_current
    assert health.overdue_jobs == tuple(job.name for job in JOBS)
    assert health.oldest_waiting_since is None
    assert all(job.last_started_at is None for job in health.jobs)


def test_jobs_that_ran_are_not_overdue_until_two_cadences_pass(ops: Ops) -> None:
    ready_church(ops.services)  # type: ignore[arg-type]
    runner = JobRunner(ops.services)
    runner.run_due()
    health = check_health(ops.services)
    assert health.overdue_jobs == ()
    assert health.failing_jobs == ()
    assert health.ready
    outbox = next(j for j in health.jobs if j.name == "outbox")
    assert outbox.last_ok_at == ops.clock.now()
    assert outbox.last_outcome == "ok"
    assert outbox.running_since is None
    ops.clock.advance(OVERDUE_AFTER * timedelta(minutes=5) + timedelta(seconds=1))
    assert "outbox" in check_health(ops.services).overdue_jobs
    assert "payouts" not in check_health(ops.services).overdue_jobs
    assert not check_health(ops.services).ready


def test_a_job_whose_last_run_failed_makes_the_program_not_ready(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R4 finding 10: ``health`` said ``ready: yes`` while jobs failed. Removal proof
    (fix-B.md): with ``ready`` back to the database and migrations alone this passes ready."""
    ready_church(ops.services)  # type: ignore[arg-type]
    runner = JobRunner(ops.services)
    runner.run_due()
    assert check_health(ops.services).ready

    def broken(*args: object) -> None:
        raise RuntimeError("test")

    job = dataclasses.replace(runner.job("payouts"), step=broken)
    JobRunner(ops.services, [job]).run("payouts")
    health = check_health(ops.services)
    assert health.failing_jobs == ("payouts",)
    assert health.serving
    assert not health.ready


def test_the_oldest_waiting_item_across_churches_is_shown(ops: Ops) -> None:
    first = ready_church(ops.services)  # type: ignore[arg-type]
    second = ready_church(ops.services)  # type: ignore[arg-type]
    third = ready_church(ops.services)  # type: ignore[arg-type]
    start = ops.clock.now()
    for church, ago in ((first, 2), (second, 5), (third, 1)):
        with tenant_tx(ops.services.pool, church.tenant_id) as conn:
            stuck_items.record_failure(
                conn, kind=StuckKind.PAYOUT, subject_id="po_FAKE1", error_code="x",
                at=start - timedelta(days=ago),
            )  # fmt: skip
    health = check_health(ops.services)
    assert health.oldest_waiting_since == start - timedelta(days=5)
    assert health.oldest_waiting_church == str(second.tenant_id)


def test_a_database_with_other_migrations_is_not_ready(ops: Ops, tmp_path: Path) -> None:
    for path in MIGRATIONS_DIR.glob("*.sql"):
        shutil.copy(path, tmp_path / path.name)
    assert check_health(ops.services, migrations_dir=tmp_path).serving
    following = len(list(MIGRATIONS_DIR.glob("*.sql"))) + 1
    (tmp_path / f"{following:04d}_future.sql").write_text("select 1;\n")
    health = check_health(ops.services, migrations_dir=tmp_path)
    assert health.database
    assert not health.migrations_current
    assert not health.ready


def test_a_database_that_does_not_answer_is_not_ready(ops: Ops) -> None:
    closed = make_pool(ops.db.app_url, min_size=1, max_size=1)
    closed.close()
    health = check_health(dataclasses.replace(ops.services, pool=closed))
    assert not health.database
    assert not health.ready
    assert health.jobs == ()
