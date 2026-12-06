# SPDX-License-Identifier: AGPL-3.0-or-later
"""Migration 0006, part 1: the database refuses a live repeating gift on an archived fund and
refuses to archive a fund with live repeating gifts (decision 34; join note section 7 item 7),
also when the two are written at the same moment by two transactions."""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import timedelta

import psycopg
import pytest

from giving.core.clock import FakeClock
from giving.core.ids import FundId, GiverId, TenantId
from giving.db import tenant_tx
from giving.db.pool import Conn, Pool
from tests.fixtures.factories import (
    insert_active_schedule,
    insert_fund,
    insert_giver,
    insert_schedule,
    make_church,
)

pytestmark = pytest.mark.db

ARCHIVE = "update funds set status = 'archived', updated_at = %s where id = %s"
CANCEL = "update schedules set status = 'cancelled', cancelled_at = %s where id = %s"


def _church(pool: Pool, clock: FakeClock) -> tuple[TenantId, GiverId, FundId]:
    tid = make_church(pool, clock).tenant_id
    with tenant_tx(pool, tid) as conn:
        return tid, insert_giver(conn, tid, clock), insert_fund(conn, tid, clock)


def _refused(pool: Pool, tid: TenantId, write: Callable[[Conn], object]) -> str:
    with pytest.raises(psycopg.errors.RaiseException) as caught, tenant_tx(pool, tid) as conn:
        write(conn)
    return str(caught.value)


def test_a_fund_with_a_live_schedule_is_not_archived(app_pool: Pool, clock: FakeClock) -> None:
    tid, giver, fund = _church(app_pool, clock)
    with tenant_tx(app_pool, tid) as conn:
        pending = insert_schedule(conn, tid, giver, fund, clock)
    message = _refused(app_pool, tid, lambda c: c.execute(ARCHIVE, (clock.now(), fund)))
    assert "live repeating gifts" in message
    with tenant_tx(app_pool, tid) as conn:  # paused is live too
        conn.execute(CANCEL, (clock.now(), pending))
        active = insert_active_schedule(conn, tid, giver, fund, clock).schedule_id
        conn.execute("update schedules set status = 'paused' where id = %s", (active,))
    _refused(app_pool, tid, lambda c: c.execute(ARCHIVE, (clock.now(), fund)))
    with tenant_tx(app_pool, tid) as conn:  # blocked and cancelled are not live
        conn.execute("update schedules set status = 'blocked' where id = %s", (active,))
        conn.execute(ARCHIVE, (clock.now(), fund))
        # Renaming an archived fund, or archiving it again, is no new archive.
        conn.execute("update funds set name = 'Test Fund renamed' where id = %s", (fund,))
        conn.execute(ARCHIVE, (clock.now(), fund))
        [(status,)] = conn.execute("select status from funds where id = %s", (fund,))
    assert status == "archived"


def test_no_schedule_becomes_live_on_an_archived_fund(app_pool: Pool, clock: FakeClock) -> None:
    tid, giver, fund = _church(app_pool, clock)
    with tenant_tx(app_pool, tid) as conn:
        other = insert_fund(conn, tid, clock)
        blocked = insert_active_schedule(conn, tid, giver, fund, clock).schedule_id
        moving = insert_active_schedule(conn, tid, giver, other, clock).schedule_id
        conn.execute("update schedules set status = 'blocked' where id = %s", (blocked,))
        conn.execute(ARCHIVE, (clock.now(), fund))
    # Written live (a new schedule starts pending_setup, which is live).
    message = _refused(app_pool, tid, lambda c: insert_schedule(c, tid, giver, fund, clock))
    assert "archived fund" in message
    # Re-activated.
    _refused(
        app_pool,
        tid,
        lambda c: c.execute("update schedules set status = 'active' where id = %s", (blocked,)),
    )
    # Moved to the archived fund while live.
    _refused(
        app_pool,
        tid,
        lambda c: c.execute("update schedules set fund_id = %s where id = %s", (fund, moving)),
    )
    with tenant_tx(app_pool, tid) as conn:
        # What stays allowed: a blocked schedule on the archived fund is cancelled, a live one
        # on an active fund changes amount, pauses and resumes.
        conn.execute(CANCEL, (clock.now(), blocked))
        conn.execute("update schedules set amount_cents = 6000 where id = %s", (moving,))
        conn.execute("update schedules set status = 'paused' where id = %s", (moving,))
        conn.execute("update schedules set status = 'active' where id = %s", (moving,))
        rows = conn.execute(
            "select status from schedules where id = any(%s) order by status",
            ([blocked, moving],),
        ).fetchall()
    assert [r[0] for r in rows] == ["active", "cancelled"]


@pytest.mark.parametrize("first", ["schedule", "archive"])
def test_a_schedule_and_an_archive_at_the_same_moment_never_both_commit(
    app_pool: Pool, clock: FakeClock, first: str
) -> None:
    """Two transactions: whichever writes first holds the fund row; the other waits for it
    and then sees what it wrote, so exactly one of them succeeds."""
    tid, giver, fund = _church(app_pool, clock)
    started, release = threading.Event(), threading.Event()
    outcome: dict[str, str] = {}

    def schedule(conn: Conn) -> None:
        insert_schedule(conn, tid, giver, fund, clock)

    def archive(conn: Conn) -> None:
        conn.execute(ARCHIVE, (clock.now() + timedelta(seconds=1), fund))

    def run(name: str, write: Callable[[Conn], None], hold: bool) -> None:
        try:
            with tenant_tx(app_pool, tid) as conn:
                conn.execute("set local lock_timeout = '20s'")
                write(conn)
                if hold:
                    started.set()
                    assert release.wait(20)
            outcome[name] = "committed"
        except psycopg.errors.RaiseException:
            outcome[name] = "refused"

    writers = {"schedule": schedule, "archive": archive}
    second = "archive" if first == "schedule" else "schedule"
    holder = threading.Thread(target=run, args=(first, writers[first], True))
    holder.start()
    assert started.wait(20)
    waiter = threading.Thread(target=run, args=(second, writers[second], False))
    waiter.start()
    waiter.join(0.5)
    assert waiter.is_alive()  # it waits for the fund row
    release.set()
    holder.join(20)
    waiter.join(20)
    assert outcome == {first: "committed", second: "refused"}


def test_the_losing_side_of_the_race_gets_plain_words_not_the_database_error(
    app_pool: Pool, clock: FakeClock
) -> None:
    """Fix-round-2 C7 (follow-ups item 5): a schedule write that the database refuses
    because its fund was archived meanwhile is a ``Conflict`` with plain words, in a
    savepoint, so the caller's transaction goes on; any other refusal is not hidden."""
    from giving.contracts.ledger import ScheduleStatus
    from giving.core.errors import Conflict
    from giving.scheduler import repository

    tid, giver, fund = _church(app_pool, clock)
    with tenant_tx(app_pool, tid) as conn:
        blocked = insert_active_schedule(conn, tid, giver, fund, clock).schedule_id
        conn.execute("update schedules set status = 'blocked' where id = %s", (blocked,))
        conn.execute(ARCHIVE, (clock.now(), fund))
    with tenant_tx(app_pool, tid) as conn:
        with pytest.raises(Conflict, match="that fund was closed"):
            repository.set_status(conn, blocked, ScheduleStatus.ACTIVE, at=clock.now())
        assert conn.execute(
            "select status from schedules where id = %s", (blocked,)
        ).fetchone() == ("blocked",)  # the transaction is still usable
        with pytest.raises(psycopg.errors.RaiseException), repository.fund_still_open(conn):
            conn.execute("do $$ begin raise exception 'something else'; end $$")
