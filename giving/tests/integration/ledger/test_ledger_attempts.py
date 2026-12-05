# SPDX-License-Identifier: AGPL-3.0-or-later
"""Attempts: written before the processor is asked, one open at a time, finished once (P03;
decisions D18, D19, D29, D32)."""

from __future__ import annotations

import threading
from datetime import timedelta

import pytest
from psycopg import errors

from giving.contracts.ledger import (
    AttemptKind,
    AttemptOutcome,
    AttemptStatus,
    GiftStatus,
    idempotency_key_for,
)
from giving.contracts.provider import FailureCode, MethodKind
from giving.contracts.settings import STANDARD_CARD_RATE, fee_cover_cents
from giving.core.clock import FakeClock
from giving.core.errors import Conflict, InvalidInput, NotFound
from giving.core.ids import AttemptId, GiftId, new_uuid
from giving.core.money import Cents
from giving.db import tenant_tx
from giving.db.pool import Pool
from tests.integration.ledger.support import World, make_world

A = AttemptStatus


@pytest.fixture
def world(app_pool: Pool, clock: FakeClock) -> World:
    return make_world(app_pool, clock)


def test_an_attempt_is_derived_from_its_gift(world: World) -> None:
    extra = fee_cover_cents(Cents(2000), STANDARD_CARD_RATE)
    with world.tx() as conn:
        gift = world.new_gift(
            conn,
            2000,
            fee_cover_cents=extra,
            fee_rate=STANDARD_CARD_RATE,
            method_kind=MethodKind.CARD,
        )
        attempt = world.start(conn, gift.id)
    assert attempt.gift_id == gift.id
    assert attempt.attempt_no == 1
    assert attempt.idempotency_key == idempotency_key_for(gift.id, 1)
    assert attempt.amount_cents == gift.total_cents == 2000 + extra
    assert attempt.provider_account_id == world.account_id
    assert attempt.kind is AttemptKind.SAVED_CHARGE
    assert (attempt.status, attempt.finished_at, attempt.check_count) == (A.STARTED, None, 0)
    assert attempt.started_at == world.clock.now()


def test_a_second_attempt_waits_until_the_first_is_finished(world: World) -> None:
    with world.tx() as conn:
        gift = world.new_gift(conn)
        first = world.start(conn, gift.id)
        with pytest.raises(Conflict, match="open attempt") as refused:
            world.start(conn, gift.id)
        assert refused.value.__cause__ is None  # refused by the code, before the database
        world.finish(conn, first, A.FAILED)
        world.move(conn, gift.id, GiftStatus.FAILED)
        second = world.start(conn, gift.id)
        assert (second.attempt_no, second.idempotency_key) == (
            2,
            idempotency_key_for(gift.id, 2),
        )


@pytest.mark.parametrize(
    "status",
    [GiftStatus.PROCESSING, GiftStatus.SUCCEEDED, GiftStatus.UNKNOWN, GiftStatus.CANCELLED],
)
def test_a_gift_that_cannot_take_money_takes_no_attempt(world: World, status: GiftStatus) -> None:
    with world.tx() as conn:
        gift = world.new_gift(conn)
        world.move(conn, gift.id, status)
        with pytest.raises(Conflict, match="takes no new attempt"):
            world.start(conn, gift.id)
        with pytest.raises(NotFound):
            world.start(conn, GiftId(new_uuid()))


def test_two_workers_starting_one_gift_make_exactly_one_attempt(
    app_pool: Pool, world: World
) -> None:
    with world.tx() as conn:
        gift = world.new_gift(conn)
    barrier = threading.Barrier(2)
    results: list[str] = []

    def worker() -> None:
        barrier.wait()
        try:
            with tenant_tx(app_pool, world.tenant_id) as conn:
                world.start(conn, gift.id)
                # Hold the gift's lock a moment so the other worker queues behind it.
                conn.execute("select pg_sleep(0.2)")
            results.append("started")
        except Conflict as exc:
            # Refused by the ledger itself, having waited for the gift's lock and then seen
            # the other attempt; not merely by the database's unique index.
            results.append("refused" if exc.__cause__ is None else "refused by the index")

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == ["refused", "started"]
    with world.tx() as conn:
        row = conn.execute("select count(*) from gift_attempts where gift_id = %s", (gift.id,))
        assert row.fetchone() == (1,)


def test_an_attempt_finishes_with_its_outcome_and_the_same_outcome_again_changes_nothing(
    world: World,
) -> None:
    with world.tx() as conn:
        gift = world.new_gift(conn)
        attempt = world.start(conn, gift.id)
        world.clock.advance(timedelta(seconds=5))
        done = world.finish(
            conn, attempt, A.SUCCEEDED, payment_ref="pi_FAKE_a", processor_code="ch_ok"
        )
        assert (done.status, done.payment_ref, done.finished_at) == (
            A.SUCCEEDED,
            "pi_FAKE_a",
            world.clock.now(),
        )
        world.clock.advance(timedelta(seconds=5))
        assert world.finish(conn, done, A.SUCCEEDED, payment_ref="pi_FAKE_a") == done
        assert world.finish(conn, done, A.SUCCEEDED) == done
        with pytest.raises(Conflict, match="cannot move"):
            world.finish(conn, done, A.FAILED)
        with pytest.raises(Conflict, match="payment never changes"):
            world.finish(conn, done, A.SUCCEEDED, payment_ref="pi_FAKE_b")


def test_a_failure_recorded_again_with_another_code_is_refused(world: World) -> None:
    with world.tx() as conn:
        attempt = world.start(conn, world.new_gift(conn).id)
        done = world.finish(
            conn,
            attempt,
            A.FAILED,
            failure_code=FailureCode.EXPIRED_CARD,
            processor_code="expired_card",
        )
        assert done.failure_code is FailureCode.EXPIRED_CARD
        assert world.finish(conn, done, A.FAILED, failure_code=FailureCode.EXPIRED_CARD) == done
        with pytest.raises(Conflict, match="differently"):
            world.finish(conn, done, A.FAILED, failure_code=FailureCode.INSUFFICIENT_FUNDS)


def test_an_unknown_attempt_stays_open_and_leaves_unknown_cleanly(world: World) -> None:
    with world.tx() as conn:
        attempt = world.start(conn, world.new_gift(conn).id)
        unknown = world.finish(conn, attempt, A.UNKNOWN)
        assert (unknown.status, unknown.finished_at) == (A.UNKNOWN, None)
        flagged = world.ledger.record_unknown_check(
            conn,
            attempt.id,
            next_check_at=world.clock.now() + timedelta(hours=1),
            needs_person=True,
        )
        assert (flagged.check_count, flagged.needs_person) == (1, True)
        moving = world.finish(conn, flagged, A.PROCESSING, payment_ref="pi_FAKE_u")
        assert (moving.next_check_at, moving.needs_person, moving.finished_at) == (
            None,
            False,
            None,
        )
        done = world.finish(conn, moving, A.SUCCEEDED)
        assert done.payment_ref == "pi_FAKE_u"
        assert done.finished_at == world.clock.now()


def test_an_unknown_attempt_is_never_confirmed_only_by_whoever_resolved_it(world: World) -> None:
    """Fix-scheduler shared problem 4 (review scheduler M2): a late run that still thinks its
    attempt ``started`` cannot overwrite the resolver's ``unknown`` with ``not_sent``; the
    resolver, which read ``unknown`` under the row lock, says so with ``expect``."""
    with world.tx() as conn:
        attempt = world.start(conn, world.new_gift(conn).id)
        world.finish(conn, attempt, A.UNKNOWN)
        for expect in (None, A.STARTED):
            with pytest.raises(Conflict):
                world.ledger.finish_attempt(
                    conn, attempt.id, AttemptOutcome(A.NOT_SENT), at=world.clock.now(),
                    expect=expect,
                )  # fmt: skip
            assert world.ledger.get_attempt(conn, attempt.id).status is A.UNKNOWN
        done = world.ledger.finish_attempt(
            conn, attempt.id, AttemptOutcome(A.NOT_SENT), at=world.clock.now(), expect=A.UNKNOWN
        )
        assert done.status is A.NOT_SENT


def test_an_attempt_no_longer_in_the_expected_status_is_not_finished(world: World) -> None:
    with world.tx() as conn:
        attempt = world.start(conn, world.new_gift(conn).id)
        world.finish(conn, attempt, A.UNKNOWN)
        with pytest.raises(Conflict, match="not started"):
            world.ledger.finish_attempt(
                conn, attempt.id, AttemptOutcome(A.PROCESSING, payment_ref="pi_FAKE_x"),
                at=world.clock.now(), expect=A.STARTED,
            )  # fmt: skip
        assert world.ledger.get_attempt(conn, attempt.id).status is A.UNKNOWN


def test_only_a_checkout_attempt_expires(world: World) -> None:
    with world.tx() as conn:
        saved = world.start(conn, world.new_gift(conn).id)
        with pytest.raises(Conflict, match="only a checkout"):
            world.finish(conn, saved, A.EXPIRED)
        page = world.ledger.start_attempt(
            conn, world.new_gift(conn).id, kind=AttemptKind.CHECKOUT, at=world.clock.now()
        )
        assert world.finish(conn, page, A.EXPIRED).status is A.EXPIRED


def test_a_bad_processor_code_is_refused_and_the_attempt_is_left_as_it_was(world: World) -> None:
    with world.tx() as conn:
        attempt = world.start(conn, world.new_gift(conn).id)
        with pytest.raises(InvalidInput):
            world.finish(conn, attempt, A.FAILED, processor_code="has spaces in it")
        assert world.finish(conn, attempt, A.UNKNOWN).status is A.UNKNOWN
        with pytest.raises(NotFound):
            world.ledger.finish_attempt(
                conn, AttemptId(new_uuid()), AttemptOutcome(status=A.UNKNOWN), at=world.clock.now()
            )


def test_a_finished_attempt_is_refused_by_the_database_too(world: World) -> None:
    with world.tx() as conn:
        attempt = world.start(conn, world.new_gift(conn).id)
        world.finish(conn, attempt, A.FAILED)
    with world.tx() as conn, pytest.raises(errors.RaiseException):
        conn.execute("update gift_attempts set status = 'succeeded' where id = %s", (attempt.id,))


def test_checks_of_unknown_attempts_are_counted_and_a_person_once_needed_stays_needed(
    world: World,
) -> None:
    with world.tx() as conn:
        attempt = world.start(conn, world.new_gift(conn).id)
        with pytest.raises(Conflict, match="only an unknown"):
            world.ledger.record_unknown_check(
                conn, attempt.id, next_check_at=None, needs_person=False
            )
        world.finish(conn, attempt, A.UNKNOWN)
        first = world.ledger.record_unknown_check(
            conn, attempt.id, next_check_at=None, needs_person=True
        )
        second = world.ledger.record_unknown_check(
            conn, attempt.id, next_check_at=world.clock.now(), needs_person=False
        )
        assert (first.check_count, second.check_count) == (1, 2)
        assert second.needs_person is True
        assert second.next_check_at == world.clock.now()
        with pytest.raises(NotFound):
            world.ledger.record_unknown_check(
                conn, AttemptId(new_uuid()), next_check_at=None, needs_person=False
            )
        with pytest.raises(InvalidInput):
            world.ledger.record_unknown_check(
                conn,
                attempt.id,
                next_check_at=world.clock.now().replace(tzinfo=None),
                needs_person=False,
            )


def test_unknown_attempts_come_due_oldest_first(world: World) -> None:
    now = world.clock.now()
    with world.tx() as conn:
        attempts = {}
        for name in ("fresh", "due", "later", "person", "person_timer", "done"):
            world.clock.advance(timedelta(minutes=1))
            attempt = world.start(conn, world.new_gift(conn).id)
            attempts[name] = world.finish(conn, attempt, A.UNKNOWN)
        check = world.ledger.record_unknown_check
        check(conn, attempts["due"].id, next_check_at=now, needs_person=False)
        check(conn, attempts["later"].id, next_check_at=now + timedelta(days=1), needs_person=False)
        check(conn, attempts["person"].id, next_check_at=None, needs_person=True)
        check(conn, attempts["person_timer"].id, next_check_at=now, needs_person=True)
        world.finish(conn, attempts["done"], A.FAILED)
        world.start(conn, world.new_gift(conn).id)  # started, never unknown
        due = world.ledger.unknown_attempts_due(conn, now=world.clock.now())
    assert [a.id for a in due] == [
        attempts["fresh"].id,
        attempts["due"].id,
        attempts["person_timer"].id,
    ]
    with world.tx() as conn, pytest.raises(InvalidInput):
        world.ledger.unknown_attempts_due(conn, now=now.replace(tzinfo=None))
