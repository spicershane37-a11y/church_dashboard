# SPDX-License-Identifier: AGPL-3.0-or-later
"""Corrections learned from the processor never edit the gift (decision D20), and payments
that can be no gift's are recorded and decided once."""

from __future__ import annotations

import contextlib
from datetime import UTC, date, datetime, timedelta

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from psycopg import errors

from giving.contracts.ledger import ADJUSTMENT_SIGN, AdjustmentKind, GiftStatus
from giving.contracts.reasons import UnmatchedReason, UnmatchedResolution
from giving.core.clock import FakeClock
from giving.core.errors import Conflict, InvalidInput, NotFound
from giving.core.ids import GiftId, ProviderAccountId, UnmatchedPaymentId, UserId, new_uuid
from giving.core.money import Cents, SignedCents
from giving.db.pool import Conn, Pool
from giving.ledger import repository as sql
from tests.conftest import EPOCH
from tests.fixtures.factories import insert_user
from tests.integration.ledger.support import (
    ZONE,
    World,
    card_payment,
    gift_row,
    make_world,
    two_at_once,
)

K = AdjustmentKind


@pytest.fixture
def world(app_pool: Pool, clock: FakeClock) -> World:
    return make_world(app_pool, clock)


def succeeded_gift(world: World, conn: Conn, amount: int = 5000) -> GiftId:
    gift = world.new_gift(conn, amount)
    world.move(conn, gift.id, GiftStatus.SUCCEEDED)
    return gift.id


def adjust(
    world: World,
    conn: Conn,
    gift_id: GiftId,
    kind: AdjustmentKind,
    amount: int,
    ref: str,
    occurred_at: datetime | None = None,
) -> object:
    return world.ledger.record_adjustment(
        conn,
        gift_id,
        kind=kind,
        amount_cents=SignedCents(amount),
        processor_ref=ref,
        occurred_at=occurred_at or world.clock.now(),
        zone=ZONE,
        at=world.clock.now(),
    )


def test_a_refund_is_recorded_on_its_own_date_and_the_gift_is_untouched(world: World) -> None:
    with world.tx() as conn:
        gift_id = succeeded_gift(world, conn)
        before = gift_row(conn, gift_id)
        world.clock.advance(timedelta(days=10))
        # 02:00 UTC on 12 December is still 11 December in New York.
        occurred = datetime(2026, 12, 12, 2, 0, tzinfo=UTC)
        made = adjust(world, conn, gift_id, K.REFUND, -1500, "re_FAKE_1", occurred)
        assert made is not None
        row = conn.execute(
            "select kind, amount_cents, effective_date, occurred_at, recorded_at"
            " from adjustments where id = %s",
            (made,),
        ).fetchone()
        assert row == ("refund", -1500, date(2026, 12, 11), occurred, world.clock.now())
        assert gift_row(conn, gift_id) == before


def test_a_repeated_correction_is_recorded_once_and_a_different_one_is_refused(
    world: World,
) -> None:
    with world.tx() as conn:
        gift_id = succeeded_gift(world, conn)
        other = succeeded_gift(world, conn)
        assert adjust(world, conn, gift_id, K.DISPUTE, -5000, "du_FAKE_1") is not None
        assert adjust(world, conn, gift_id, K.DISPUTE, -5000, "du_FAKE_1") is None
        with pytest.raises(Conflict, match="differently"):
            adjust(world, conn, gift_id, K.DISPUTE, -4000, "du_FAKE_1")
        with pytest.raises(Conflict, match="differently"):
            adjust(world, conn, other, K.DISPUTE, -5000, "du_FAKE_1")
        # The dispute's reversal shares the dispute id and is a second row.
        assert adjust(world, conn, gift_id, K.DISPUTE_REVERSAL, 5000, "du_FAKE_1") is not None
        count = conn.execute("select count(*) from adjustments where gift_id = %s", (gift_id,))
        assert count.fetchone() == (2,)


@pytest.mark.parametrize("kind", list(AdjustmentKind), ids=lambda k: k.value)
def test_each_kind_has_its_sign_and_is_never_zero(world: World, kind: AdjustmentKind) -> None:
    sign = ADJUSTMENT_SIGN[kind]
    with world.tx() as conn:
        gift_id = succeeded_gift(world, conn)
        for wrong in (0, -sign * 100):
            with pytest.raises(InvalidInput) as refused:
                adjust(world, conn, gift_id, kind, wrong, f"x_FAKE_{kind.value}")
            assert refused.value.__cause__ is None  # the ledger's check, not the database's
        assert adjust(world, conn, gift_id, kind, sign * 100, f"x_FAKE_{kind.value}")


@pytest.mark.parametrize("amount", [True, "100"])
def test_an_amount_that_is_not_whole_cents_is_refused(world: World, amount: object) -> None:
    with world.tx() as conn:
        gift_id = succeeded_gift(world, conn)
        with pytest.raises(InvalidInput):
            adjust(world, conn, gift_id, K.REFUND, amount, "re_FAKE_t")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "status", [s for s in GiftStatus if s is not GiftStatus.SUCCEEDED], ids=lambda s: s.value
)
def test_only_a_succeeded_gift_is_corrected(world: World, status: GiftStatus) -> None:
    with world.tx() as conn:
        gift = world.new_gift(conn)
        if status is not GiftStatus.CREATED:
            world.move(conn, gift.id, status)
        with pytest.raises(Conflict, match="only a succeeded") as refused:
            adjust(world, conn, gift.id, K.REFUND, -100, "re_FAKE_s")
        assert refused.value.__cause__ is None


def test_a_correction_is_never_larger_than_the_gift(world: World) -> None:
    with world.tx() as conn:
        gift_id = succeeded_gift(world, conn, 5000)
        with pytest.raises(Conflict, match="larger") as refused:
            adjust(world, conn, gift_id, K.RETURN, -5001, "pi_FAKE_r")
        assert refused.value.__cause__ is None
        assert adjust(world, conn, gift_id, K.RETURN, -5000, "pi_FAKE_r") is not None
        with pytest.raises(NotFound):
            adjust(world, conn, GiftId(new_uuid()), K.REFUND, -1, "re_FAKE_n")
        with pytest.raises(InvalidInput):
            world.ledger.record_adjustment(
                conn,
                gift_id,
                kind=K.REFUND,
                amount_cents=SignedCents(-1),
                processor_ref="re_FAKE_z",
                occurred_at=world.clock.now(),
                zone=ZONE,
                at=world.clock.now().replace(tzinfo=None),
            )


def test_an_adjustment_cannot_be_changed_or_removed(world: World) -> None:
    with world.tx() as conn:
        gift_id = succeeded_gift(world, conn)
        made = adjust(world, conn, gift_id, K.REFUND, -100, "re_FAKE_c")
    for statement in (
        "update adjustments set amount_cents = -1 where id = %s",
        "delete from adjustments where id = %s",
    ):
        with world.tx() as conn, pytest.raises(errors.Error):
            conn.execute(statement, (made,))


@pytest.fixture(scope="module")
def module_world(app_pool: Pool) -> World:
    return make_world(app_pool, FakeClock(EPOCH))


@settings(suppress_health_check=[HealthCheck.too_slow], deadline=None, max_examples=40)
@given(
    corrections=st.lists(
        st.tuples(st.sampled_from(list(AdjustmentKind)), st.integers(1, 6000), st.integers(0, 3)),
        max_size=8,
    )
)
def test_no_sequence_of_corrections_changes_the_gift(
    module_world: World, corrections: list[tuple[AdjustmentKind, int, int]]
) -> None:
    world = module_world
    with world.tx() as conn, conn.transaction(force_rollback=True):
        gift_id = succeeded_gift(world, conn, 5000)
        before = gift_row(conn, gift_id)
        for n, (kind, size, ref) in enumerate(corrections):
            # Some are refused (larger than the gift, or a reference reused differently).
            with contextlib.suppress(Conflict, InvalidInput):
                adjust(world, conn, gift_id, kind, ADJUSTMENT_SIGN[kind] * size, f"x_FAKE_{ref}")
            assert gift_row(conn, gift_id) == before, n


# --- Unmatched payments -----------------------------------------------------------------------


def unmatched(
    world: World,
    conn: Conn,
    ref: str,
    gift: GiftId | None = None,
    reason: UnmatchedReason = UnmatchedReason.DUPLICATE_PAYMENT,
) -> UnmatchedPaymentId | None:
    return world.ledger.record_unmatched_payment(
        conn,
        provider_account_id=world.account_id,
        payment_ref=ref,
        amount_cents=Cents(5000),
        claimed_gift_id=gift,
        reason=reason,
        at=world.clock.now(),
    )


def test_an_unmatched_payment_is_recorded_once_and_decided_once(world: World) -> None:
    with world.tx() as conn:
        gift_id = succeeded_gift(world, conn)
        officer = insert_user(conn, world.tenant_id, world.clock)
        first = unmatched(world, conn, "pi_FAKE_twice", gift_id)
        assert first is not None
        row = conn.execute(
            "select id from unmatched_payments where payment_ref = 'pi_FAKE_twice'"
        ).fetchone()
        assert row == (first,)  # the id the alert names (contract-gaps 17)
        assert unmatched(world, conn, "pi_FAKE_twice", gift_id) is None
        world.clock.advance(timedelta(days=1))
        world.ledger.resolve_unmatched_payment(
            conn,
            "pi_FAKE_twice",
            resolution=UnmatchedResolution.REFUNDED_BY_CHURCH,
            by=officer,
            at=world.clock.now(),
        )
        row = conn.execute(
            "select status, resolution_code, resolved_by, resolved_at, claimed_gift_id"
            " from unmatched_payments where payment_ref = 'pi_FAKE_twice'"
        ).fetchone()
        assert row == ("resolved", "refunded_by_church", officer, world.clock.now(), gift_id)
        with pytest.raises(Conflict, match="already been decided"):
            world.ledger.resolve_unmatched_payment(
                conn,
                "pi_FAKE_twice",
                resolution=UnmatchedResolution.NOT_A_GIFT,
                by=officer,
                at=world.clock.now(),
            )


def test_bad_unmatched_payments_and_decisions_are_refused(world: World) -> None:
    with world.tx() as conn:
        officer = insert_user(conn, world.tenant_id, world.clock)
        with pytest.raises(InvalidInput):
            world.ledger.record_unmatched_payment(
                conn,
                provider_account_id=world.account_id,
                payment_ref="pi_FAKE_zero",
                amount_cents=Cents(0),
                claimed_gift_id=None,
                reason=UnmatchedReason.UNKNOWN_REFERENCE,
                at=world.clock.now(),
            )
        with pytest.raises(NotFound):
            unmatched(world, conn, "pi_FAKE_nogift", GiftId(new_uuid()))
        with pytest.raises(NotFound):
            world.ledger.record_unmatched_payment(
                conn,
                provider_account_id=ProviderAccountId(new_uuid()),
                payment_ref="pi_FAKE_noacct",
                amount_cents=Cents(5),
                claimed_gift_id=None,
                reason=UnmatchedReason.UNKNOWN_REFERENCE,
                at=world.clock.now(),
            )
        assert unmatched(world, conn, "pi_FAKE_open") is not None
        resolve = world.ledger.resolve_unmatched_payment
        with pytest.raises(NotFound):
            resolve(
                conn,
                "pi_FAKE_none",
                resolution=UnmatchedResolution.NOT_A_GIFT,
                by=officer,
                at=world.clock.now(),
            )
        with pytest.raises(NotFound):
            resolve(
                conn,
                "pi_FAKE_open",
                resolution=UnmatchedResolution.NOT_A_GIFT,
                by=UserId(new_uuid()),
                at=world.clock.now(),
            )
        with pytest.raises(InvalidInput):
            resolve(
                conn,
                "pi_FAKE_open",
                resolution=UnmatchedResolution.NOT_A_GIFT,
                by=officer,
                at=world.clock.now() - timedelta(days=1),
            )
        resolve(
            conn,
            "pi_FAKE_open",
            resolution=UnmatchedResolution.NOT_A_GIFT,
            by=officer,
            at=world.clock.now(),
        )


@pytest.mark.parametrize("reason", list(UnmatchedReason), ids=lambda r: r.value)
def test_every_reason_for_an_unmatched_payment_is_recorded(
    world: World, reason: UnmatchedReason
) -> None:
    """Contract-gaps 18 and decision 5: ``gift_cancelled`` and ``method_kind_differs`` are
    reasons the database takes, like the others."""
    with world.tx() as conn:
        gift_id = succeeded_gift(world, conn)
        made = unmatched(world, conn, f"pi_FAKE_{reason.value}", gift_id, reason)
        assert made is not None
        row = conn.execute(
            "select reason_code from unmatched_payments where id = %s", (made,)
        ).fetchone()
        assert row == (reason.value,)


def test_a_second_decision_is_refused_by_the_database_as_a_conflict(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Contract-gaps 65: with the ledger's own check bypassed, the database's guard still
    refuses a second decision, and the refusal reaches the caller as ``Conflict``."""
    with world.tx() as conn:
        officer = insert_user(conn, world.tenant_id, world.clock)
        assert unmatched(world, conn, "pi_FAKE_db") is not None
        decide = world.ledger.resolve_unmatched_payment
        decide(
            conn,
            "pi_FAKE_db",
            resolution=UnmatchedResolution.NOT_A_GIFT,
            by=officer,
            at=world.clock.now(),
        )
        monkeypatch.setattr(
            sql,
            "UNMATCHED_FOR_UPDATE",
            "select 'open' from unmatched_payments where payment_ref = %s for update",
        )
        with pytest.raises(Conflict, match="the database refused") as refused:
            decide(
                conn,
                "pi_FAKE_db",
                resolution=UnmatchedResolution.REFUNDED_BY_CHURCH,
                by=officer,
                at=world.clock.now(),
            )
        assert isinstance(refused.value.__cause__, errors.RaiseException)
        row = conn.execute(
            "select resolution_code from unmatched_payments where payment_ref = 'pi_FAKE_db'"
        ).fetchone()
        assert row == ("not_a_gift",)


# --- Corrections over the whole gift (review ledger M5, M6) -----------------------------------


def test_corrections_never_take_back_more_than_the_gift(world: World) -> None:
    """Review ledger M6: three full refunds of one gift were all accepted."""
    with world.tx() as conn:
        gift_id = succeeded_gift(world, conn, 5000)
        assert adjust(world, conn, gift_id, K.REFUND, -3000, "re_FAKE_m1") is not None
        with pytest.raises(Conflict, match="more than the gift") as refused:
            adjust(world, conn, gift_id, K.DISPUTE, -2001, "du_FAKE_m2")
        assert refused.value.__cause__ is None
        assert adjust(world, conn, gift_id, K.DISPUTE, -2000, "du_FAKE_m2") is not None
        with pytest.raises(Conflict, match="more than the gift"):
            adjust(world, conn, gift_id, K.RETURN, -1, "pi_FAKE_m3")
        # A reversal gives room back.
        assert adjust(world, conn, gift_id, K.REFUND_REVERSAL, 3000, "re_FAKE_m1") is not None
        assert adjust(world, conn, gift_id, K.REFUND, -3000, "re_FAKE_m4") is not None
        total = conn.execute(
            "select sum(amount_cents) from adjustments where gift_id = %s", (gift_id,)
        ).fetchone()
        assert total == (-5000,)
        # A repeat of a correction already recorded is still just a repeat.
        assert adjust(world, conn, gift_id, K.REFUND, -3000, "re_FAKE_m4") is None


def test_two_corrections_at_once_never_pass_the_gift_together(world: World) -> None:
    """The gift's row lock makes the second correction see the first (review ledger M6)."""
    with world.tx() as conn:
        gift_id = succeeded_gift(world, conn, 5000)
    first, second = two_at_once(
        world,
        lambda conn: adjust(world, conn, gift_id, K.REFUND, -3000, "re_FAKE_c1"),
        lambda conn: adjust(world, conn, gift_id, K.DISPUTE, -3000, "du_FAKE_c2"),
    )
    assert first is not None
    assert isinstance(second, Conflict)
    with world.tx() as conn:
        listed = world.ledger.list_adjustments(conn, gift_id=gift_id)
    assert [a.amount_cents for a in listed] == [-3000]


def test_the_same_reference_for_another_gift_at_once_is_a_conflict(world: World) -> None:
    """Review ledger M5: two workers record one reference for two gifts with different
    amounts; the loser's insert finds the row, reads it again and refuses."""
    with world.tx() as conn:
        one, other = succeeded_gift(world, conn), succeeded_gift(world, conn)
    first, second = two_at_once(
        world,
        lambda conn: adjust(world, conn, one, K.REFUND, -100, "re_FAKE_race"),
        lambda conn: adjust(world, conn, other, K.REFUND, -4000, "re_FAKE_race"),
    )
    assert first is not None
    assert isinstance(second, Conflict)
    assert "differently" in str(second)


def test_the_same_correction_at_once_is_a_repeat(world: World) -> None:
    with world.tx() as conn:
        gift_id = succeeded_gift(world, conn)
    first, second = two_at_once(
        world,
        lambda conn: adjust(world, conn, gift_id, K.REFUND, -100, "re_FAKE_same"),
        lambda conn: adjust(world, conn, gift_id, K.REFUND, -100, "re_FAKE_same"),
    )
    assert first is not None
    assert second is None


def test_corrections_are_listed_by_gift_or_by_payment(world: World) -> None:
    with world.tx() as conn:
        gift = world.new_gift(conn)
        world.move(conn, gift.id, GiftStatus.SUCCEEDED, payment=card_payment(EPOCH, "pi_FAKE_l"))
        other = succeeded_gift(world, conn)
        adjust(world, conn, other, K.REFUND, -10, "re_FAKE_l0")
        world.clock.advance(timedelta(minutes=1))
        a = adjust(world, conn, gift.id, K.DISPUTE, -1000, "du_FAKE_l1")
        world.clock.advance(timedelta(minutes=1))
        b = adjust(world, conn, gift.id, K.DISPUTE_REVERSAL, 1000, "du_FAKE_l1")
        by_gift = world.ledger.list_adjustments(conn, gift_id=gift.id)
        assert [x.id for x in by_gift] == [a, b]
        assert world.ledger.list_adjustments(conn, payment_ref="pi_FAKE_l") == by_gift
        first = by_gift[0]
        assert (first.gift_id, first.kind, first.amount_cents, first.processor_ref) == (
            gift.id,
            K.DISPUTE,
            -1000,
            "du_FAKE_l1",
        )
        assert first.recorded_at == world.clock.now() - timedelta(minutes=1)
        assert first.effective_date == date(2026, 12, 1)
        assert world.ledger.list_adjustments(conn, payment_ref="pi_FAKE_none") == []
        with pytest.raises(InvalidInput):
            world.ledger.list_adjustments(conn)
        with pytest.raises(InvalidInput):
            world.ledger.list_adjustments(conn, payment_ref="pi_FAKE_l", gift_id=gift.id)
