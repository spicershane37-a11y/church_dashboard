# SPDX-License-Identifier: AGPL-3.0-or-later
"""Money that arrived for a gift still open stops that gift (fix-round-3 item 1; R3, R4).

When a payment carrying one of our references is taken but cannot be recorded as its gift
(for example it came through an attempt we hold as never sent while the gift waits for its
next try), the money is recorded as an unmatched payment naming the gift. From then on the
gift is never tried again: the run skips it (no retry, no "skipped" notice from the expiry),
the resolver never replays its open attempt (it only looks up), and the database refuses any
new attempt for that gift or for its schedule and due date (migration 0008)."""

from __future__ import annotations

from datetime import date, timedelta

import psycopg
import pytest

from giving.contracts.email import TemplateKind
from giving.contracts.provider import DEFAULT_REPLAY_WINDOW, FailureCode
from giving.contracts.reasons import UnmatchedReason
from giving.contracts.scheduler import RETRY_EXPIRES_AFTER
from giving.core.ids import GiftId
from giving.core.money import Cents
from giving.scheduler import Outcome
from giving.scheduler.charging import FIRST_UNKNOWN_CHECK
from tests.conftest import TestDatabase
from tests.fixtures.factories import insert_attempt
from tests.integration.scheduler.harness import Scripted, Step, World

pytestmark = pytest.mark.db

D = date(2026, 12, 1)


def _money_arrives(world: World, gift: GiftId) -> None:
    """What the webhooks package records for such a payment (tested there)."""
    with world.tx() as conn:
        world.ledger.record_unmatched_payment(
            conn,
            provider_account_id=world.account_id,
            payment_ref=f"pi_FAKE{gift.hex[:12]}",
            amount_cents=Cents(5000),
            claimed_gift_id=gift,
            reason=UnmatchedReason.DUPLICATE_PAYMENT,
            at=world.clock.now(),
        )


def _attempts(world: World, gift: GiftId) -> list[str]:
    return [
        r[0]
        for r in world.rows(
            "select status from gift_attempts where gift_id = %s order by attempt_no", gift
        )
    ]


def _charges(world: World, gift: GiftId) -> int:
    return len([c for c in world.provider.calls if c.startswith("charge_saved") and
                str(gift) in c])  # fmt: skip


def test_a_gift_waiting_after_a_charge_never_sent_is_not_charged_again(world: World) -> None:
    sid = world.schedule(start=D)
    other = world.schedule(start=D)
    world.script(sid, Step.REFUSED)
    world.run()
    (gift,) = world.gift_ids(sid)
    assert world.gifts(sid) == [(D, "created")]
    _money_arrives(world, gift)
    world.clock.advance(timedelta(hours=1))
    assert world.run().outcome is Outcome.COMPLETED  # skipped, not an error of the run
    assert _attempts(world, gift) == ["not_sent"]
    assert world.gifts(other) == [(D, "succeeded")]
    world.go_to(D + timedelta(days=5))
    assert world.run().outcome is Outcome.COMPLETED
    assert world.gifts(sid) == [(D, "created")]  # not cancelled late: a person decides
    assert world.outbox.of(TemplateKind.GIFT_SKIPPED) == []
    world.assert_never_charged_twice()


def test_a_failed_gift_waiting_for_its_retry_is_not_retried(world: World) -> None:
    sid = world.schedule(start=D)
    world.script(sid, Scripted(Step.DECLINE, FailureCode.TRY_AGAIN_LATER))
    world.run()
    (gift,) = world.gift_ids(sid)
    assert world.one("select next_attempt_on from gifts where id = %s", gift) is not None
    _money_arrives(world, gift)
    world.go_to(D + timedelta(days=1))
    assert world.run().outcome is Outcome.COMPLETED
    assert _attempts(world, gift) == ["failed"]
    # Nor does its retry expire into a "skipped" notice: the giver paid.
    world.go_to(D + RETRY_EXPIRES_AFTER + timedelta(days=1))
    assert world.run().outcome is Outcome.COMPLETED
    assert world.gifts(sid) == [(D, "failed")]
    assert world.outbox.of(TemplateKind.GIFT_SKIPPED) == []
    assert _charges(world, gift) == 1


def test_the_next_due_date_is_charged_as_usual(world: World) -> None:
    sid = world.schedule(start=D)
    world.script(sid, Step.REFUSED)
    world.run()
    (gift,) = world.gift_ids(sid)
    _money_arrives(world, gift)
    world.go_to(date(2027, 1, 1))
    world.run()
    assert world.gifts(sid) == [(D, "created"), (date(2027, 1, 1), "succeeded")]


def test_an_unknown_charge_of_such_a_gift_is_never_replayed_only_looked_up(world: World) -> None:
    sid = world.schedule(start=D)
    world.schedule(start=D)
    world.script(sid, Step.TIMEOUT_NO_CHARGE)
    world.run()
    started = world.clock.now()
    (gift,) = world.gift_ids(sid)
    _money_arrives(world, gift)
    world.clock.advance(FIRST_UNKNOWN_CHECK)
    report = world.resolve()
    assert (report.replayed, report.waited) == (0, 1)
    assert _charges(world, gift) == 1
    world.clock.set(started + DEFAULT_REPLAY_WINDOW + timedelta(minutes=1))
    assert world.resolve().looked_up == 1
    assert _charges(world, gift) == 1
    world.assert_never_charged_twice()


def test_the_database_refuses_an_attempt_for_the_same_schedule_and_due_date(
    world: World, test_db: TestDatabase
) -> None:
    """The second half of migration 0008's rule. While ``gifts_one_per_schedule_and_date``
    stands no second gift can exist for one schedule and date, so this lifts that rule
    inside the test's own transaction only (rolled back), to show the block does not rest
    on it."""
    sid = world.schedule(start=D)
    world.script(sid, Step.REFUSED)
    world.run()
    (gift,) = world.gift_ids(sid)
    _money_arrives(world, gift)
    with psycopg.Connection.connect(test_db.admin_url) as admin:
        admin.execute("alter table gifts drop constraint gifts_one_per_schedule_and_date")
        admin.execute("create temp table twin on commit drop as select * from gifts where id = %s",
                      (gift,))  # fmt: skip
        admin.execute("update twin set id = gen_random_uuid()")
        columns = ", ".join(
            r[0]
            for r in admin.execute(
                "select column_name from information_schema.columns where table_name = 'gifts'"
                " and table_schema = 'public' and is_generated = 'NEVER' order by ordinal_position"
            ).fetchall()
        )
        (twin,) = admin.execute(
            f"insert into gifts ({columns}) select {columns} from twin returning id"  # noqa: S608
        ).fetchall()
        with pytest.raises(psycopg.errors.RaiseException, match="has already arrived"):
            insert_attempt(admin, world.tenant_id, twin[0], world.clock)
        admin.rollback()
    assert world.one("select count(*) from gifts where schedule_id = %s", sid) == 1
