# SPDX-License-Identifier: AGPL-3.0-or-later
"""P08's database test set-up: small in-test fakes for the packages P08 calls (P04's
``ProviderFactory``, P11's ``enqueue_email``), and helpers that write ledger rows the way P03
does (through the shared factories).

Each fake obeys its contract's docstring (DECISIONS-AFTER-REVIEW R6): the factory visits
every non-pending account and refuses an account the church does not have; the outbox checks
the parameters and de-duplicates as P11 does. P08's audit entries go to the real writer
(``giving.audit.audit``) and its settings come from the real ``Tenancy``; the tests that
cross into the real neighbours on ``FakeProvider`` are in ``test_reconcile_real_stack.py``."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from giving.contracts.authz import Principal, PrincipalKind, Role
from giving.contracts.email import (
    Recipient,
    RecipientKind,
    TemplateKind,
    check_params,
    dedupe_key_for,
)
from giving.contracts.provider import (
    BoundProvider,
    CardBrand,
    Funding,
    MethodKind,
    PaymentState,
    PaymentStatus,
    PayoutLine,
    PayoutLineCategory,
    PayoutStatus,
    PayoutSummary,
    ProviderError,
)
from giving.contracts.states import ProcessorName, ProviderMode
from giving.core.clock import FakeClock
from giving.core.errors import NotFound, SwitchedOff
from giving.core.ids import (
    AdjustmentId,
    FundId,
    GiftId,
    GiverId,
    OutboxEmailId,
    ProviderAccountId,
    TenantId,
    UserId,
    new_uuid,
)
from giving.core.money import Cents, SignedCents
from giving.db.pool import Conn, Pool
from giving.db.tx import tenant_tx
from giving.reconcile import Reconciler
from giving.vault import LocalKeyVault
from tests.fixtures.factories import (
    account_for,
    fake_ref,
    insert_attempt,
    insert_fund,
    insert_gift,
    insert_giver,
    insert_user,
    make_church,
    move_gift,
)


class FakeProcessor:
    """The few ``PaymentProvider`` reads P08 makes, scripted by the test."""

    def __init__(self) -> None:
        self.payouts: list[PayoutSummary] = []
        self.lines: dict[str, list[PayoutLine]] = {}
        self.payments: dict[str, PaymentState] = {}
        self.unreachable = False
        self.payout_calls = 0
        self.on_call: list[Callable[[], None]] = []
        self.unlistable: set[str] = set()

    def _check(self) -> None:
        for hook in self.on_call:
            hook()
        if self.unreachable:
            raise ProviderError("the fake processor is unreachable")

    def list_payouts(self, since: date) -> Iterable[PayoutSummary]:
        self._check()
        self.payout_calls += 1
        return [p for p in self.payouts if p.arrival_date >= since]

    def list_payout_lines(self, payout_ref: str) -> Iterable[PayoutLine]:
        self._check()
        if payout_ref in self.unlistable:
            raise ProviderError("the fake processor cannot list these lines")
        return list(self.lines.get(payout_ref, []))

    def fetch_payment(self, ref: str) -> PaymentState:
        self._check()
        try:
            return self.payments[ref]
        except KeyError:
            raise ProviderError("no such payment") from None

    def add_payout(
        self,
        lines: list[PayoutLine],
        *,
        arrival: date,
        amount: int | None = None,
        status: PayoutStatus = PayoutStatus.PAID,
        ref: str | None = None,
        created_at: datetime | None = None,
    ) -> PayoutSummary:
        ref = ref or fake_ref("po")
        own = [
            PayoutLine(
                line_ref=x.line_ref,
                payout_ref=ref,
                category=x.category,
                gross_cents=x.gross_cents,
                fee_cents=x.fee_cents,
                net_cents=x.net_cents,
                payment_ref=x.payment_ref,
                source_ref=x.source_ref,
                fee_billed_separately=x.fee_billed_separately,
                created_at=x.created_at,
            )
            for x in lines
        ]
        total = sum(x.net_cents for x in own if x.category is not PayoutLineCategory.PAYOUT)
        summary = PayoutSummary(
            payout_ref=ref,
            amount_cents=SignedCents(total if amount is None else amount),
            arrival_date=arrival,
            status=status,
            created_at=created_at or datetime(2026, 11, 1, tzinfo=UTC),
            automatic=True,
        )
        self.payouts = [p for p in self.payouts if p.payout_ref != ref] + [summary]
        self.lines[ref] = own
        return summary


class FakeFactory:
    """``ProviderFactory``: one ``FakeProcessor`` per processor account."""

    def __init__(self) -> None:
        self.processors: dict[ProviderAccountId, FakeProcessor] = {}
        self.no_active: set[TenantId] = set()
        self.unopenable: set[ProviderAccountId] = set()

    def processor(self, account_id: ProviderAccountId) -> FakeProcessor:
        return self.processors.setdefault(account_id, FakeProcessor())

    def _bound(self, account_id: ProviderAccountId) -> BoundProvider:
        return BoundProvider(
            account_id=account_id,
            processor=ProcessorName.FAKE,
            mode=ProviderMode.TEST,
            provider=self.processor(account_id),  # type: ignore[arg-type]
        )

    def provider_for(self, tenant_id: TenantId, conn: Conn) -> BoundProvider:
        if tenant_id in self.no_active:
            raise SwitchedOff("no active processor account")
        row = conn.execute("select id from provider_accounts where status = 'active'").fetchone()
        assert row is not None
        return self._bound(ProviderAccountId(row[0]))

    def provider_for_account(
        self, tenant_id: TenantId, conn: Conn, account_id: ProviderAccountId
    ) -> BoundProvider:
        row = conn.execute("select 1 from provider_accounts where id = %s", (account_id,))
        if row.fetchone() is None or account_id in self.unopenable:
            raise NotFound("no such account")
        return self._bound(account_id)

    def accounts_to_visit(self, conn: Conn) -> list[ProviderAccountId]:
        """``ProviderFactory.accounts_to_visit``: every account that is not ``pending``."""
        rows = conn.execute(
            "select id from provider_accounts where status <> 'pending' order by created_at, id"
        ).fetchall()
        return [ProviderAccountId(row[0]) for row in rows]


@dataclass
class Outbox:
    """``EnqueueEmail``: checks the parameters as P11 will, and records each email."""

    sent: list[tuple[TemplateKind, Recipient, dict[str, Any]]] = field(default_factory=list)
    keys: set[str] = field(default_factory=set)

    def __call__(
        self,
        conn: Conn,
        *,
        kind: TemplateKind,
        recipient: Recipient,
        params: Mapping[str, Any],
        vault: object,
        at: datetime,
        send_after: datetime | None = None,
    ) -> OutboxEmailId | None:
        check_params(kind, params)
        key = dedupe_key_for(kind, params)
        if key in self.keys:
            return None
        self.keys.add(key)
        self.sent.append((kind, recipient, dict(params)))
        return OutboxEmailId(new_uuid())

    def alerts(self) -> list[tuple[str, str]]:
        assert all(
            k is TemplateKind.OFFICER_ALERT and r.kind is RecipientKind.OFFICERS
            for k, r, _ in self.sent
        )
        return [(p["alert"], p["subject_id"]) for _, _, p in self.sent]


@dataclass
class Church:
    tenant_id: TenantId
    account_id: ProviderAccountId
    processor: FakeProcessor
    giver_id: GiverId
    fund_id: FundId


@dataclass
class World:
    pool: Pool
    clock: FakeClock
    factory: FakeFactory
    outbox: Outbox
    reconciler: Reconciler

    def church(self) -> Church:
        made = make_church(self.pool, self.clock)
        with tenant_tx(self.pool, made.tenant_id) as conn:
            account = account_for(conn, made.tenant_id, self.clock)
            fund = insert_fund(conn, made.tenant_id, self.clock)
            giver = insert_giver(conn, made.tenant_id, self.clock)
        return Church(made.tenant_id, account, self.factory.processor(account), giver, fund)

    def gift(self, church: Church, total: int, *, fund: FundId | None = None) -> tuple[GiftId, str]:
        """A succeeded card gift, known to the processor; returns its id and payment."""
        with tenant_tx(self.pool, church.tenant_id) as conn:
            gift_id = insert_gift(
                conn,
                church.tenant_id,
                church.giver_id,
                fund or church.fund_id,
                self.clock,
                amount_cents=total,
            )
            # Through an attempt that took the money, as the ledger records it (the self-check
            # flags a succeeded gift without one: migration 0004).
            attempt = insert_attempt(conn, church.tenant_id, gift_id, self.clock)
            move_gift(conn, gift_id, "succeeded", self.clock, attempt_id=attempt)
            row = conn.execute("select payment_ref from gifts where id = %s", (gift_id,))
            found = row.fetchone()
            assert found is not None
            conn.execute(
                "update gift_attempts set status = 'succeeded', finished_at = %s,"
                " payment_ref = %s where id = %s",
                (self.clock.now(), found[0], attempt),
            )
        payment_ref = str(found[0])
        church.processor.payments[payment_ref] = card_payment(payment_ref, total, self.clock)
        return gift_id, payment_ref

    def adjust(
        self, church: Church, gift_id: GiftId, kind: str, amount: int, ref: str
    ) -> AdjustmentId:
        """An adjustment as P03's ``record_adjustment`` writes it."""
        now = self.clock.now()
        with tenant_tx(self.pool, church.tenant_id) as conn:
            row = conn.execute(
                "insert into adjustments (tenant_id, gift_id, kind, amount_cents, processor_ref,"
                " occurred_at, recorded_at, effective_date)"
                " values (%s, %s, %s, %s, %s, %s, %s, %s) returning id",
                (church.tenant_id, gift_id, kind, amount, ref, now, now, now.date()),
            ).fetchone()
        assert row is not None
        return AdjustmentId(row[0])

    def officer(self, church: Church) -> Any:
        with tenant_tx(self.pool, church.tenant_id) as conn:
            return insert_user(conn, church.tenant_id, self.clock)

    @staticmethod
    def acting(church: Church, user: UserId) -> Principal:
        """``user`` as the stepped-up officer an acknowledgement is decided for (reconcile
        writes the audit entry with this actor)."""
        return Principal(
            kind=PrincipalKind.USER,
            tenant_id=church.tenant_id,
            user_id=user,
            roles=frozenset({Role.OFFICER}),
            stepped_up=True,
        )

    def settle(self, church: Church, month: date = date(2026, 11, 1)) -> None:
        """Make ``month`` signable as far as the pull goes (review F5): move the clock past
        the month's end plus a day in the church's zone and pull (the pull records itself in
        ``payout_pulls``, so a church with no payout at all needs nothing more)."""
        end = date(month.year + month.month // 12, month.month % 12 + 1, 1)
        settled = datetime.combine(end, time(0), ZoneInfo("America/New_York")) + timedelta(
            days=1, minutes=1
        )
        if self.clock.now() < settled:
            self.clock.set(settled)
        self.reconciler.pull_payouts(church.tenant_id, since=month)


def card_payment(ref: str, total: int, clock: FakeClock, **changes: Any) -> PaymentState:
    values: dict[str, Any] = {
        "payment_ref": ref,
        "status": PaymentStatus.SUCCEEDED,
        "amount_cents": Cents(total),
        "reference": None,
        "attempt_reference": None,
        "customer_ref": None,
        "payment_method_ref": None,
        "method_kind": MethodKind.CARD,
        "created_at": clock.now() - timedelta(minutes=1),
        "fee_cents": None,
        "card_brand": CardBrand.VISA,
        "card_country": "US",
        "funding": Funding.CREDIT,
    }
    values.update(changes)
    return PaymentState(**values)


_lines = iter(range(1, 10_000_000))


def pl(
    category: PayoutLineCategory,
    gross: int,
    fee: int = 0,
    *,
    payment: str | None = None,
    source: str | None = None,
    billed_separately: bool = False,
) -> PayoutLine:
    """A payout line (its payout is set by ``FakeProcessor.add_payout``)."""
    return PayoutLine(
        line_ref=f"txn_FAKE{next(_lines):07d}",
        payout_ref="po_FAKE_unset",
        category=category,
        gross_cents=SignedCents(gross),
        fee_cents=SignedCents(fee),
        net_cents=SignedCents(gross - fee),
        payment_ref=payment,
        source_ref=source,
        fee_billed_separately=billed_separately,
        created_at=datetime(2026, 11, 2, tzinfo=UTC),
    )


@pytest.fixture
def world(app_pool: Pool, clock: FakeClock) -> Iterator[World]:
    factory, outbox = FakeFactory(), Outbox()
    reconciler = Reconciler(
        pool=app_pool,
        clock=clock,
        providers=factory,  # type: ignore[arg-type]
        enqueue_email=outbox,
        # A real vault: every audit entry gets its keyed MAC (hardening fix A item 7).
        vault=LocalKeyVault.from_spec(LocalKeyVault.generate_spec()),
    )
    return World(app_pool, clock, factory, outbox, reconciler)
