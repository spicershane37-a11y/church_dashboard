# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a giver agreed to: sealed, hashed, versioned; the method named once; revoked once
(decisions D27, D28)."""

from __future__ import annotations

import hashlib
from datetime import timedelta
from uuid import uuid4

import pytest

from giving.contracts.ledger import AuthorizationKind
from giving.contracts.reasons import RevocationReason
from giving.contracts.vault import SealPurpose, place
from giving.core.clock import FakeClock
from giving.core.errors import Conflict, InvalidInput, NotFound
from giving.core.ids import AuthorizationId, GiverId, PaymentMethodId, ScheduleId, new_uuid
from giving.db.pool import Conn, Pool
from tests.fixtures.factories import insert_giver, insert_payment_method, insert_schedule
from tests.integration.ledger.support import (
    FAKE_KEY_VERSION,
    FakeVault,
    World,
    make_ledger,
    make_world,
)

# Not ASCII on purpose: the text is sealed and hashed as UTF-8, byte for byte.
WORDING = "DRAFT. I allow Test Church 001 to take $50.00 each month — test wording é."
K = AuthorizationKind


@pytest.fixture
def world(app_pool: Pool, clock: FakeClock) -> World:
    return make_world(app_pool, clock)


def record(
    world: World,
    conn: Conn,
    *,
    kind: AuthorizationKind = K.RECURRING_CARD,
    schedule: ScheduleId | None = None,
    method: PaymentMethodId | None = None,
    giver: GiverId | None = None,
    text: str = WORDING,
) -> AuthorizationId:
    if schedule is None and kind in {K.RECURRING_CARD, K.RECURRING_BANK}:
        schedule = insert_schedule(
            conn, world.tenant_id, world.giver_id, world.fund_id, world.clock
        )
    return world.ledger.record_authorization(
        conn,
        giver or world.giver_id,
        kind=kind,
        wording_version="draft-1",
        text=text,
        schedule_id=schedule,
        payment_method_id=method,
        accepted_at=world.clock.now(),
        vault=FakeVault(),
    )


def test_the_wording_is_kept_sealed_with_its_hash_and_key_version(world: World) -> None:
    with world.tx() as conn:
        made = record(world, conn)
        row = conn.execute(
            "select text_sealed, text_key_version, text_sha256, wording_version, accepted_at,"
            " giver_id from authorizations where id = %s",
            (made,),
        ).fetchone()
        assert row is not None
        sealed, version, digest, wording, accepted, giver = row
        assert WORDING.encode() not in bytes(sealed)
        assert version == FAKE_KEY_VERSION
        assert bytes(digest) == hashlib.sha256(WORDING.encode("utf-8")).digest()
        assert (wording, accepted, giver) == ("draft-1", world.clock.now(), world.giver_id)
        assert world.sealing.sealed_for == [(world.tenant_id, SealPurpose.AUTHORIZATION_TEXT)]
        assert world.ledger.authorization_text(conn, made, vault=FakeVault()) == WORDING


def test_bad_authorizations_are_refused(world: World, app_pool: Pool, clock: FakeClock) -> None:
    with world.tx() as conn:
        with pytest.raises(InvalidInput):
            record(world, conn, text="")
        with pytest.raises(InvalidInput, match="one schedule") as refused:
            world.ledger.record_authorization(
                conn,
                world.giver_id,
                kind=K.RECURRING_BANK,
                wording_version="draft-1",
                text=WORDING,
                schedule_id=None,
                payment_method_id=None,
                accepted_at=world.clock.now(),
                vault=FakeVault(),
            )
        # The ledger's own check, before anything is sealed or the database's CHECK is asked
        # (review ledger L3, removal R20).
        assert refused.value.__cause__ is None
        with pytest.raises(InvalidInput):
            world.ledger.record_authorization(
                conn,
                world.giver_id,
                kind=K.ONE_TIME_BANK,
                wording_version="Not A Version",
                text=WORDING,
                schedule_id=None,
                payment_method_id=None,
                accepted_at=world.clock.now(),
                vault=FakeVault(),
            )
        with pytest.raises(InvalidInput):
            world.ledger.record_authorization(
                conn,
                world.giver_id,
                kind=K.ONE_TIME_BANK,
                wording_version="draft-1",
                text=WORDING,
                schedule_id=None,
                payment_method_id=None,
                accepted_at=world.clock.now().replace(tzinfo=None),
                vault=FakeVault(),
            )
        with pytest.raises(NotFound, match="giver"):
            record(world, conn, kind=K.ONE_TIME_BANK, giver=GiverId(new_uuid()))


def test_an_authorization_is_for_a_schedule_of_the_same_giver(world: World) -> None:
    with world.tx() as conn:
        someone_else = insert_giver(conn, world.tenant_id, world.clock)
        theirs = insert_schedule(conn, world.tenant_id, someone_else, world.fund_id, world.clock)
        with pytest.raises(NotFound, match="schedule"):
            record(world, conn, schedule=theirs)
        with pytest.raises(NotFound, match="schedule"):
            record(world, conn, schedule=ScheduleId(new_uuid()))
        assert world.sealing.sealed_for == []  # nothing was sealed for a refused request


def test_the_method_is_named_once_of_the_right_kind_and_the_givers_own(world: World) -> None:
    with world.tx() as conn:
        card = insert_payment_method(conn, world.tenant_id, world.giver_id, world.clock)
        bank = insert_payment_method(
            conn, world.tenant_id, world.giver_id, world.clock, kind="bank"
        )
        someone_else = insert_giver(conn, world.tenant_id, world.clock)
        theirs = insert_payment_method(conn, world.tenant_id, someone_else, world.clock)
        made = record(world, conn)
        with pytest.raises(Conflict):
            world.ledger.attach_authorization_method(conn, made, bank)
        with pytest.raises(NotFound):
            world.ledger.attach_authorization_method(conn, made, theirs)
        world.ledger.attach_authorization_method(conn, made, card)
        world.ledger.attach_authorization_method(conn, made, card)  # again: nothing changes
        with pytest.raises(Conflict, match="already names"):
            world.ledger.attach_authorization_method(conn, made, theirs)
        with pytest.raises(NotFound):
            world.ledger.attach_authorization_method(conn, AuthorizationId(new_uuid()), card)
        with pytest.raises(Conflict):
            record(world, conn, method=bank)  # a card permission cannot name a bank account


def test_a_permission_is_revoked_once_and_then_takes_no_method(world: World) -> None:
    with world.tx() as conn:
        card = insert_payment_method(conn, world.tenant_id, world.giver_id, world.clock)
        made = record(world, conn)
        with pytest.raises(InvalidInput):
            world.ledger.revoke_authorization(
                conn,
                made,
                reason=RevocationReason.GIVER_STOPPED,
                at=world.clock.now() - timedelta(seconds=1),
            )
        world.clock.advance(timedelta(days=1))
        first = world.clock.now()
        world.ledger.revoke_authorization(
            conn, made, reason=RevocationReason.GIVER_STOPPED, at=first
        )
        world.clock.advance(timedelta(days=1))
        world.ledger.revoke_authorization(
            conn, made, reason=RevocationReason.CHURCH_CLOSED, at=world.clock.now()
        )
        row = conn.execute(
            "select revoked_at, revoked_reason_code from authorizations where id = %s", (made,)
        ).fetchone()
        assert row == (first, "giver_stopped")
        with pytest.raises(Conflict, match="revoked"):
            world.ledger.attach_authorization_method(conn, made, card)
        with pytest.raises(NotFound):
            world.ledger.revoke_authorization(
                conn,
                AuthorizationId(new_uuid()),
                reason=RevocationReason.GIVER_STOPPED,
                at=world.clock.now(),
            )


def test_text_that_does_not_match_its_hash_is_refused(world: World) -> None:
    ledger, sealing = make_ledger()
    with world.tx() as conn:
        made = uuid4()
        sealed = sealing.seal(
            b"DRAFT. Some other wording.",
            tenant_id=world.tenant_id,
            purpose=SealPurpose.AUTHORIZATION_TEXT,
            vault=FakeVault(),
            conn=conn,
            bind=place(SealPurpose.AUTHORIZATION_TEXT, made),
        )
        row = conn.execute(
            "insert into authorizations (id, tenant_id, giver_id, kind, wording_version,"
            " text_sealed, text_key_version, text_sha256, accepted_at)"
            " values (%s, %s, %s, 'one_time_bank', 'draft-1', %s, %s, %s, %s) returning id",
            (
                made,
                world.tenant_id,
                world.giver_id,
                sealed.encode(),
                sealed.key_version,
                hashlib.sha256(WORDING.encode()).digest(),
                world.clock.now(),
            ),
        ).fetchone()
        assert row is not None
        with pytest.raises(Conflict, match="hash"):
            ledger.authorization_text(conn, AuthorizationId(row[0]), vault=FakeVault())
        with pytest.raises(NotFound):
            ledger.authorization_text(conn, AuthorizationId(new_uuid()), vault=FakeVault())
