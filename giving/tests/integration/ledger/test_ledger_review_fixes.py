# SPDX-License-Identifier: AGPL-3.0-or-later
"""The ledger after its review (``reviews/ledger.md``; DECISIONS-AFTER-REVIEW 1, 2, 6):
gifts dated by the processor's clock, amounts checked, moves tied to their attempts, a
person settling an unknown attempt, no second key after money, and the row locks that keep
two workers apart."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest
from psycopg import errors

from giving.contracts.ledger import (
    AttemptKind,
    AttemptOutcome,
    AttemptRecord,
    AttemptStatus,
    GiftStatus,
    PaymentFacts,
)
from giving.contracts.provider import FailureCode
from giving.contracts.reasons import GiftEventReason
from giving.core.clock import FakeClock
from giving.core.errors import Conflict, InvalidInput, NotFound
from giving.core.ids import AttemptId, GiftId, UserId, new_uuid
from giving.db.pool import Conn, Pool
from giving.ledger import api
from tests.fixtures.factories import insert_user
from tests.integration.ledger.support import (
    ZONE,
    World,
    bank_payment,
    card_payment,
    events_of,
    gift_row,
    make_world,
    two_at_once,
)

S = GiftStatus
A = AttemptStatus


@pytest.fixture
def world(app_pool: Pool, clock: FakeClock) -> World:
    return make_world(app_pool, clock)


def succeed(
    world: World,
    conn: Conn,
    gift_id: GiftId,
    payment: PaymentFacts,
    *,
    at: datetime | None = None,
    attempt_id: AttemptId | None = None,
) -> object:
    return world.ledger.move_gift(
        conn,
        gift_id,
        S.SUCCEEDED,
        reason=GiftEventReason.PAYMENT_SUCCEEDED,
        at=at or world.clock.now(),
        zone=ZONE,
        attempt_id=attempt_id,
        payment=payment,
    )


def succeeded_at_of(conn: Conn, gift_id: GiftId) -> object:
    row = conn.execute("select succeeded_at from gifts where id = %s", (gift_id,)).fetchone()
    assert row is not None
    return row[0]


# --- H1: the processor's time dates the gift (decision 1) --------------------------------------


def test_a_card_gift_is_dated_by_when_the_processor_took_it_not_when_we_heard(
    world: World,
) -> None:
    """Review ledger H1: taken at 23:58 on 31 December in New York, heard of at 00:05 on
    1 January; the gift belongs to the year it was given in."""
    taken = datetime(2027, 1, 1, 4, 58, tzinfo=UTC)  # 23:58 on 31 Dec in New York
    heard = datetime(2027, 1, 1, 5, 5, tzinfo=UTC)
    with world.tx() as conn:
        gift = world.new_gift(conn)
        paid = replace(card_payment(taken - timedelta(minutes=1)), succeeded_at=taken)
        done = succeed(world, conn, gift.id, paid, at=heard)
        assert done.effective_date == date(2026, 12, 31)  # type: ignore[attr-defined]
        assert succeeded_at_of(conn, gift.id) == taken
        row = conn.execute(
            "select occurred_at from gift_events where gift_id = %s and to_status = 'succeeded'",
            (gift.id,),
        ).fetchone()
        assert row == (heard,)  # the event says when we recorded it


def test_a_bank_gift_is_dated_by_when_the_debit_began_and_keeps_the_processors_time(
    world: World,
) -> None:
    began = datetime(2026, 12, 30, 15, tzinfo=UTC)
    cleared = datetime(2027, 1, 4, 15, tzinfo=UTC)
    with world.tx() as conn:
        gift = world.new_gift(conn)
        done = succeed(
            world, conn, gift.id, replace(bank_payment(began), succeeded_at=cleared), at=cleared
        )
        assert done.effective_date == date(2026, 12, 30)  # type: ignore[attr-defined]
        assert succeeded_at_of(conn, gift.id) == cleared


def test_success_needs_the_processors_time_of_success(world: World) -> None:
    with world.tx() as conn:
        gift = world.new_gift(conn)
        for wrong in (None, datetime(2026, 12, 1, 12)):  # noqa: DTZ001 - the point of the test
            paid = replace(card_payment(world.clock.now()), succeeded_at=wrong)
            with pytest.raises(InvalidInput, match="payment"):
                succeed(world, conn, gift.id, paid)
        assert events_of(conn, gift.id)[-1][2] == "created"


# --- M7: the amount taken is the gift's total (decision 6) -------------------------------------


@pytest.mark.parametrize("taken", [4999, 5001])
def test_success_with_another_amount_is_refused(world: World, taken: int) -> None:
    with world.tx() as conn:
        gift = world.new_gift(conn, 5000)
        before = gift_row(conn, gift.id)
        with pytest.raises(Conflict, match="another amount") as refused:
            succeed(world, conn, gift.id, card_payment(world.clock.now(), amount=taken))
        assert refused.value.__cause__ is None
        assert gift_row(conn, gift.id) == before
        succeed(world, conn, gift.id, card_payment(world.clock.now(), amount=5000))


# --- M3: moves agree with the gift's attempts --------------------------------------------------


@pytest.mark.parametrize("attempt_status", [A.STARTED, A.FAILED, A.REQUIRES_ACTION, A.UNKNOWN])
def test_money_is_taken_only_through_an_attempt_that_took_it(
    world: World, attempt_status: AttemptStatus
) -> None:
    with world.tx() as conn:
        gift = world.new_gift(conn)
        attempt = world.start(conn, gift.id)
        if attempt_status is not A.STARTED:
            world.finish(conn, attempt, attempt_status)
        before = gift_row(conn, gift.id)
        with pytest.raises(Conflict, match="did not take the money") as refused:
            succeed(world, conn, gift.id, card_payment(world.clock.now()), attempt_id=attempt.id)
        assert refused.value.__cause__ is None
        assert gift_row(conn, gift.id) == before


@pytest.mark.parametrize("attempt_status", [A.SUCCEEDED, A.PROCESSING])
def test_an_attempt_that_took_or_is_taking_the_money_moves_its_gift_to_success(
    world: World, attempt_status: AttemptStatus
) -> None:
    with world.tx() as conn:
        gift = world.new_gift(conn)
        attempt = world.start(conn, gift.id)
        world.finish(conn, attempt, attempt_status, payment_ref="pi_FAKE_t")
        paid = card_payment(world.clock.now(), "pi_FAKE_t")
        done = succeed(world, conn, gift.id, paid, attempt_id=attempt.id)
        assert done.status is S.SUCCEEDED  # type: ignore[attr-defined]


def test_a_payment_that_needed_the_giver_and_succeeds_late_is_recorded(world: World) -> None:
    """Integration (webhooks F9 against ledger M3): an attempt that ended ``requires_action``
    carrying a payment may still take that money when the giver authenticates late; its
    success is recorded through the attempt (R4), even after the gift was failed. Another
    payment through the same attempt is still refused."""
    with world.tx() as conn:
        gift = world.new_gift(conn)
        attempt = world.start(conn, gift.id)
        world.finish(conn, attempt, A.REQUIRES_ACTION, payment_ref="pi_FAKE_late")
        world.move(conn, gift.id, S.FAILED)
        with pytest.raises(Conflict, match="did not take the money"):
            succeed(
                world, conn, gift.id, card_payment(world.clock.now(), "pi_FAKE_other"),
                attempt_id=attempt.id,
            )  # fmt: skip
        done = succeed(
            world, conn, gift.id, card_payment(world.clock.now(), "pi_FAKE_late"),
            attempt_id=attempt.id,
        )  # fmt: skip
        assert done.status is S.SUCCEEDED  # type: ignore[attr-defined]
        # Integration-seams 6.2 (migration 0004): the attempt moves to succeeded with it.
        moved = world.ledger.get_attempt(conn, attempt.id)
        assert (moved.status, moved.payment_ref, moved.failure_code) == (
            A.SUCCEEDED, "pi_FAKE_late", None,
        )  # fmt: skip


def _closed_never_confirmed(world: World, conn: Conn) -> tuple[GiftId, AttemptId]:
    """A gift whose charge was closed "outcome never confirmed" (decision 2), as the
    resolver closes it."""
    gift = world.new_gift(conn)
    attempt = world.start(conn, gift.id)
    world.finish(conn, attempt, A.UNKNOWN)
    world.move(conn, gift.id, S.UNKNOWN, reason=GiftEventReason.OUTCOME_UNKNOWN)
    world.ledger.finish_attempt(
        conn, attempt.id, AttemptOutcome(A.NOT_SENT), at=world.clock.now(), expect=A.UNKNOWN
    )
    world.ledger.move_gift(
        conn, gift.id, S.FAILED, reason=GiftEventReason.OUTCOME_NEVER_CONFIRMED,
        at=world.clock.now(), zone=ZONE, attempt_id=attempt.id,
    )  # fmt: skip
    return gift.id, attempt.id


def test_money_taken_on_a_charge_never_confirmed_is_recorded_through_it(world: World) -> None:
    """Fix-round-2 C2 (R4; migration 0007): the money is recorded on the gift, dated by the
    processor, and the attempt moves to succeeded with it; once only."""
    with world.tx() as conn:
        gift, attempt = _closed_never_confirmed(world, conn)
        taken = card_payment(world.clock.now() - timedelta(days=9), "pi_FAKE_lost")
        done = succeed(world, conn, gift, taken, attempt_id=attempt)
        assert done.status is S.SUCCEEDED  # type: ignore[attr-defined]
        assert done.effective_date == (world.clock.now() - timedelta(days=9)).date()  # type: ignore[attr-defined]
        moved = world.ledger.get_attempt(conn, attempt)
        assert (moved.status, moved.payment_ref) == (A.SUCCEEDED, "pi_FAKE_lost")
        # Once: the same payment again changes nothing; another payment is refused.
        again = succeed(world, conn, gift, taken, attempt_id=attempt)
        assert again.status is S.SUCCEEDED  # type: ignore[attr-defined]
        with pytest.raises(Conflict):
            succeed(world, conn, gift, card_payment(world.clock.now(), "pi_FAKE_other"),
                    attempt_id=attempt)  # fmt: skip


def test_a_charge_never_confirmed_moves_only_with_its_money(world: World) -> None:
    """Nothing else moves it: not ``finish_attempt`` alone (the gift and attempt would
    disagree), not while its gift is anything but failed, and the database refuses the same
    (no payment named, gift not failed)."""
    with world.tx() as conn:
        gift, attempt = _closed_never_confirmed(world, conn)
        for expect in (None, A.UNKNOWN):
            with pytest.raises(Conflict):
                world.ledger.finish_attempt(
                    conn, attempt, AttemptOutcome(A.SUCCEEDED, payment_ref="pi_FAKE_l"),
                    at=world.clock.now(), expect=expect,
                )  # fmt: skip
        # A new try was started (as a person may): the old attempt's money is no longer
        # the gift's to take through it while that try is open.
        world.start(conn, gift)
        with pytest.raises(Conflict):
            succeed(world, conn, gift, card_payment(world.clock.now(), "pi_FAKE_l"),
                    attempt_id=attempt)  # fmt: skip
    named = (
        "update gift_attempts set status = 'succeeded', payment_ref = 'pi_FAKE_db' where id = %s"
    )
    with world.tx() as conn:
        _, bare = _closed_never_confirmed(world, conn)
        stopped, other = _closed_never_confirmed(world, conn)
        world.ledger.move_gift(
            conn, stopped, S.CANCELLED, reason=GiftEventReason.GIVER_CANCELLED,
            at=world.clock.now(), zone=ZONE,
        )  # fmt: skip
    with world.tx() as conn, pytest.raises(errors.RaiseException, match="naming its payment"):
        conn.execute("update gift_attempts set status = 'succeeded' where id = %s", (bare,))
    with world.tx() as conn, pytest.raises(errors.RaiseException, match="gift is failed"):
        conn.execute(named, (other,))
    with world.tx() as conn:  # the database allows exactly the late success itself
        conn.execute(named, (bare,))


def test_money_through_a_not_sent_attempt_of_a_gift_not_failed_is_refused(world: World) -> None:
    """Only a gift closed failed takes late money through its not_sent attempt: one the
    runner held as never sent is still open to its own retry rules (the caller records the
    money as unmatched instead)."""
    with world.tx() as conn:
        gift = world.new_gift(conn)
        attempt = world.start(conn, gift.id)
        world.finish(conn, attempt, A.NOT_SENT)
        with pytest.raises(Conflict, match="did not take the money"):
            succeed(world, conn, gift.id, card_payment(world.clock.now(), "pi_FAKE_n"),
                    attempt_id=attempt.id)  # fmt: skip
        assert world.ledger.get_attempt(conn, attempt.id).status is A.NOT_SENT


def test_charges_never_confirmed_are_listed_for_an_officer_to_ask_about(world: World) -> None:
    with world.tx() as conn:
        _, old = _closed_never_confirmed(world, conn)
        world.clock.advance(timedelta(days=3))
        _, recent = _closed_never_confirmed(world, conn)
        gift, paid = _closed_never_confirmed(world, conn)
        succeed(world, conn, gift, card_payment(world.clock.now(), "pi_FAKE_p"), attempt_id=paid)
        plain = world.new_gift(conn)  # a not_sent attempt the resolver never closed
        never = world.start(conn, plain.id)
        world.finish(conn, never, A.NOT_SENT)
        since = world.clock.now() - timedelta(days=1)
        assert [a.id for a in world.ledger.never_confirmed_attempts(conn, started_after=since)] == [
            recent
        ]
        earlier = since - timedelta(days=10)
        found = world.ledger.never_confirmed_attempts(conn, started_after=earlier, limit=1)
        assert [a.id for a in found] == [old]
        with pytest.raises(InvalidInput):
            world.ledger.never_confirmed_attempts(conn, started_after=since.replace(tzinfo=None))


def test_an_attempt_that_needed_the_giver_without_a_payment_stays_final(world: World) -> None:
    """Migration 0004 lets ``requires_action`` move on only through the payment it carries;
    one without a payment can take no money later, so it is final (code and database)."""
    with world.tx() as conn:
        gift = world.new_gift(conn)
        attempt = world.start(conn, gift.id)
        world.finish(conn, attempt, A.REQUIRES_ACTION)
        for then in (
            AttemptOutcome(A.SUCCEEDED, payment_ref="pi_FAKE_x"),
            AttemptOutcome(A.FAILED, payment_ref="pi_FAKE_x", failure_code=FailureCode.OTHER),
        ):
            with pytest.raises(Conflict, match="carries no payment") as refused:
                world.ledger.finish_attempt(conn, attempt.id, then, at=world.clock.now())
            assert refused.value.__cause__ is None


def test_no_success_while_an_attempt_is_still_open(world: World) -> None:
    with world.tx() as conn:
        gift = world.new_gift(conn)
        world.start(conn, gift.id)
        with pytest.raises(Conflict, match="another attempt of the gift is still open"):
            succeed(world, conn, gift.id, card_payment(world.clock.now()))


@pytest.mark.parametrize(("to", "open_as"), [(S.FAILED, A.STARTED), (S.CANCELLED, A.UNKNOWN)])
def test_a_gift_does_not_fail_or_stop_while_an_attempt_may_take_money(
    world: World, to: GiftStatus, open_as: AttemptStatus
) -> None:
    """Review ledger M3 (c): the attempt would stay open for ever and block every retry."""
    with world.tx() as conn:
        gift = world.new_gift(conn)
        attempt = world.start(conn, gift.id)
        if open_as is not A.STARTED:
            world.finish(conn, attempt, open_as)
        for named in (None, attempt.id):
            with pytest.raises(Conflict, match="still open") as refused:
                world.ledger.move_gift(
                    conn,
                    gift.id,
                    to,
                    reason=GiftEventReason.PAYMENT_FAILED
                    if to is S.FAILED
                    else GiftEventReason.GIVER_CANCELLED,
                    at=world.clock.now(),
                    zone=ZONE,
                    attempt_id=named,
                )
            assert refused.value.__cause__ is None


@pytest.mark.parametrize("to", [S.FAILED, S.PROCESSING, S.CANCELLED])
def test_an_attempt_that_took_the_money_moves_its_gift_nowhere_but_success(
    world: World, to: GiftStatus
) -> None:
    with world.tx() as conn:
        gift = world.new_gift(conn)
        attempt = world.start(conn, gift.id)
        world.finish(conn, attempt, A.SUCCEEDED, payment_ref="pi_FAKE_took")
        with pytest.raises(Conflict, match="took the money"):
            world.ledger.move_gift(
                conn,
                gift.id,
                to,
                reason={
                    S.FAILED: GiftEventReason.PAYMENT_FAILED,
                    S.PROCESSING: GiftEventReason.PROCESSOR_ACCEPTED,
                    S.CANCELLED: GiftEventReason.GIVER_CANCELLED,
                }[to],
                at=world.clock.now(),
                zone=ZONE,
                attempt_id=attempt.id,
            )


def test_only_settle_unknown_writes_a_persons_decision(world: World) -> None:
    with world.tx() as conn:
        gift = world.new_gift(conn)
        world.move(conn, gift.id, S.UNKNOWN)
        with pytest.raises(InvalidInput, match="settle_unknown"):
            world.ledger.move_gift(
                conn,
                gift.id,
                S.CANCELLED,
                reason=GiftEventReason.PERSON_DECIDED,
                at=world.clock.now(),
                zone=ZONE,
            )


# --- A person settles an unknown attempt (contract-gaps 82) ------------------------------------


def unknown_attempt(world: World, conn: Conn) -> AttemptRecord:
    gift = world.new_gift(conn)
    attempt = world.start(conn, gift.id)
    world.finish(conn, attempt, A.UNKNOWN)
    world.ledger.record_unknown_check(conn, attempt.id, next_check_at=None, needs_person=True)
    world.ledger.move_gift(
        conn,
        gift.id,
        S.UNKNOWN,
        reason=GiftEventReason.OUTCOME_UNKNOWN,
        at=world.clock.now(),
        zone=ZONE,
        attempt_id=attempt.id,
    )
    return attempt


def settle(
    world: World,
    conn: Conn,
    attempt: AttemptRecord,
    outcome: AttemptOutcome,
    payment: PaymentFacts | None = None,
    by: UserId | None = None,
) -> object:
    return world.ledger.settle_unknown(
        conn,
        attempt.id,
        outcome=outcome,
        payment=payment,
        by=by or insert_user(conn, world.tenant_id, world.clock),
        at=world.clock.now(),
        zone=ZONE,
    )


def test_a_person_finds_the_money_and_settles_attempt_and_gift_together(world: World) -> None:
    with world.tx() as conn:
        attempt = unknown_attempt(world, conn)
        paid = card_payment(world.clock.now(), "pi_FAKE_found")
        done = settle(world, conn, attempt, AttemptOutcome(A.SUCCEEDED), paid)
        assert (done.status, done.payment_ref) == (S.SUCCEEDED, "pi_FAKE_found")  # type: ignore[attr-defined]
        finished = world.ledger.get_attempt(conn, attempt.id)
        assert (finished.status, finished.payment_ref) == (A.SUCCEEDED, "pi_FAKE_found")
        assert finished.finished_at == world.clock.now()
        assert finished.needs_person is False
        assert events_of(conn, attempt.gift_id)[-1][1:5] == (
            "unknown",
            "succeeded",
            "person_decided",
            attempt.id,
        )
        assert world.ledger.unknown_attempts_due(conn, now=world.clock.now()) == []


@pytest.mark.parametrize("outcome", [A.FAILED, A.REQUIRES_ACTION, A.NOT_SENT])
def test_a_person_decides_no_money_was_taken_and_nothing_retries_it(
    world: World, outcome: AttemptStatus
) -> None:
    code = FailureCode.OTHER if outcome is not A.NOT_SENT else None
    with world.tx() as conn:
        attempt = unknown_attempt(world, conn)
        done = settle(world, conn, attempt, AttemptOutcome(outcome, failure_code=code))
        assert done.status is S.FAILED  # type: ignore[attr-defined]
        assert done.next_attempt_on is None  # type: ignore[attr-defined]
        assert world.ledger.get_attempt(conn, attempt.id).status is outcome
        # The attempt is closed, so the gift could be tried again deliberately.
        assert world.start(conn, attempt.gift_id).attempt_no == 2


def test_settling_is_all_or_nothing(world: World) -> None:
    """The amount is wrong: the gift is refused, so the attempt stays unknown too."""
    with world.tx() as conn:
        attempt = unknown_attempt(world, conn)
        wrong = card_payment(world.clock.now(), "pi_FAKE_w", amount=1)
        with pytest.raises(Conflict, match="another amount"):
            settle(world, conn, attempt, AttemptOutcome(A.SUCCEEDED), wrong)
        assert world.ledger.get_attempt(conn, attempt.id).status is A.UNKNOWN
        assert world.ledger.get_gift(conn, attempt.gift_id).status is S.UNKNOWN


def test_settling_refuses_what_a_person_cannot_decide(world: World) -> None:
    with world.tx() as conn:
        attempt = unknown_attempt(world, conn)
        paid = card_payment(world.clock.now(), "pi_FAKE_s")
        failed = AttemptOutcome(A.FAILED, failure_code=FailureCode.OTHER)
        for outcome, payment in (
            (AttemptOutcome(A.PROCESSING), None),  # the resolver's to learn, not a person's
            (AttemptOutcome(A.EXPIRED), None),
            (AttemptOutcome(A.SUCCEEDED), None),  # money taken needs the payment
            (failed, paid),  # no money taken carries none
            (AttemptOutcome(A.SUCCEEDED, payment_ref="pi_FAKE_other"), paid),
        ):
            with pytest.raises(InvalidInput):
                settle(world, conn, attempt, outcome, payment)
        with pytest.raises(InvalidInput):
            world.ledger.settle_unknown(
                conn,
                attempt.id,
                outcome=failed,
                payment=None,
                by=insert_user(conn, world.tenant_id, world.clock),
                at=datetime(2026, 12, 1),  # noqa: DTZ001 - the point of the test
                zone=ZONE,
            )
        with pytest.raises(NotFound):
            settle(world, conn, replace(attempt, id=AttemptId(new_uuid())), failed)
        assert world.ledger.get_attempt(conn, attempt.id).status is A.UNKNOWN
        # Settled once; a second time there is nothing unknown left to settle.
        settle(world, conn, attempt, AttemptOutcome(A.SUCCEEDED), paid)
        with pytest.raises(Conflict, match="unknown"):
            settle(world, conn, attempt, AttemptOutcome(A.SUCCEEDED), paid)


def test_an_attempt_still_running_is_not_a_persons_to_settle(world: World) -> None:
    with world.tx() as conn:
        gift = world.new_gift(conn)
        attempt = world.start(conn, gift.id)
        with pytest.raises(Conflict, match="unknown") as refused:
            settle(world, conn, attempt, AttemptOutcome(A.NOT_SENT))
        assert refused.value.__cause__ is None


# --- M2: never a second key after money may have moved -----------------------------------------


@pytest.mark.parametrize(
    ("first", "payment_ref"),
    [(A.SUCCEEDED, "pi_FAKE_s"), (A.SUCCEEDED, None), (A.REQUIRES_ACTION, "pi_FAKE_r")],
)
def test_no_new_attempt_after_one_that_took_or_may_take_the_money(
    world: World, first: AttemptStatus, payment_ref: str | None
) -> None:
    """Review ledger M2: the attempt finished, the gift not yet moved (a crash between two
    transactions). A second attempt would be a second key and a second charge."""
    with world.tx() as conn:
        gift = world.new_gift(conn)
        attempt = world.start(conn, gift.id)
        world.finish(conn, attempt, first, payment_ref=payment_ref)
        with pytest.raises(Conflict, match="earlier attempt") as refused:
            world.start(conn, gift.id)
        assert refused.value.__cause__ is None


@pytest.mark.parametrize("first", [A.FAILED, A.NOT_SENT, A.REQUIRES_ACTION])
def test_an_attempt_that_ended_without_money_allows_the_next(
    world: World, first: AttemptStatus
) -> None:
    with world.tx() as conn:
        gift = world.new_gift(conn)
        attempt = world.start(conn, gift.id)
        world.finish(conn, attempt, first, payment_ref="pi_FAKE_f" if first is A.FAILED else None)
        assert world.start(conn, gift.id).attempt_no == 2


def test_an_attempt_succeeding_while_another_worker_starts_one_is_never_doubled(
    world: World,
) -> None:
    """The worker that records the success holds the attempt; the one starting a new attempt
    sees either the open attempt or the money, never neither."""
    with world.tx() as conn:
        gift = world.new_gift(conn)
        attempt = world.start(conn, gift.id)
    first, second = two_at_once(
        world,
        lambda conn: world.finish(conn, attempt, A.SUCCEEDED, payment_ref="pi_FAKE_race"),
        lambda conn: world.start(conn, gift.id),
    )
    assert isinstance(first, AttemptRecord)
    assert isinstance(second, Conflict)
    with world.tx() as conn, pytest.raises(Conflict, match="earlier attempt"):
        world.start(conn, gift.id)


def test_attempts_are_read_one_at_a_time_and_the_latest_first(world: World) -> None:
    """Contract-gaps 25: the one way other packages read attempts."""
    with world.tx() as conn:
        gift = world.new_gift(conn)
        assert world.ledger.latest_attempt(conn, gift.id) is None
        first = world.ledger.start_attempt(
            conn, gift.id, kind=AttemptKind.CHECKOUT, at=world.clock.now()
        )
        world.finish(conn, first, A.EXPIRED)
        second = world.start(conn, gift.id)
        assert world.ledger.get_attempt(conn, first.id).status is A.EXPIRED
        assert world.ledger.get_attempt(conn, second.id, for_update=True) == second
        assert world.ledger.latest_attempt(conn, gift.id) == second
        latest_page = world.ledger.latest_attempt(conn, gift.id, kind=AttemptKind.CHECKOUT)
        assert latest_page is not None
        assert latest_page.id == first.id
        assert latest_page.status is A.EXPIRED
        assert world.ledger.latest_attempt(conn, GiftId(new_uuid())) is None
        with pytest.raises(NotFound):
            world.ledger.get_attempt(conn, AttemptId(new_uuid()))


def test_get_attempt_for_update_holds_the_row(world: World) -> None:
    with world.tx() as conn:
        attempt = world.start(conn, world.new_gift(conn).id)

    def lock_then_fail(conn: Conn) -> AttemptRecord:
        world.ledger.get_attempt(conn, attempt.id, for_update=True)
        return world.finish(conn, attempt, A.FAILED)

    first, second = two_at_once(
        world,
        lock_then_fail,
        lambda conn: world.ledger.get_attempt(conn, attempt.id, for_update=True),
    )
    assert isinstance(first, AttemptRecord)
    assert getattr(second, "status", None) is A.FAILED  # it waited for the first to commit


def test_an_unknown_attempt_is_checked_first_ten_minutes_on(world: World) -> None:
    """Contract-gaps 24: ``started -> unknown``, then the first check, counted as check 1."""
    with world.tx() as conn:
        attempt = world.start(conn, world.new_gift(conn).id)
        unknown = world.finish(conn, attempt, A.UNKNOWN)
        assert unknown.check_count == 0
        checked = world.ledger.record_unknown_check(
            conn,
            attempt.id,
            next_check_at=world.clock.now() + timedelta(minutes=10),
            needs_person=False,
        )
        assert checked.check_count == 1
        assert world.ledger.unknown_attempts_due(conn, now=world.clock.now()) == []
        later = world.clock.now() + timedelta(minutes=10)
        assert [a.id for a in world.ledger.unknown_attempts_due(conn, now=later)] == [attempt.id]


def test_unknown_attempts_come_due_a_bounded_number_at_a_time(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review ledger L9."""
    monkeypatch.setattr(api, "UNKNOWN_DUE_LIMIT", 2)
    with world.tx() as conn:
        made = []
        for _ in range(3):
            world.clock.advance(timedelta(minutes=1))
            made.append(world.finish(conn, world.start(conn, world.new_gift(conn).id), A.UNKNOWN))
        due = world.ledger.unknown_attempts_due(conn, now=world.clock.now())
    assert [a.id for a in due] == [made[0].id, made[1].id]


# --- The row locks (review ledger L1, L2) ------------------------------------------------------


def test_two_workers_moving_one_gift_both_end_well(world: World) -> None:
    """Review ledger L1 (removal R16): the second mover waits for the gift's lock and then
    finds the gift already where it wanted it, so it returns it instead of failing."""
    with world.tx() as conn:
        gift = world.new_gift(conn)
    paid = card_payment(world.clock.now(), "pi_FAKE_both")
    first, second = two_at_once(
        world,
        lambda conn: succeed(world, conn, gift.id, paid),
        lambda conn: succeed(world, conn, gift.id, paid),
    )
    assert getattr(first, "status", None) is S.SUCCEEDED
    assert getattr(second, "status", None) is S.SUCCEEDED
    with world.tx() as conn:
        assert [e[2] for e in events_of(conn, gift.id)] == ["created", "succeeded"]


def test_two_workers_naming_two_pages_for_one_gift_keep_the_first(world: World) -> None:
    """Review ledger L2 (removal R31): without the gift's lock both would read no page and
    the second would silently replace the first."""
    with world.tx() as conn:
        gift = world.new_gift(conn)
    now = world.clock.now()
    first, second = two_at_once(
        world,
        lambda conn: world.ledger.set_checkout_ref(conn, gift.id, "cs_FAKE_one", at=now),
        lambda conn: world.ledger.set_checkout_ref(conn, gift.id, "cs_FAKE_two", at=now),
    )
    assert first is None
    assert isinstance(second, Conflict)
    with world.tx() as conn:
        assert world.ledger.get_gift(conn, gift.id).checkout_ref == "cs_FAKE_one"
