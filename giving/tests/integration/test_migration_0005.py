# SPDX-License-Identifier: AGPL-3.0-or-later
"""Migration 0005 and ``StuckItems.set_aside_now``: a held attempt is a stuck item set aside
at once (join note, item 4), counted by the self-check until its attempt is final, then
resolved by ``release_held``."""

from __future__ import annotations

from datetime import timedelta

import pytest

from giving.contracts.stuck import HELD_ATTEMPT_CODE, StuckKind
from giving.core.clock import FakeClock
from giving.core.errors import InvalidInput
from giving.db import tenant_tx
from giving.db.pool import Pool
from giving.db.stuck import stuck_items
from giving.reconcile.selfcheck import FindingCode, release_held, standing_findings
from tests.fixtures.factories import (
    insert_attempt,
    insert_fund,
    insert_gift,
    insert_giver,
    make_church,
)

pytestmark = pytest.mark.db

HELD = StuckKind.HELD_ATTEMPT


def test_an_item_set_aside_now_is_listed_at_once_and_alerted_once(
    app_pool: Pool, clock: FakeClock
) -> None:
    church = make_church(app_pool, clock)
    with tenant_tx(app_pool, church.tenant_id) as conn:
        first = stuck_items.set_aside_now(
            conn, kind=HELD, subject_id="a-1", error_code=HELD_ATTEMPT_CODE, at=clock.now()
        )
        clock.advance(timedelta(hours=1))
        second = stuck_items.set_aside_now(
            conn, kind=HELD, subject_id="a-1", error_code=HELD_ATTEMPT_CODE, at=clock.now()
        )
        [item] = stuck_items.set_aside_items(conn)
        assert (item.kind, item.subject_id, item.tries) == (HELD, "a-1", 2)
        assert item.set_aside_at == clock.now() - timedelta(hours=1)  # the first time
        stuck_items.resolve(conn, kind=HELD, subject_id="a-1", at=clock.now())
        again = stuck_items.set_aside_now(
            conn, kind=HELD, subject_id="a-1", error_code=HELD_ATTEMPT_CODE, at=clock.now()
        )
        [item] = stuck_items.set_aside_items(conn)
        assert (item.tries, item.set_aside_at) == (1, clock.now())
        stuck_items.record_failure(
            conn, kind=HELD, subject_id="a-2", error_code="x", at=clock.now()
        )  # failing, not set aside yet
        failing_now = stuck_items.set_aside_now(
            conn, kind=HELD, subject_id="a-2", error_code=HELD_ATTEMPT_CODE, at=clock.now()
        )
        assert stuck_items.is_set_aside(conn, kind=HELD, subject_id="a-2")
        with pytest.raises(InvalidInput):
            stuck_items.set_aside_now(
                conn, kind=HELD, subject_id="a-3", error_code="A message", at=clock.now()
            )
    assert (first, second, again, failing_now) == (True, False, True, True)


def test_a_held_attempt_is_counted_until_its_attempt_is_final(
    app_pool: Pool, clock: FakeClock
) -> None:
    church = make_church(app_pool, clock)
    tid = church.tenant_id
    with tenant_tx(app_pool, tid) as conn:
        giver, fund = insert_giver(conn, tid, clock), insert_fund(conn, tid, clock)
        gift = insert_gift(conn, tid, giver, fund, clock)
        attempt = str(insert_attempt(conn, tid, gift, clock))
        conn.execute(
            "update gift_attempts set status = 'requires_action', payment_ref = 'pi_FAKE1',"
            " failure_code = 'generic_decline', finished_at = %s where id = %s",
            (clock.now(), attempt),
        )
        stuck_items.set_aside_now(
            conn, kind=HELD, subject_id=attempt, error_code=HELD_ATTEMPT_CODE, at=clock.now()
        )
        assert release_held(conn, stuck_items, now=clock.now()) == []
        found = standing_findings(conn, set_aside=stuck_items.set_aside_items(conn))
        assert [(f.code, f.subject_id) for f in found] == [
            (FindingCode.ITEM_SET_ASIDE, f"held_attempt:{attempt}")
        ]
        conn.execute(
            "update gift_attempts set status = 'failed' where id = %s", (attempt,)
        )  # the processor canceled it
        assert release_held(conn, stuck_items, now=clock.now()) == [attempt]
        assert standing_findings(conn, set_aside=stuck_items.set_aside_items(conn)) == []
        assert release_held(conn, stuck_items, now=clock.now()) == []
