# SPDX-License-Identifier: AGPL-3.0-or-later
"""A church with a processor account, wired to a ``WebhookService`` built from the real
neighbours (ledger, givers, scheduler, tenancy) and the narrow stand-ins in ``fakes``."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from typing import Any

import pytest

from giving.checkout.repository import PgCheckoutReads
from giving.checkout.service import CheckoutService, HttpsReturnUrls
from giving.contracts.provider import MethodKind
from giving.contracts.webhooks import WebhookReply
from giving.core.clock import FakeClock
from giving.core.ids import AttemptId, FundId, GiftId, GiverId, ProviderAccountId, TenantId
from giving.db.pool import Conn, Pool
from giving.db.tx import tenant_tx
from giving.givers import Givers
from giving.scheduler import Scheduler, SchedulerDeps
from giving.tenancy import Tenancy
from giving.vault import open_sealed, seal
from giving.webhooks import WebhookService
from tests.conftest import EPOCH
from tests.fixtures.factories import (
    SAFE_CAPABILITIES,
    START_DATE,
    account_for,
    activate_schedule,
    fake_sealed,
    insert_attempt,
    insert_authorization,
    insert_event,
    insert_fund,
    insert_giver,
    insert_payment_method,
    insert_schedule,
    make_church,
    move_gift,
    webhook_secret,
)
from tests.integration.webhooks.fakes import (
    Delivery,
    FakeFactory,
    FakeProcessor,
    RecordingLedger,
    SpyOutbox,
    SpyReconcile,
    ref,
)

VAULT: Any = object()  # passed on to enqueue_email; the spy outbox seals nothing


@dataclass
class Gift:
    id: GiftId
    attempt_id: AttemptId
    checkout_ref: str | None = None
    payment_method_id: Any = None


@dataclass
class World:
    """One church, one processor account and the service under test."""

    pool: Pool
    clock: FakeClock
    tenant_id: TenantId
    account_id: ProviderAccountId
    fund_id: FundId
    giver_id: GiverId
    processor: FakeProcessor
    factory: FakeFactory
    ledger: RecordingLedger
    checkout: CheckoutService
    outbox: SpyOutbox
    givers: Givers
    reconcile: SpyReconcile
    tenancy: Tenancy
    scheduler: Scheduler
    service: WebhookService
    extra_processors: dict[ProviderAccountId, FakeProcessor] = field(default_factory=dict)

    def receive(
        self,
        delivery: Delivery,
        *,
        tenant_id: TenantId | None = None,
        account_id: ProviderAccountId | None = None,
    ) -> WebhookReply:
        return self.service.receive(
            tenant_id or self.tenant_id,
            account_id or self.account_id,
            delivery.body,
            delivery.headers,
        )

    # Rows, written the way their owners write them (tests/fixtures/factories.py).

    def checkout_gift(self, amount: int = 5000) -> Gift:
        """A one-time gift whose giver is on the hosted page: pending, attempt started."""
        checkout_ref = ref("cs")
        with tenant_tx(self.pool, self.tenant_id) as conn:
            gift_id = self._gift(conn, amount=amount)
            attempt_id = insert_attempt(conn, self.tenant_id, gift_id, self.clock, kind="checkout")
            conn.execute(
                "update gift_attempts set checkout_ref = %s where id = %s",
                (checkout_ref, attempt_id),
            )
            conn.execute(
                "update gifts set checkout_ref = %s where id = %s", (checkout_ref, gift_id)
            )
            move_gift(conn, gift_id, "pending", self.clock, reason="checkout_opened",
                      attempt_id=attempt_id)  # fmt: skip
        return Gift(gift_id, attempt_id, checkout_ref)

    def charged_gift(
        self,
        *,
        method: MethodKind = MethodKind.BANK,
        status: str = "processing",
        recurring: bool = True,
        attempt_kind: str = "saved_charge",
        gift_id: GiftId | None = None,
        amount: int = 5000,
        with_method: bool = True,
    ) -> Gift:
        """A gift the scheduler (or checkout) charged: its attempt and the gift are in
        ``status`` (``processing``, ``unknown`` or ``started``/``created``)."""
        with tenant_tx(self.pool, self.tenant_id) as conn:
            pm_id = insert_payment_method(conn, self.tenant_id, self.giver_id, self.clock,
                                          kind=method.value)  # fmt: skip
            schedule_id = None
            if recurring:
                schedule_id = insert_schedule(conn, self.tenant_id, self.giver_id, self.fund_id,
                                              self.clock, amount_cents=amount)  # fmt: skip
                auth = insert_authorization(
                    conn, self.tenant_id, self.giver_id, pm_id, self.clock,
                    schedule_id=schedule_id, kind=f"recurring_{method.value}",
                )  # fmt: skip
                activate_schedule(conn, schedule_id, pm_id, auth)
            gift = self._gift(
                conn,
                amount=amount,
                schedule_id=schedule_id,
                gift_id=gift_id,
            )
            if with_method:
                conn.execute(
                    "update gifts set payment_method_id = %s, method_kind = %s where id = %s",
                    (pm_id, method.value, gift),
                )
            attempt_id = insert_attempt(conn, self.tenant_id, gift, self.clock, kind=attempt_kind)
            if status != "started":
                conn.execute(
                    "update gift_attempts set status = %s where id = %s", (status, attempt_id)
                )
                move_gift(conn, gift, status, self.clock,
                          reason="processor_accepted" if status == "processing"
                          else "outcome_unknown", attempt_id=attempt_id)  # fmt: skip
        return Gift(gift, attempt_id, None, pm_id)

    def _gift(
        self,
        conn: Conn,
        *,
        amount: int,
        schedule_id: Any = None,
        gift_id: GiftId | None = None,
    ) -> GiftId:
        now = self.clock.now()
        account = account_for(conn, self.tenant_id, self.clock)
        due = START_DATE if schedule_id is not None else None
        row = conn.execute(
            "insert into gifts (id, tenant_id, giver_id, fund_id, schedule_id, due_date,"
            " provider_account_id, amount_cents, status, created_at, updated_at)"
            " values (coalesce(%s, gen_random_uuid()), %s, %s, %s, %s, %s, %s, %s, 'created',"
            " %s, %s) returning id",
            (gift_id, self.tenant_id, self.giver_id, self.fund_id, schedule_id, due, account,
             amount, now, now),
        ).fetchone()  # fmt: skip
        assert row is not None
        made = GiftId(row[0])
        insert_event(conn, self.tenant_id, made, None, "created", self.clock,
                     reason="gift_created")  # fmt: skip
        return made

    def second_account(
        self, *, mode: str = "test", processor: str = "fake", status: str = "disabled"
    ) -> ProviderAccountId:
        """Another account of the same church (by default a replaced, ``disabled`` one),
        with its own secret."""
        now = self.clock.now()
        with tenant_tx(self.pool, self.tenant_id) as conn:
            row = conn.execute(
                "insert into provider_accounts (tenant_id, processor, mode, key_sealed,"
                " webhook_secret_sealed, capabilities, status, created_at, updated_at)"
                " values (%s, %s, %s, %s, %s, %s, %s, %s, %s) returning id",
                (self.tenant_id, processor, mode, fake_sealed(), fake_sealed(),
                 json.dumps(SAFE_CAPABILITIES.to_json()), status, now, now),
            ).fetchone()  # fmt: skip
        assert row is not None
        account_id = ProviderAccountId(row[0])
        number = len(self.factory.processors) + 100
        self.factory.processors[account_id] = FakeProcessor(
            self.clock, webhook_secret(number), livemode=mode == "live"
        )
        return account_id

    # Reading back.

    def one(self, sql: str, *args: Any) -> Any:
        with tenant_tx(self.pool, self.tenant_id) as conn:
            row = conn.execute(sql, args).fetchone()
        return None if row is None else (row[0] if len(row) == 1 else row)

    def all(self, sql: str, *args: Any) -> list[Any]:
        with tenant_tx(self.pool, self.tenant_id) as conn:
            return [r[0] if len(r) == 1 else r for r in conn.execute(sql, args).fetchall()]

    def gift_status(self, gift_id: GiftId) -> str:
        return str(self.one("select status from gifts where id = %s", gift_id))

    def method_status(self, gift: Gift) -> str:
        return str(
            self.one("select status from payment_methods where id = %s", gift.payment_method_id)
        )

    def attempt_status(self, attempt_id: AttemptId) -> str:
        return str(self.one("select status from gift_attempts where id = %s", attempt_id))

    def event_row(self, event_id: str) -> Any:
        return self.one(
            "select outcome, tries, processed_at is not null from provider_events"
            " where event_id = %s",
            event_id,
        )

    def adjustments(self) -> list[tuple[str, int]]:
        return sorted(
            (str(k), int(a)) for k, a in self.all("select kind, amount_cents from adjustments")
        )

    def unmatched(self) -> list[tuple[str, str, Any]]:
        return self.all("select payment_ref, reason_code, claimed_gift_id from unmatched_payments")


def build_world(pool: Pool, clock: FakeClock) -> World:
    church = make_church(pool, clock)
    with tenant_tx(pool, church.tenant_id) as conn:
        account_id = account_for(conn, church.tenant_id, clock)
        fund_id = insert_fund(conn, church.tenant_id, clock)
        giver_id = insert_giver(conn, church.tenant_id, clock)
    factory = FakeFactory()
    processor = FakeProcessor(clock, webhook_secret(church.number))
    factory.processors[account_id] = processor
    ledger = RecordingLedger(seal=seal, open_sealed=open_sealed)
    outbox, givers, reconcile, tenancy = SpyOutbox(), Givers(), SpyReconcile(), Tenancy()
    scheduler = Scheduler(
        SchedulerDeps(
            pool=pool,
            clock=clock,
            vault=VAULT,
            tenancy=tenancy,
            ledger=ledger,
            givers=givers,
            providers=factory,  # type: ignore[arg-type]
            enqueue_email=outbox,
        )
    )
    # P05's real completion path (R6), with the same neighbours as the service under test.
    checkout = CheckoutService(
        tenancy=tenancy,
        givers=givers,
        ledger=ledger,
        scheduler=scheduler,
        reconcile=reconcile,  # type: ignore[arg-type]
        providers=factory,  # type: ignore[arg-type]
        enqueue_email=outbox,
        vault=VAULT,
        return_urls=HttpsReturnUrls("https://giving.example.test"),
        reads=PgCheckoutReads(),
        pool=pool,
    )
    service = WebhookService(
        pool=pool,
        providers=factory,  # type: ignore[arg-type]
        clock=clock,
        vault=VAULT,
        ledger=ledger,
        checkout=checkout,
        givers=givers,
        reconcile=reconcile,
        tenancy=tenancy,
        enqueue_email=outbox,
        scheduler=scheduler,
    )
    return World(
        pool=pool,
        clock=clock,
        tenant_id=church.tenant_id,
        account_id=account_id,
        fund_id=fund_id,
        giver_id=giver_id,
        processor=processor,
        factory=factory,
        ledger=ledger,
        checkout=checkout,
        outbox=outbox,
        givers=givers,
        reconcile=reconcile,
        tenancy=tenancy,
        scheduler=scheduler,
        service=service,
    )


@pytest.fixture
def world(app_pool: Pool) -> World:
    return build_world(app_pool, FakeClock(EPOCH))


@pytest.fixture
def other_world(app_pool: Pool) -> World:
    """A second church, for separation tests."""
    return build_world(app_pool, FakeClock(EPOCH))


def new_gift_id() -> GiftId:
    return GiftId(uuid.uuid4())
