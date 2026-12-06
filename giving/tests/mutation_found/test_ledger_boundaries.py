# SPDX-License-Identifier: AGPL-3.0-or-later
"""R1 mutation review, ledger (docs/build-notes/hardening/R1-mutation.md).

Each test fails on a mutant that every earlier test let live: boundaries that were never
tried (the smallest year, name, payment and statement line; a revocation at the very moment
of the permission), naive times the ledger must refuse before they reach the database, and a
gift dated 1 January of the next year that must stay off this year's statement."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, tzinfo

import pytest

from giving.contracts.ledger import (
    AdjustmentKind,
    AttemptKind,
    AttemptOutcome,
    AttemptStatus,
    AuthorizationKind,
    GiftStatus,
    NewGift,
)
from giving.contracts.reasons import GiftEventReason, RevocationReason, UnmatchedReason
from giving.core.clock import FakeClock
from giving.core.errors import InvalidInput
from giving.core.money import Cents, SignedCents
from giving.db.pool import Conn, Pool
from giving.ledger._db import require_aware
from tests.fixtures.factories import insert_schedule
from tests.integration.ledger.support import ZONE, FakeVault, World, card_payment, make_world

NAIVE = datetime(2026, 12, 1, 12, 0)  # noqa: DTZ001 - no zone on purpose: refused


class _NoOffset(tzinfo):
    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        return None

    def dst(self, dt: datetime | None) -> timedelta | None:
        return None

    def tzname(self, dt: datetime | None) -> str | None:
        return "FAKE"


@pytest.fixture
def world(app_pool: Pool, clock: FakeClock) -> World:
    return make_world(app_pool, clock)


def _succeeded(world: World, conn: Conn, amount: int, when: datetime) -> NewGift:
    gift = world.ledger.create_gift(
        conn, NewGift(world.giver_id, world.fund_id, world.account_id, Cents(amount)), at=when
    )
    world.ledger.move_gift(
        conn,
        gift.id,
        GiftStatus.SUCCEEDED,
        reason=GiftEventReason.PAYMENT_SUCCEEDED,
        at=when,
        zone=ZONE,
        payment=card_payment(when, amount=amount),
    )
    return gift  # type: ignore[return-value]


def test_require_aware_refuses_a_zone_without_an_offset() -> None:
    # mutant ledger/_db.py:53 "or -> and"
    with pytest.raises(InvalidInput):
        require_aware(datetime(2026, 12, 1, tzinfo=_NoOffset()), "at")
    with pytest.raises(InvalidInput):
        require_aware(NAIVE, "at")


def test_year_one_is_a_year(world: World) -> None:
    # mutant ledger/api.py:101 "1 <= year" -> "1 < year"
    with world.tx() as conn:
        assert world.ledger.statement_lines(conn, world.giver_id, 1) == []


def test_a_one_character_fund_name_is_allowed(world: World) -> None:
    # mutant ledger/api.py:126 "1 <= len(name)" -> "1 < len(name)"
    with world.tx() as conn:
        fund = world.ledger.create_fund(conn, name="Z", description=None, at=world.clock.now())
        assert fund is not None


def test_attempts_refuse_naive_times(world: World) -> None:
    # mutants ledger/api.py:395 and :437 (require_aware deleted in start_attempt and
    # finish_attempt): a naive time would be read in the database server's zone.
    with world.tx() as conn:
        gift = world.new_gift(conn)
        with pytest.raises(InvalidInput, match="timezone-aware"):
            world.ledger.start_attempt(conn, gift.id, kind=AttemptKind.SAVED_CHARGE, at=NAIVE)
        attempt = world.start(conn, gift.id)
        with pytest.raises(InvalidInput, match="timezone-aware"):
            world.ledger.finish_attempt(
                conn, attempt.id, AttemptOutcome(status=AttemptStatus.NOT_SENT), at=NAIVE
            )


def _authorization(world: World, conn: Conn) -> object:
    schedule = insert_schedule(conn, world.tenant_id, world.giver_id, world.fund_id, world.clock)
    return world.ledger.record_authorization(
        conn,
        world.giver_id,
        kind=AuthorizationKind.RECURRING_CARD,
        wording_version="draft-1",
        text="DRAFT. Test wording for Test Church 001.",
        schedule_id=schedule,
        payment_method_id=None,
        accepted_at=world.clock.now(),
        vault=FakeVault(),
    )


def test_a_revocation_refuses_a_naive_time(world: World) -> None:
    # mutant ledger/api.py:725 (require_aware deleted in revoke_authorization)
    with world.tx() as conn:
        made = _authorization(world, conn)
        with pytest.raises(InvalidInput, match="timezone-aware"):
            world.ledger.revoke_authorization(
                conn,
                made,  # type: ignore[arg-type]
                reason=RevocationReason.GIVER_STOPPED,
                at=NAIVE + timedelta(days=3650),
            )


def test_a_permission_can_end_the_moment_it_was_given(world: World) -> None:
    # mutant ledger/api.py:732 "at < accepted_at" -> "at <= accepted_at"
    with world.tx() as conn:
        made = _authorization(world, conn)
        world.ledger.revoke_authorization(
            conn,
            made,  # type: ignore[arg-type]
            reason=RevocationReason.GIVER_STOPPED,
            at=world.clock.now(),
        )
        row = conn.execute("select revoked_at from authorizations where id = %s", (made,))
        assert row.fetchone() == (world.clock.now(),)


def test_a_one_cent_unmatched_payment_is_recorded(world: World) -> None:
    # mutant ledger/api.py:601 "== 0" -> "== 1"
    with world.tx() as conn:
        made = world.ledger.record_unmatched_payment(
            conn,
            provider_account_id=world.account_id,
            payment_ref="pi_FAKE_one_cent",
            amount_cents=Cents(1),
            claimed_gift_id=None,
            reason=UnmatchedReason.UNKNOWN_REFERENCE,
            at=world.clock.now(),
        )
        assert made is not None


def test_a_statement_keeps_a_gift_left_with_one_cent(world: World) -> None:
    # mutant ledger/api.py:905 "amount > 0" -> "amount > 1"
    when = datetime(2026, 6, 10, 15, tzinfo=UTC)
    with world.tx() as conn:
        gift = _succeeded(world, conn, 1000, when)
        world.ledger.record_adjustment(
            conn,
            gift.id,  # type: ignore[attr-defined]
            kind=AdjustmentKind.REFUND,
            amount_cents=SignedCents(-999),
            processor_ref="re_FAKE_all_but_one",
            occurred_at=when,
            zone=ZONE,
            at=when,
        )
        lines = world.ledger.statement_lines(conn, world.giver_id, 2026)
    assert [line.amount_cents for line in lines] == [1]


def test_a_gift_dated_new_years_day_is_on_next_years_statement_only(world: World) -> None:
    # SQL mutant ledger/repository.py:400 STATEMENT_LINES "effective_date < end" -> "<= end"
    first_of_2027 = datetime(2027, 1, 1, 15, tzinfo=UTC)  # 1 January 2027 in New York
    with world.tx() as conn:
        _succeeded(world, conn, 1200, first_of_2027)
        assert world.ledger.statement_lines(conn, world.giver_id, 2026) == []
        lines = world.ledger.statement_lines(conn, world.giver_id, 2027)
    assert [(line.effective_date, line.amount_cents) for line in lines] == [
        (date(2027, 1, 1), 1200)
    ]
