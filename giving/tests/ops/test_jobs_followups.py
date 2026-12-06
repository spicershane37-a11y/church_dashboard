# SPDX-License-Identifier: AGPL-3.0-or-later
"""The jobs the follow-ups added or changed (follow-ups note items 1 and 4): the totals job
and the payouts job each decide the deposits made ready, in the church's own transaction;
the ``held_payments`` job asks again about held payments, hourly."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from giving.ops.jobs import JOBS_BY_NAME, Churches, JobRunner
from tests.fixtures.real_stack import ready_church
from tests.ops.conftest import Ops

pytestmark = pytest.mark.db


@pytest.mark.parametrize("job", ["totals", "payouts"])
def test_the_totals_and_payouts_jobs_decide_the_deposits_made_ready(
    ops: Ops, job: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    church = ready_church(ops.services)  # type: ignore[arg-type]
    calls: list[dict[str, Any]] = []
    real = ops.services.deposits.decide_splits

    def spy(conn: Any, **kwargs: Any) -> int:
        calls.append(kwargs)
        return real(conn, **kwargs)

    monkeypatch.setattr(ops.services.deposits, "decide_splits", spy)
    report = JobRunner(ops.services).run(job, only=church.tenant_id)
    assert report.ok
    assert len(calls) == 1
    assert calls[0]["zone"] == "America/New_York"
    assert calls[0]["at"] == ops.clock.now()


def test_held_payments_are_asked_about_every_hour_in_every_church_ever_active(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = JOBS_BY_NAME["held_payments"]
    assert (job.every, job.churches) == (timedelta(hours=1), Churches.EVER_ACTIVE)
    church = ready_church(ops.services)  # type: ignore[arg-type]
    asked: list[object] = []
    monkeypatch.setattr(ops.services.webhooks, "settle_held", lambda tid: asked.append(tid) or 0)
    assert JobRunner(ops.services).run("held_payments", only=church.tenant_id).ok
    assert asked == [church.tenant_id]


def test_the_totals_job_publishes_this_year_and_last(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fix-round-2 C1: totals count only deposits already pulled, and the last deposits of
    December arrive in January, so the job publishes the year before too (each only when
    its own rule allows)."""
    church = ready_church(ops.services)  # type: ignore[arg-type]
    years: list[int] = []
    real = ops.services.totals.publish_snapshot

    def spy(conn: Any, **kwargs: Any) -> int | None:
        years.append(kwargs["year"])
        return real(conn, **kwargs)

    monkeypatch.setattr(ops.services.totals, "publish_snapshot", spy)
    assert JobRunner(ops.services).run("totals", only=church.tenant_id).ok
    assert years == [ops.clock.now().year - 1, ops.clock.now().year]
