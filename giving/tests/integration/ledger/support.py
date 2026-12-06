# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the ledger's tests share: a test church, a ``Ledger`` built with a stand-in for
P02's sealing (P02 is not merged into this worktree), and small helpers.

The stand-in seals reversibly and binds the church and the purpose, as the real one does,
so the tests can prove the ledger passes the right church and purpose and never stores the
text in plain. It is not encryption and is used only here.
"""

from __future__ import annotations

import hashlib
import hmac
import threading
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import date, datetime

from giving.contracts.ledger import (
    AttemptKind,
    AttemptOutcome,
    AttemptRecord,
    AttemptStatus,
    GiftRecord,
    GiftStatus,
    NewGift,
    PaymentFacts,
)
from giving.contracts.provider import CardBrand, FailureCode, Funding, MethodKind
from giving.contracts.reasons import GiftEventReason
from giving.contracts.vault import (
    KeyVault,
    RowBinding,
    Sealed,
    SealPurpose,
    WrappedKey,
    aad_for_row,
)
from giving.core.clock import FakeClock
from giving.core.errors import InvalidInput
from giving.core.ids import FundId, GiftId, GiverId, ProviderAccountId, TenantId
from giving.core.money import Cents
from giving.db import tenant_tx
from giving.db.pool import Conn, Pool
from giving.ledger import Ledger
from tests.fixtures.factories import account_for, fake_ref, insert_giver, make_church

ZONE = "America/New_York"
FAKE_KEY_VERSION = 3  # not 1, so a test can see the version comes from the sealed value
_FAKE_SEAL_KEY = b"FAKE-ledger-test-seal-key-not-secret"


class FakeVault:
    """Passed through the ledger to the sealing functions; it is never asked for a key."""

    def wrap(self, data_key: bytes, tenant_id: TenantId) -> WrappedKey:
        raise AssertionError("the ledger never wraps keys")

    def unwrap(self, wrapped: WrappedKey, tenant_id: TenantId) -> bytes:
        raise AssertionError("the ledger never unwraps keys")

    def service_mac(self, message: bytes) -> bytes:
        raise AssertionError("the ledger never uses the service MAC")


@dataclass
class FakeSealing:
    """Stand-ins for ``vault.seal`` and ``vault.open_sealed`` that record their calls."""

    sealed_for: list[tuple[TenantId, SealPurpose]]

    def seal(
        self,
        plaintext: bytes,
        *,
        tenant_id: TenantId,
        purpose: SealPurpose,
        vault: KeyVault,
        conn: Conn,
        bind: RowBinding,
    ) -> Sealed:
        assert isinstance(vault, FakeVault)
        self.sealed_for.append((tenant_id, purpose))
        aad = aad_for_row(tenant_id, purpose, bind, FAKE_KEY_VERSION)
        hidden = bytes(b ^ 0x5A for b in plaintext)
        tag = hmac.new(_FAKE_SEAL_KEY, aad + hidden, hashlib.sha256).digest()[:16]
        return Sealed(
            key_version=FAKE_KEY_VERSION, nonce=bytes(12), ciphertext=hidden + tag, bound=True
        )

    def open_sealed(
        self,
        sealed: Sealed,
        *,
        tenant_id: TenantId,
        purpose: SealPurpose,
        vault: KeyVault,
        conn: Conn,
        bind: RowBinding,
    ) -> bytes:
        assert isinstance(vault, FakeVault)
        hidden, tag = sealed.ciphertext[:-16], sealed.ciphertext[-16:]
        aad = aad_for_row(tenant_id, purpose, bind, sealed.key_version)
        good = hmac.new(_FAKE_SEAL_KEY, aad + hidden, hashlib.sha256).digest()[:16]
        if not hmac.compare_digest(tag, good):
            raise InvalidInput("does not open: wrong church, purpose or bytes")
        return bytes(b ^ 0x5A for b in hidden)


def make_ledger() -> tuple[Ledger, FakeSealing]:
    sealing = FakeSealing(sealed_for=[])
    return Ledger(seal=sealing.seal, open_sealed=sealing.open_sealed), sealing


@dataclass(frozen=True)
class World:
    """One test church with a processor account, a giver and a fund made by the ledger."""

    pool: Pool
    clock: FakeClock
    ledger: Ledger
    sealing: FakeSealing
    tenant_id: TenantId
    account_id: ProviderAccountId
    giver_id: GiverId
    fund_id: FundId

    def tx(self) -> AbstractContextManager[Conn]:
        return tenant_tx(self.pool, self.tenant_id)

    def new_gift(self, conn: Conn, amount: int = 5000, **kw: object) -> GiftRecord:
        gift = NewGift(
            giver_id=self.giver_id,
            fund_id=self.fund_id,
            provider_account_id=self.account_id,
            amount_cents=Cents(amount),
            **kw,  # type: ignore[arg-type]
        )
        return self.ledger.create_gift(conn, gift, at=self.clock.now())

    def move(
        self,
        conn: Conn,
        gift_id: GiftId,
        to: GiftStatus,
        *,
        payment: PaymentFacts | None = None,
        reason: GiftEventReason | None = None,
    ) -> GiftRecord:
        return self.ledger.move_gift(
            conn,
            gift_id,
            to,
            reason=reason or REASON_FOR[to],
            at=self.clock.now(),
            zone=ZONE,
            payment=payment
            if payment is not None or to is not GiftStatus.SUCCEEDED
            else card_payment(
                self.clock.now(), amount=self.ledger.get_gift(conn, gift_id).total_cents
            ),
        )

    def start(self, conn: Conn, gift_id: GiftId) -> AttemptRecord:
        return self.ledger.start_attempt(
            conn, gift_id, kind=AttemptKind.SAVED_CHARGE, at=self.clock.now()
        )

    def finish(
        self, conn: Conn, attempt: AttemptRecord, status: AttemptStatus, **kw: object
    ) -> AttemptRecord:
        if status in {AttemptStatus.FAILED, AttemptStatus.REQUIRES_ACTION}:
            kw.setdefault("failure_code", FailureCode.GENERIC_DECLINE)
        outcome = AttemptOutcome(status=status, **kw)  # type: ignore[arg-type]
        return self.ledger.finish_attempt(conn, attempt.id, outcome, at=self.clock.now())


REASON_FOR: dict[GiftStatus, GiftEventReason] = {
    GiftStatus.PENDING: GiftEventReason.CHECKOUT_OPENED,
    GiftStatus.PROCESSING: GiftEventReason.PROCESSOR_ACCEPTED,
    GiftStatus.SUCCEEDED: GiftEventReason.PAYMENT_SUCCEEDED,
    GiftStatus.FAILED: GiftEventReason.PAYMENT_FAILED,
    GiftStatus.UNKNOWN: GiftEventReason.OUTCOME_UNKNOWN,
    GiftStatus.CANCELLED: GiftEventReason.GIVER_CANCELLED,
    GiftStatus.CREATED: GiftEventReason.GIFT_CREATED,
}
"""An event reason that explains a move to each status (``ledger.machine``)."""


def card_payment(created: datetime, ref: str | None = None, amount: int = 5000) -> PaymentFacts:
    return PaymentFacts(
        payment_ref=ref or fake_ref("pi"),
        method_kind=MethodKind.CARD,
        payment_created_at=created,
        succeeded_at=created,
        amount_cents=Cents(amount),
        funding=Funding.DEBIT,
        card_brand=CardBrand.VISA,
    )


def bank_payment(created: datetime, ref: str | None = None, amount: int = 5000) -> PaymentFacts:
    return PaymentFacts(
        payment_ref=ref or fake_ref("pi"),
        method_kind=MethodKind.BANK,
        payment_created_at=created,
        succeeded_at=created,
        amount_cents=Cents(amount),
        funding=Funding.UNKNOWN,
    )


def make_world(pool: Pool, clock: FakeClock) -> World:
    church = make_church(pool, clock, time_zone=ZONE)
    ledger, sealing = make_ledger()
    with tenant_tx(pool, church.tenant_id) as conn:
        account = account_for(conn, church.tenant_id, clock)
        giver = insert_giver(conn, church.tenant_id, clock)
        fund = ledger.create_fund(conn, name="Test Fund General", description=None, at=clock.now())
    return World(pool, clock, ledger, sealing, church.tenant_id, account, giver, fund)


def gift_row(conn: Conn, gift_id: GiftId) -> dict[str, object]:
    """The whole gift row, every column, to prove something did not change it."""
    row = conn.execute("select to_jsonb(g) from gifts g where id = %s", (gift_id,)).fetchone()
    assert row is not None
    value: dict[str, object] = row[0]
    return value


def events_of(conn: Conn, gift_id: GiftId) -> list[tuple[object, ...]]:
    return [
        tuple(r)
        for r in conn.execute(
            "select seq, from_status, to_status, reason_code, attempt_id, provider_event_id"
            " from gift_events where gift_id = %s order by seq",
            (gift_id,),
        ).fetchall()
    ]


A_DATE = date(2026, 12, 1)


def two_at_once(
    world: World, first: Callable[[Conn], object], second: Callable[[Conn], object]
) -> list[object]:
    """Run ``first`` and ``second`` in two overlapping transactions of the church: the first
    holds its transaction open until the second has begun its call (and is waiting, if it
    waits), then commits. Returns what each returned, or the exception it raised."""
    started = threading.Event()
    results: list[object] = [None, None]

    def one() -> None:
        with world.tx() as conn:
            results[0] = first(conn)
            started.wait(10)
            time.sleep(0.5)  # the second is now inside its call

    def two() -> None:
        try:
            with world.tx() as conn:
                started.set()
                results[1] = second(conn)
        except Exception as exc:  # noqa: BLE001 - the test inspects it
            results[1] = exc

    a = threading.Thread(target=one)
    a.start()
    time.sleep(0.3)
    b = threading.Thread(target=two)
    b.start()
    a.join(20)
    b.join(20)
    return results
