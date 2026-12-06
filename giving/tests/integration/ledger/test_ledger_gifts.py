# SPDX-License-Identifier: AGPL-3.0-or-later
"""Gifts: creation, the one function that moves them, and how they were paid (P03)."""

from __future__ import annotations

import itertools
import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from psycopg import errors

from giving.contracts.common import PageRequest
from giving.contracts.ledger import (
    GIFT_TRANSITIONS,
    AttemptKind,
    AttemptStatus,
    GiftStatus,
    NewGift,
    PaymentFacts,
)
from giving.contracts.provider import CardBrand, Funding, MethodKind
from giving.contracts.reasons import GiftEventReason
from giving.contracts.settings import STANDARD_CARD_RATE, fee_cover_cents
from giving.core.clock import FakeClock
from giving.core.errors import Conflict, InvalidInput, NotFound
from giving.core.ids import FundId, GiftId, PaymentMethodId, ProviderAccountId, new_uuid
from giving.core.money import Cents
from giving.db.pool import Conn, Pool
from giving.ledger import repository
from tests.conftest import TestDatabase, admin_connect
from tests.fixtures.factories import (
    START_DATE,
    insert_giver,
    insert_payment_method,
    insert_schedule,
)
from tests.integration.ledger.support import (
    ZONE,
    World,
    bank_payment,
    card_payment,
    events_of,
    gift_row,
    make_world,
)

S = GiftStatus
ILLEGAL = [
    (a, b)
    for a, b in itertools.product(GiftStatus, GiftStatus)
    if a is not b and (a, b) not in GIFT_TRANSITIONS
]
LEDGER_SRC = Path(__file__).resolve().parents[3] / "src" / "giving" / "ledger"


@pytest.fixture
def world(app_pool: Pool, clock: FakeClock) -> World:
    return make_world(app_pool, clock)


def gift_in(world: World, conn: Conn, status: GiftStatus) -> GiftId:
    """A new gift moved straight from created to ``status`` (always a legal move)."""
    gift = world.new_gift(conn)
    if status is not S.CREATED:
        world.move(conn, gift.id, status)
    return gift.id


# --- Creating ---------------------------------------------------------------------------------


def test_a_gift_is_created_with_its_first_event(world: World) -> None:
    with world.tx() as conn:
        gift = world.new_gift(conn, 2500)
        assert gift.status is S.CREATED
        assert (gift.amount_cents, gift.fee_cover_cents, gift.total_cents) == (2500, 0, 2500)
        assert (gift.giver_id, gift.fund_id) == (world.giver_id, world.fund_id)
        assert gift.provider_account_id == world.account_id
        assert gift.created_at == world.clock.now()
        assert events_of(conn, gift.id) == [(1, None, "created", "gift_created", None, None)]
        assert world.ledger.get_gift(conn, gift.id) == gift


def test_a_covered_fee_is_stored_with_the_rate_and_the_method(world: World) -> None:
    extra = fee_cover_cents(Cents(1000), STANDARD_CARD_RATE)
    with world.tx() as conn:
        gift = world.new_gift(
            conn,
            1000,
            fee_cover_cents=extra,
            fee_rate=STANDARD_CARD_RATE,
            method_kind=MethodKind.CARD,
        )
        row = gift_row(conn, gift.id)
    assert gift.total_cents == 1000 + extra
    assert gift.method_kind is MethodKind.CARD
    assert (row["fee_rate_pct_bp"], row["fee_rate_fixed_cents"], row["fee_rate_cap_cents"]) == (
        290,
        30,
        None,
    )


def test_a_gift_needs_a_fund_of_this_church_and_an_open_one_unless_scheduled(
    world: World,
) -> None:
    with world.tx() as conn:
        with pytest.raises(NotFound):
            world.ledger.create_gift(
                conn,
                NewGift(world.giver_id, FundId(new_uuid()), world.account_id, Cents(500)),
                at=world.clock.now(),
            )
        world.ledger.archive_fund(conn, world.fund_id, at=world.clock.now())
        with pytest.raises(Conflict, match="archived"):
            world.new_gift(conn)


def test_a_gift_of_an_unknown_giver_or_account_is_not_found(world: World) -> None:
    with world.tx() as conn:
        for kw in ({"giver_id": new_uuid()}, {"provider_account_id": new_uuid()}):
            gift = NewGift(
                **{  # type: ignore[arg-type]
                    "giver_id": world.giver_id,
                    "fund_id": world.fund_id,
                    "provider_account_id": world.account_id,
                    "amount_cents": Cents(500),
                    **kw,
                }
            )
            with pytest.raises(NotFound):
                world.ledger.create_gift(conn, gift, at=world.clock.now())
        assert world.new_gift(conn).status is S.CREATED  # the transaction is still usable


def test_a_schedule_takes_one_gift_per_date_even_on_an_archived_fund(
    world: World, test_db: TestDatabase
) -> None:
    with world.tx() as conn:
        schedule = insert_schedule(
            conn, world.tenant_id, world.giver_id, world.fund_id, world.clock
        )
    # A fund archived with a live schedule (before decision 34, or by hand): the ledger
    # itself now refuses that (test_ledger_funds_and_totals) and so does the database
    # (migration 0006), so a database administrator sets it here with its triggers off.
    with admin_connect(test_db.admin_url) as admin, admin.transaction():
        admin.execute("set local session_replication_role = replica")
        admin.execute("update funds set status = 'archived' where id = %s", (world.fund_id,))
    with world.tx() as conn:
        first = world.new_gift(conn, schedule_id=schedule, due_date=START_DATE)
        assert (first.schedule_id, first.due_date) == (schedule, START_DATE)
        with pytest.raises(Conflict):
            world.new_gift(conn, schedule_id=schedule, due_date=START_DATE)
        assert world.ledger.get_gift(conn, first.id) == first


@pytest.mark.parametrize("amount", [True, -5, 0])
def test_bad_amounts_are_refused(world: World, amount: object) -> None:
    with world.tx() as conn, pytest.raises(InvalidInput):
        world.new_gift(conn, amount)  # type: ignore[arg-type]


def test_naive_times_are_refused(world: World) -> None:
    naive = datetime(2026, 12, 1, 12, 0)  # noqa: DTZ001 - the point of the test
    with world.tx() as conn:
        gift = world.new_gift(conn)
        with pytest.raises(InvalidInput):
            world.ledger.create_gift(
                conn,
                NewGift(world.giver_id, world.fund_id, world.account_id, Cents(500)),
                at=naive,
            )
        with pytest.raises(InvalidInput):
            world.ledger.move_gift(
                conn,
                gift.id,
                S.PENDING,
                reason=GiftEventReason.CHECKOUT_OPENED,
                at=naive,
                zone=ZONE,
            )
        with pytest.raises(InvalidInput):
            world.ledger.move_gift(
                conn,
                gift.id,
                S.SUCCEEDED,
                reason=GiftEventReason.PAYMENT_SUCCEEDED,
                at=world.clock.now(),
                zone=ZONE,
                payment=card_payment(naive),  # naive payment time
            )


# --- Moving: allowed --------------------------------------------------------------------------


def test_each_move_writes_its_event_and_the_gift_always_matches_its_last_event(
    world: World,
) -> None:
    with world.tx() as conn:
        gift = world.new_gift(conn)
        attempt = world.ledger.start_attempt(
            conn, gift.id, kind=AttemptKind.CHECKOUT, at=world.clock.now()
        )
        world.clock.advance(timedelta(minutes=1))
        moved = world.ledger.move_gift(
            conn,
            gift.id,
            S.PENDING,
            reason=GiftEventReason.CHECKOUT_OPENED,
            at=world.clock.now(),
            zone=ZONE,
            attempt_id=attempt.id,
            provider_event_id="evt_FAKE1",
        )
        assert moved.status is S.PENDING
        world.finish(conn, attempt, AttemptStatus.FAILED)
        moved = world.move(conn, gift.id, S.FAILED)
        moved = world.move(conn, gift.id, S.UNKNOWN)
        moved = world.ledger.move_gift(
            conn,
            gift.id,
            S.SUCCEEDED,
            reason=GiftEventReason.RESOLVER_FOUND_PAYMENT,
            at=world.clock.now(),
            zone=ZONE,
            payment=card_payment(world.clock.now()),
        )
        assert events_of(conn, gift.id) == [
            (1, None, "created", "gift_created", None, None),
            (2, "created", "pending", "checkout_opened", attempt.id, "evt_FAKE1"),
            (3, "pending", "failed", "payment_failed", None, None),
            (4, "failed", "unknown", "outcome_unknown", None, None),
            (5, "unknown", "succeeded", "resolver_found_payment", None, None),
        ]
        assert moved == world.ledger.get_gift(conn, gift.id)
    # The database's own check at commit (status = last event) passed: we are here.


def test_moving_to_the_status_it_has_changes_nothing(world: World) -> None:
    with world.tx() as conn:
        gift_id = world.new_gift(conn).id
        paid = card_payment(world.clock.now(), "pi_FAKE_same")
        world.move(conn, gift_id, S.SUCCEEDED, payment=paid)
        before, events = gift_row(conn, gift_id), events_of(conn, gift_id)
        world.clock.advance(timedelta(hours=1))
        again = world.move(conn, gift_id, S.SUCCEEDED, payment=paid)
        assert again.status is S.SUCCEEDED
        again = world.ledger.move_gift(
            conn,
            gift_id,
            S.SUCCEEDED,
            reason=GiftEventReason.PAYMENT_SUCCEEDED,
            at=world.clock.now(),
            zone=ZONE,
        )
        assert again.payment_ref == "pi_FAKE_same"
        assert gift_row(conn, gift_id) == before
        assert events_of(conn, gift_id) == events


@pytest.mark.parametrize("status", [S.SUCCEEDED, S.PROCESSING], ids=lambda s: s.value)
def test_another_payment_is_refused_even_when_the_status_would_not_change(
    world: World, status: GiftStatus
) -> None:
    """Review ledger M1: the early return for "already there" never swallows a different
    payment; the caller records it as unmatched."""
    pay = card_payment if status is S.SUCCEEDED else bank_payment
    with world.tx() as conn:
        gift = world.new_gift(conn)
        world.move(conn, gift.id, status, payment=pay(world.clock.now(), "pi_FAKE_A"))
        before = gift_row(conn, gift.id)
        with pytest.raises(Conflict, match="another payment") as refused:
            world.move(conn, gift.id, status, payment=pay(world.clock.now(), "pi_FAKE_B"))
        assert refused.value.__cause__ is None
        assert gift_row(conn, gift.id) == before
        assert world.ledger.gift_by_payment_ref(conn, "pi_FAKE_B") is None


def test_a_payment_spent_by_a_failed_attempt_gives_way_to_the_retrys(world: World) -> None:
    """A payment counts as the gift's only while it may still take money: once the attempt
    that carried it failed, a retry's payment is the gift's (a pending retry by hosted
    checkout here, so the gift itself is not ``failed`` when the new payment comes)."""
    with world.tx() as conn:
        gift = world.new_gift(conn)
        first = world.ledger.start_attempt(
            conn, gift.id, kind=AttemptKind.CHECKOUT, at=world.clock.now()
        )
        world.move(conn, gift.id, S.PENDING)
        world.finish(conn, first, AttemptStatus.FAILED, payment_ref="pi_FAKE_old")
        world.move(conn, gift.id, S.FAILED, payment=card_payment(world.clock.now(), "pi_FAKE_old"))
        second = world.ledger.start_attempt(
            conn, gift.id, kind=AttemptKind.CHECKOUT, at=world.clock.now()
        )
        world.move(conn, gift.id, S.PENDING)
        assert world.ledger.get_gift(conn, gift.id).payment_ref == "pi_FAKE_old"
        world.finish(conn, second, AttemptStatus.SUCCEEDED, payment_ref="pi_FAKE_new")
        done = world.ledger.move_gift(
            conn,
            gift.id,
            S.SUCCEEDED,
            reason=GiftEventReason.PAYMENT_SUCCEEDED,
            at=world.clock.now(),
            zone=ZONE,
            attempt_id=second.id,
            payment=card_payment(world.clock.now(), "pi_FAKE_new"),
        )
        assert done.payment_ref == "pi_FAKE_new"


def test_a_pending_gifts_live_payment_is_not_replaced(world: World) -> None:
    """A pending gift whose payment's attempt has not ended without money keeps it."""
    with world.tx() as conn:
        gift = world.new_gift(conn)
        world.move(conn, gift.id, S.FAILED, payment=card_payment(world.clock.now(), "pi_FAKE_x"))
        world.move(conn, gift.id, S.PENDING)
        with pytest.raises(Conflict, match="another payment"):
            world.move(conn, gift.id, S.SUCCEEDED, payment=card_payment(world.clock.now(), "pi_y"))


def test_a_card_gift_succeeds_with_how_it_was_paid_dated_in_the_church_zone(
    world: World,
) -> None:
    # 03:00 UTC on 2 December is still 1 December in New York.
    world.clock.set(datetime(2026, 12, 2, 3, 0, tzinfo=UTC))
    with world.tx() as conn:
        gift = world.new_gift(conn)
        pm = insert_payment_method(conn, world.tenant_id, world.giver_id, world.clock)
        payment = PaymentFacts(
            payment_ref="pi_FAKE_card",
            method_kind=MethodKind.CARD,
            payment_created_at=world.clock.now() - timedelta(days=3),
            succeeded_at=world.clock.now(),
            amount_cents=Cents(5000),
            payment_method_id=pm,
            funding=Funding.CREDIT,
            card_brand=CardBrand.AMEX,
        )
        done = world.move(conn, gift.id, S.SUCCEEDED, payment=payment)
        row = gift_row(conn, gift.id)
    assert done.effective_date == date(2026, 12, 1)
    assert (done.payment_ref, done.method_kind, done.payment_method_id) == (
        "pi_FAKE_card",
        MethodKind.CARD,
        pm,
    )
    assert (row["funding"], row["card_brand"]) == ("credit", "amex")
    assert row["succeeded_at"] is not None


def test_a_bank_gift_counts_on_the_day_it_began_and_keeps_no_card_details(world: World) -> None:
    began = datetime(2026, 11, 27, 15, 0, tzinfo=UTC)
    with world.tx() as conn:
        gift = world.new_gift(conn)
        payment = bank_payment(began, "pi_FAKE_bank")
        world.move(conn, gift.id, S.PROCESSING, payment=payment)
        world.clock.advance(timedelta(days=4))
        done = world.move(conn, gift.id, S.SUCCEEDED, payment=payment)
        row = gift_row(conn, gift.id)
    assert done.effective_date == date(2026, 11, 27)
    assert (row["funding"], row["card_brand"]) == (None, None)


def test_a_gift_succeeds_only_with_its_payment(world: World) -> None:
    with world.tx() as conn:
        gift = world.new_gift(conn)
        with pytest.raises(InvalidInput):
            world.ledger.move_gift(
                conn,
                gift.id,
                S.SUCCEEDED,
                reason=GiftEventReason.PAYMENT_SUCCEEDED,
                at=world.clock.now(),
                zone=ZONE,
            )
        for to in (S.UNKNOWN, S.CANCELLED):
            with pytest.raises(InvalidInput):
                world.move(conn, gift.id, to, payment=card_payment(world.clock.now()))
        assert events_of(conn, gift.id)[-1][2] == "created"


def test_a_reason_must_explain_the_move(world: World) -> None:
    with world.tx() as conn:
        gift = world.new_gift(conn)
        with pytest.raises(InvalidInput):
            world.move(conn, gift.id, S.CANCELLED, reason=GiftEventReason.PAYMENT_FAILED)
        with pytest.raises(InvalidInput):
            world.move(conn, gift.id, S.FAILED, reason=GiftEventReason.RESOLVER_NOT_SENT)


def test_an_event_names_only_an_attempt_of_its_own_gift(world: World) -> None:
    with world.tx() as conn:
        other = world.new_gift(conn)
        attempt = world.start(conn, other.id)
        gift = world.new_gift(conn)
        with pytest.raises(NotFound) as refused:
            world.ledger.move_gift(
                conn,
                gift.id,
                S.FAILED,
                reason=GiftEventReason.PAYMENT_FAILED,
                at=world.clock.now(),
                zone=ZONE,
                attempt_id=attempt.id,
            )
        assert refused.value.__cause__ is None  # the ledger's check; the foreign key is second


def test_a_gift_set_up_for_one_method_cannot_be_paid_by_another(world: World) -> None:
    extra = fee_cover_cents(Cents(1000), STANDARD_CARD_RATE)
    with world.tx() as conn:
        gift = world.new_gift(
            conn,
            1000,
            fee_cover_cents=extra,
            fee_rate=STANDARD_CARD_RATE,
            method_kind=MethodKind.CARD,
        )
        with pytest.raises(Conflict, match="another method"):
            world.move(conn, gift.id, S.PROCESSING, payment=bank_payment(world.clock.now()))


def test_a_second_payment_for_a_gift_in_flight_is_refused(world: World) -> None:
    with world.tx() as conn:
        gift = world.new_gift(conn)
        world.move(conn, gift.id, S.PROCESSING, payment=bank_payment(world.clock.now(), "pi_A"))
        with pytest.raises(Conflict, match="another payment"):
            world.move(conn, gift.id, S.SUCCEEDED, payment=bank_payment(world.clock.now(), "pi_B"))
        assert world.ledger.get_gift(conn, gift.id).payment_ref == "pi_A"


def test_a_payment_already_on_another_gift_is_refused(world: World) -> None:
    with world.tx() as conn:
        first = world.new_gift(conn)
        world.move(conn, first.id, S.SUCCEEDED, payment=card_payment(world.clock.now(), "pi_X"))
        second = world.new_gift(conn)
        with pytest.raises(Conflict):
            world.move(
                conn, second.id, S.SUCCEEDED, payment=card_payment(world.clock.now(), "pi_X")
            )
        assert world.ledger.get_gift(conn, second.id).status is S.CREATED
        assert world.ledger.gift_by_payment_ref(conn, "pi_X") == world.ledger.get_gift(
            conn, first.id
        )


def test_the_method_of_a_charge_in_flight_never_changes(world: World) -> None:
    with world.tx() as conn:
        pm_a = insert_payment_method(
            conn, world.tenant_id, world.giver_id, world.clock, kind="bank"
        )
        pm_b = insert_payment_method(
            conn, world.tenant_id, world.giver_id, world.clock, kind="bank"
        )
        gift = world.new_gift(conn, payment_method_id=pm_a)
        paid = PaymentFacts(
            "pi_FAKE_m", MethodKind.BANK, world.clock.now(), world.clock.now(), Cents(5000), pm_a
        )
        world.move(conn, gift.id, S.PROCESSING, payment=paid)
        other = PaymentFacts(
            "pi_FAKE_m", MethodKind.BANK, world.clock.now(), world.clock.now(), Cents(5000), pm_b
        )
        with pytest.raises(Conflict, match="in flight"):
            world.move(conn, gift.id, S.SUCCEEDED, payment=other)
        assert world.move(conn, gift.id, S.SUCCEEDED, payment=paid).payment_method_id == pm_a


def test_a_method_learned_while_in_flight_is_left_for_the_database_rule(world: World) -> None:
    with world.tx() as conn:
        pm = insert_payment_method(conn, world.tenant_id, world.giver_id, world.clock)
        gift = world.new_gift(conn)
        world.move(conn, gift.id, S.UNKNOWN)
        paid = PaymentFacts(
            "pi_FAKE_n",
            MethodKind.CARD,
            world.clock.now(),
            world.clock.now(),
            Cents(5000),
            PaymentMethodId(pm),
        )
        done = world.ledger.move_gift(
            conn,
            gift.id,
            S.SUCCEEDED,
            reason=GiftEventReason.RESOLVER_FOUND_PAYMENT,
            at=world.clock.now(),
            zone=ZONE,
            payment=paid,
        )
        assert done.payment_method_id is None
        assert done.payment_ref == "pi_FAKE_n"


def test_a_retry_after_failure_records_the_new_payment(world: World) -> None:
    with world.tx() as conn:
        gift = world.new_gift(conn)
        world.move(conn, gift.id, S.FAILED, payment=card_payment(world.clock.now(), "pi_old"))
        done = world.move(
            conn, gift.id, S.SUCCEEDED, payment=card_payment(world.clock.now(), "pi_new")
        )
        assert done.payment_ref == "pi_new"


# --- Moving: refused, by the code and by the database ----------------------------------------


@pytest.mark.parametrize(("current", "to"), ILLEGAL, ids=lambda s: s.value)
def test_every_illegal_move_is_refused_by_the_ledger_before_the_database(
    world: World, current: GiftStatus, to: GiftStatus
) -> None:
    with world.tx() as conn:
        gift_id = gift_in(world, conn, current)
        before, events = gift_row(conn, gift_id), events_of(conn, gift_id)
        # No reason explains a move back to created, so that is refused even earlier.
        expected = InvalidInput if to is S.CREATED else Conflict
        with pytest.raises(expected) as refused:
            world.ledger.move_gift(
                conn,
                gift_id,
                to,
                reason=GiftEventReason.PERSON_DECIDED
                if to is S.SUCCEEDED and current is S.UNKNOWN
                else _reason_for(to),
                at=world.clock.now(),
                zone=ZONE,
                payment=card_payment(world.clock.now()) if to is S.SUCCEEDED else None,
            )
        assert refused.value.__cause__ is None  # the code said no; the database was not asked
        if expected is Conflict:
            assert f"from {current.value} to {to.value}" in str(refused.value)
        assert gift_row(conn, gift_id) == before
        assert events_of(conn, gift_id) == events


def _reason_for(to: GiftStatus) -> GiftEventReason:
    from tests.integration.ledger.support import REASON_FOR

    return REASON_FOR[to] if to is not S.CREATED else GiftEventReason.PERSON_DECIDED


@pytest.mark.parametrize(("current", "to"), ILLEGAL, ids=lambda s: s.value)
def test_every_illegal_move_is_refused_by_the_database_too(
    world: World, current: GiftStatus, to: GiftStatus
) -> None:
    with world.tx() as conn:
        gift_id = gift_in(world, conn, current)
    for statement, args in (
        ("update gifts set status = %s where id = %s", (to.value, gift_id)),
        (
            "insert into gift_events (tenant_id, gift_id, from_status, to_status, occurred_at,"
            " reason_code) values (%s, %s, %s, %s, %s, 'person_decided')",
            (world.tenant_id, gift_id, current.value, to.value, world.clock.now()),
        ),
    ):
        refused = f"cannot move from {current.value} to {to.value}"
        with world.tx() as conn, pytest.raises(errors.RaiseException, match=refused):
            conn.execute(statement, args)


def test_only_move_gift_changes_a_gifts_status() -> None:
    """The ledger has one statement that sets a gift's status, used by one function, and
    events are written only by create_gift and move_gift."""
    statements = {
        name: value
        for name, value in vars(repository).items()
        if isinstance(value, str) and name.isupper()
    }
    setting_status = [
        name
        for name, value in statements.items()
        if re.match(r"update gifts set", value)
        and re.search(r"\bstatus\s*=", value.split(" where ")[0])
    ]
    api = (LEDGER_SRC / "api.py").read_text(encoding="utf-8")
    assert setting_status == ["MOVE_GIFT"]
    assert re.findall(r"def (\w+)\((?:(?!\n    def ).)*sql\.MOVE_GIFT", api, re.S) == ["_move"]
    users = re.findall(r"def (\w+)\((?:(?!\n    def ).)*sql\.INSERT_EVENT", api, re.S)
    assert sorted(users) == ["_move", "create_gift"]
    # Only the two public ways to move a gift reach _move.
    movers = re.findall(r"def (\w+)\((?:(?!\n    def ).)*self\._move\(", api, re.S)
    assert sorted(movers) == ["move_gift", "settle_unknown"]
    # Every statement lives in the repository module (decision D4), so the scan above sees
    # them all.
    assert not re.search(r'"\s*(insert into|update \w+ set|delete from|select )', api)


# --- Looking gifts up -------------------------------------------------------------------------


def test_gifts_are_found_by_id_payment_and_checkout_or_not_at_all(world: World) -> None:
    with world.tx() as conn:
        gift = world.new_gift(conn)
        with pytest.raises(NotFound):
            world.ledger.get_gift(conn, GiftId(new_uuid()))
        assert world.ledger.gift_by_payment_ref(conn, "pi_none") is None
        assert world.ledger.gift_by_checkout_ref(conn, "cs_none") is None
        world.ledger.set_checkout_ref(conn, gift.id, "cs_FAKE_1", at=world.clock.now())
        assert world.ledger.gift_by_checkout_ref(conn, "cs_FAKE_1") == world.ledger.get_gift(
            conn, gift.id
        )


def attempt_checkout_ref(conn: Conn, attempt_id: object) -> object:
    row = conn.execute(
        "select checkout_ref from gift_attempts where id = %s", (attempt_id,)
    ).fetchone()
    assert row is not None
    return row[0]


def test_a_checkout_names_the_gift_and_its_open_checkout_attempt(world: World) -> None:
    with world.tx() as conn:
        gift = world.new_gift(conn)
        attempt = world.ledger.start_attempt(
            conn, gift.id, kind=AttemptKind.CHECKOUT, at=world.clock.now()
        )
        world.clock.advance(timedelta(minutes=1))
        world.ledger.set_checkout_ref(conn, gift.id, "cs_FAKE_2", at=world.clock.now())
        named = gift_row(conn, gift.id)
        world.clock.advance(timedelta(minutes=1))
        world.ledger.set_checkout_ref(conn, gift.id, "cs_FAKE_2", at=world.clock.now())  # again
        assert attempt_checkout_ref(conn, attempt.id) == "cs_FAKE_2"
        after = gift_row(conn, gift.id)
        assert after["checkout_ref"] == "cs_FAKE_2"
        assert after == named  # naming the same page again changes nothing
        assert world.ledger.get_attempt(conn, attempt.id).checkout_ref == "cs_FAKE_2"
        other = world.new_gift(conn)
        with pytest.raises(Conflict):
            world.ledger.set_checkout_ref(conn, other.id, "cs_FAKE_2", at=world.clock.now())
        done = gift_in(world, conn, S.CANCELLED)
        with pytest.raises(Conflict, match="final"):
            world.ledger.set_checkout_ref(conn, done, "cs_FAKE_3", at=world.clock.now())
        with pytest.raises(NotFound):
            world.ledger.set_checkout_ref(
                conn, GiftId(new_uuid()), "cs_FAKE_4", at=world.clock.now()
            )
        with pytest.raises(InvalidInput):
            world.ledger.set_checkout_ref(
                conn,
                other.id,
                "cs_FAKE_5",
                at=datetime(2026, 12, 1),  # noqa: DTZ001
            )


def test_naming_a_page_stamps_the_gifts_time(world: World) -> None:
    """Contract-gaps 63: ``at`` is written to ``updated_at``."""
    with world.tx() as conn:
        gift = world.new_gift(conn)
        later = world.clock.advance(timedelta(minutes=7))
        world.ledger.set_checkout_ref(conn, gift.id, "cs_FAKE_t", at=later)
        row = conn.execute("select updated_at from gifts where id = %s", (gift.id,)).fetchone()
        assert row is not None
        assert row[0] == later


def test_a_succeeded_gift_named_again_with_its_own_page_changes_nothing(world: World) -> None:
    with world.tx() as conn:
        gift = world.new_gift(conn)
        world.ledger.set_checkout_ref(conn, gift.id, "cs_FAKE_s", at=world.clock.now())
        world.move(conn, gift.id, S.SUCCEEDED)
        before = gift_row(conn, gift.id)
        world.ledger.set_checkout_ref(conn, gift.id, "cs_FAKE_s", at=world.clock.now())
        assert gift_row(conn, gift.id) == before


def test_a_second_page_never_replaces_a_live_one(world: World) -> None:
    """Review ledger M4: two tabs. The first page stays the gift's, so a payment on it is
    still found by its checkout reference."""
    with world.tx() as conn:
        gift = world.new_gift(conn)
        attempt = world.ledger.start_attempt(
            conn, gift.id, kind=AttemptKind.CHECKOUT, at=world.clock.now()
        )
        world.ledger.set_checkout_ref(conn, gift.id, "cs_FAKE_tab1", at=world.clock.now())
        before = gift_row(conn, gift.id)
        with pytest.raises(Conflict, match="another checkout page") as refused:
            world.ledger.set_checkout_ref(conn, gift.id, "cs_FAKE_tab2", at=world.clock.now())
        assert refused.value.__cause__ is None
        assert gift_row(conn, gift.id) == before
        assert attempt_checkout_ref(conn, attempt.id) == "cs_FAKE_tab1"
        assert world.ledger.gift_by_checkout_ref(conn, "cs_FAKE_tab1") is not None


def test_a_page_named_on_the_gift_before_its_attempt_is_given_to_the_attempt(
    world: World,
) -> None:
    """The attempt's ``checkout_ref`` setter (contract-gaps 69) also fills an attempt
    started after the gift was named."""
    with world.tx() as conn:
        gift = world.new_gift(conn)
        world.ledger.set_checkout_ref(conn, gift.id, "cs_FAKE_early", at=world.clock.now())
        attempt = world.ledger.start_attempt(
            conn, gift.id, kind=AttemptKind.CHECKOUT, at=world.clock.now()
        )
        world.ledger.set_checkout_ref(conn, gift.id, "cs_FAKE_early", at=world.clock.now())
        assert attempt_checkout_ref(conn, attempt.id) == "cs_FAKE_early"


def test_only_a_failed_gift_has_a_next_try_and_moving_on_clears_it(world: World) -> None:
    with world.tx() as conn:
        gift = world.new_gift(conn)
        with pytest.raises(Conflict):
            world.ledger.set_next_attempt(conn, gift.id, date(2026, 12, 4), at=world.clock.now())
        world.ledger.set_next_attempt(conn, gift.id, None, at=world.clock.now())
        world.move(conn, gift.id, S.FAILED)
        later = world.clock.advance(timedelta(minutes=3))
        world.ledger.set_next_attempt(conn, gift.id, date(2026, 12, 4), at=later)
        assert world.ledger.get_gift(conn, gift.id).next_attempt_on == date(2026, 12, 4)
        row = conn.execute("select updated_at from gifts where id = %s", (gift.id,)).fetchone()
        assert row is not None
        assert row[0] == later
        with pytest.raises(InvalidInput):
            world.ledger.set_next_attempt(
                conn,
                gift.id,
                None,
                at=datetime(2026, 12, 1),  # noqa: DTZ001
            )
        assert world.move(conn, gift.id, S.SUCCEEDED).next_attempt_on is None


def test_a_givers_gifts_come_page_by_page_newest_first(app_pool: Pool, world: World) -> None:
    made: list[GiftId] = []
    with world.tx() as conn:
        someone_else = insert_giver(conn, world.tenant_id, world.clock)
        world.ledger.create_gift(
            conn,
            NewGift(someone_else, world.fund_id, world.account_id, Cents(700)),
            at=world.clock.now(),
        )
        for _ in range(5):
            world.clock.advance(timedelta(minutes=1))
            made.append(world.new_gift(conn).id)
        made.append(world.new_gift(conn).id)  # same time as the last: the id breaks the tie
    seen: list[GiftId] = []
    cursor = None
    pages = 0
    while True:
        with world.tx() as conn:
            page = world.ledger.gifts_for_giver(conn, world.giver_id, PageRequest(cursor, 2))
        seen.extend(g.id for g in page.items)
        pages += 1
        cursor = page.next_cursor
        if cursor is None:
            break
    assert pages == 3
    assert sorted(seen) == sorted(made)
    with world.tx() as conn:
        rows = conn.execute(
            "select id from gifts where giver_id = %s order by created_at desc, id desc",
            (world.giver_id,),
        ).fetchall()
    assert seen == [r[0] for r in rows]


def test_an_account_of_another_church_cannot_take_the_gift(
    app_pool: Pool, clock: FakeClock, world: World
) -> None:
    other = make_world(app_pool, clock)
    with world.tx() as conn, pytest.raises(NotFound):
        world.ledger.create_gift(
            conn,
            NewGift(world.giver_id, world.fund_id, ProviderAccountId(other.account_id), Cents(500)),
            at=world.clock.now(),
        )
