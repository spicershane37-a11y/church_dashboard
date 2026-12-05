# SPDX-License-Identifier: AGPL-3.0-or-later
"""The ledger in one church's transaction cannot see, move or name another church's rows,
and refuses to run outside a church's transaction (ENGINEERING-STANDARDS S1, S2)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import pytest

from giving.contracts.common import PageRequest
from giving.contracts.ledger import (
    AdjustmentKind,
    AttemptKind,
    AttemptOutcome,
    AttemptStatus,
    AuthorizationKind,
    GiftStatus,
    NewGift,
)
from giving.contracts.reasons import (
    GiftEventReason,
    RevocationReason,
    UnmatchedReason,
    UnmatchedResolution,
)
from giving.contracts.vault import SealPurpose
from giving.core.clock import FakeClock
from giving.core.errors import DatabaseError, NotFound
from giving.core.ids import AttemptId, AuthorizationId, GiftId
from giving.core.money import Cents, SignedCents
from giving.db import service_tx, tenant_tx
from giving.db.migrate import migrate
from giving.db.pool import Conn, Pool, make_pool
from giving.ledger import Ledger
from giving.ledger._db import church_of
from tests.conftest import EPOCH, TestDatabase
from tests.fixtures.factories import insert_payment_method, insert_user, make_church
from tests.integration.ledger.support import ZONE, FakeVault, World, make_world


@dataclass(frozen=True)
class Theirs:
    """Rows of church B, to be asked for from church A."""

    gift: GiftId
    succeeded: GiftId
    attempt: AttemptId
    authorization: AuthorizationId
    payment_ref: str


@pytest.fixture
def two(app_pool: Pool, clock: FakeClock) -> tuple[World, World, Theirs]:
    a, b = make_world(app_pool, clock), make_world(app_pool, clock)
    with b.tx() as conn:
        gift = b.new_gift(conn)
        attempt = b.start(conn, gift.id)
        done = b.new_gift(conn)
        b.move(conn, done.id, GiftStatus.SUCCEEDED)
        auth = b.ledger.record_authorization(
            conn,
            b.giver_id,
            kind=AuthorizationKind.ONE_TIME_BANK,
            wording_version="draft-1",
            text="DRAFT. Test wording.",
            schedule_id=None,
            payment_method_id=None,
            accepted_at=b.clock.now(),
            vault=FakeVault(),
        )
        b.ledger.record_unmatched_payment(
            conn,
            provider_account_id=b.account_id,
            payment_ref="pi_FAKE_theirs",
            amount_cents=Cents(100),
            claimed_gift_id=None,
            reason=UnmatchedReason.UNKNOWN_REFERENCE,
            at=b.clock.now(),
        )
    return a, b, Theirs(gift.id, done.id, attempt.id, auth, "pi_FAKE_theirs")


def calls(a: World, t: Theirs, conn: Conn) -> list[Callable[[], object]]:
    led, now = a.ledger, a.clock.now()
    return [
        lambda: led.get_gift(conn, t.gift),
        lambda: led.move_gift(
            conn,
            t.gift,
            GiftStatus.CANCELLED,
            reason=GiftEventReason.GIVER_CANCELLED,
            at=now,
            zone=ZONE,
        ),
        lambda: led.set_checkout_ref(conn, t.gift, "cs_FAKE_x", at=now),
        lambda: led.set_next_attempt(conn, t.gift, None, at=now),
        lambda: led.get_attempt(conn, t.attempt),
        lambda: led.get_attempt(conn, t.attempt, for_update=True),
        lambda: led.settle_unknown(
            conn,
            t.attempt,
            outcome=AttemptOutcome(AttemptStatus.NOT_SENT),
            payment=None,
            by=insert_user(conn, a.tenant_id, a.clock),
            at=now,
            zone=ZONE,
        ),
        lambda: led.start_attempt(conn, t.gift, kind=AttemptKind.SAVED_CHARGE, at=now),
        lambda: led.finish_attempt(conn, t.attempt, AttemptOutcome(AttemptStatus.UNKNOWN), at=now),
        lambda: led.record_unknown_check(conn, t.attempt, next_check_at=None, needs_person=False),
        lambda: led.record_adjustment(
            conn,
            t.succeeded,
            kind=AdjustmentKind.REFUND,
            amount_cents=SignedCents(-1),
            processor_ref="re_FAKE_x",
            occurred_at=now,
            zone=ZONE,
            at=now,
        ),
        lambda: led.attach_authorization_method(
            conn,
            t.authorization,
            insert_payment_method(conn, a.tenant_id, a.giver_id, a.clock, kind="bank"),
        ),
        lambda: led.revoke_authorization(
            conn, t.authorization, reason=RevocationReason.GIVER_STOPPED, at=now
        ),
        lambda: led.authorization_text(conn, t.authorization, vault=FakeVault()),
        lambda: led.resolve_unmatched_payment(
            conn,
            t.payment_ref,
            resolution=UnmatchedResolution.NOT_A_GIFT,
            by=insert_user(conn, a.tenant_id, a.clock),
            at=now,
        ),
    ]


def test_another_churchs_rows_are_not_found(two: tuple[World, World, Theirs]) -> None:
    a, _b, theirs = two
    with a.tx() as conn:
        count = len(calls(a, theirs, conn))
    for n in range(count):
        with a.tx() as conn, pytest.raises(NotFound):
            calls(a, theirs, conn)[n]()


def test_another_churchs_fund_giver_and_gifts_are_invisible(
    two: tuple[World, World, Theirs],
) -> None:
    a, b, theirs = two
    with a.tx() as conn:
        for gift in (
            NewGift(a.giver_id, b.fund_id, a.account_id, Cents(500)),
            NewGift(b.giver_id, a.fund_id, a.account_id, Cents(500)),
        ):
            with pytest.raises(NotFound):
                a.ledger.create_gift(conn, gift, at=a.clock.now())
        with pytest.raises(NotFound):
            a.ledger.archive_fund(conn, b.fund_id, at=a.clock.now())
        assert a.ledger.gift_by_payment_ref(conn, "pi_FAKE_theirs") is None
        assert [f.id for f in a.ledger.list_funds(conn, include_archived=True)] == [a.fund_id]
        assert a.ledger.gifts_for_giver(conn, b.giver_id, PageRequest()).items == []
        assert a.ledger.unknown_attempts_due(conn, now=a.clock.now()) == []
        assert a.ledger.statement_lines(conn, b.giver_id, 2026) == []
        everything = a.ledger.totals_by_fund(
            conn,
            start=a.clock.now().date().replace(year=2000),
            end=a.clock.now().date().replace(year=2100),
        )
        assert everything == []
        assert a.ledger.latest_attempt(conn, theirs.gift) is None
        assert a.ledger.list_adjustments(conn, gift_id=theirs.succeeded) == []
        assert a.ledger.list_adjustments(conn, payment_ref=theirs.payment_ref) == []
        assert (
            a.ledger.breakdown(
                conn,
                year=a.clock.now().year,
                zone=ZONE,
                recorded_after=None,
                recorded_until=a.clock.now(),
            )
            == []
        )
        assert a.ledger.unsettled_gifts_in_year(conn, year=a.clock.now().year, zone=ZONE) == 0
    with b.tx() as conn:
        assert b.ledger.breakdown(
            conn, year=b.clock.now().year, zone=ZONE, recorded_after=None,
            recorded_until=b.clock.now(),
        )  # fmt: skip
        assert b.ledger.unsettled_gifts_in_year(conn, year=b.clock.now().year, zone=ZONE) == 1
        assert b.ledger.get_gift(conn, theirs.gift).status is GiftStatus.CREATED  # untouched


def test_an_authorization_is_sealed_for_its_own_church(
    two: tuple[World, World, Theirs],
) -> None:
    _a, b, _theirs = two
    assert b.sealing.sealed_for == [(b.tenant_id, SealPurpose.AUTHORIZATION_TEXT)]


def test_the_ledger_refuses_to_run_outside_a_churchs_transaction(
    app_pool: Pool, clock: FakeClock, two: tuple[World, World, Theirs]
) -> None:
    ledger = Ledger(seal=two[0].sealing.seal, open_sealed=two[0].sealing.open_sealed)
    with service_tx(app_pool) as conn, pytest.raises(DatabaseError, match="one church"):
        ledger.create_fund(conn, name="Test Fund Nowhere", description=None, at=clock.now())
    with app_pool.connection() as conn, conn.transaction(), pytest.raises(DatabaseError):
        ledger.create_fund(conn, name="Test Fund Nowhere", description=None, at=clock.now())


def test_a_service_transaction_is_refused_even_with_a_single_church(
    empty_database: TestDatabase, clock: FakeClock
) -> None:
    """Review ledger L5: on a deployment with exactly one church, a service transaction sees
    one ``tenants`` row, which must not pass for that church's own transaction."""
    migrate(empty_database.owner_url, FakeClock(EPOCH))
    pool = make_pool(empty_database.app_url, min_size=1, max_size=1)
    try:
        church = make_church(pool, clock)
        with service_tx(pool) as conn:
            assert conn.execute("select id from tenants").fetchall() == [(church.tenant_id,)]
            with pytest.raises(DatabaseError, match="one church") as refused:
                church_of(conn)
            assert refused.value.__cause__ is None
        with tenant_tx(pool, church.tenant_id) as conn:
            assert church_of(conn) == church.tenant_id
    finally:
        pool.close()
