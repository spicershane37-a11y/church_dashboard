# SPDX-License-Identifier: AGPL-3.0-or-later
"""Small stand-ins for the packages P07 calls, for P07's own tests (PHASE1-BRIEF rules).

* ``FakeProcessor``: a tiny in-memory processor for one account. It holds the **current**
  state of each object, signs each event it emits with the account's secret (HMAC-SHA256
  over ``"<t>." + body``, header ``Fake-Signature: t=<unix>,v1=<hex>``, five minutes'
  tolerance), and lists every event it emitted for the catch-up job. P04's real
  ``FakeProvider`` replaces it after merge.
* ``FakeFactory``: finds the account **through the church's own transaction** (so
  row-level security is really exercised), then hands back that account's processor.
* ``DbLedger``: the few ``LedgerApi`` functions P07 uses, writing the real tables exactly as
  the frozen schema demands, so the database's own triggers judge every move P07 asks for.
  It does not use savepoints of its own: a refusal leaves the transaction aborted unless the
  caller protects itself, which is what P07 must do.
* ``FakeCheckout``: P05's one completion path, reduced to moving the gift and its attempt.
* ``Spy*``: givers, reconcile, tenancy and ``enqueue_email`` that record what they were
  asked (``enqueue_email`` also checks parameters and de-duplicates as P11 will).

Fake data only: ``rk_test_FAKE``, ``whsec_FAKE``, ``pi_FAKE`` ...
"""

from __future__ import annotations

import hashlib
import hmac
import itertools
import json
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

import psycopg

from giving.contracts.authz import ChurchPolicy
from giving.contracts.checkout import Completed
from giving.contracts.email import check_params, dedupe_key_for
from giving.contracts.ledger import (
    OPEN_ATTEMPT_STATUSES,
    AttemptKind,
    AttemptOutcome,
    AttemptRecord,
    AttemptStatus,
    GiftRecord,
    GiftStatus,
    PaymentFacts,
    effective_date_for,
    gift_transition_allowed,
)
from giving.contracts.provider import (
    BoundProvider,
    CheckoutMode,
    CheckoutResult,
    CheckoutStatus,
    FailureCode,
    MethodKind,
    PaymentState,
    PaymentStatus,
    ProviderError,
    ProviderEvent,
    ProviderObject,
    ProviderObjectKind,
    ProviderUnavailable,
    WebhookRejected,
)
from giving.contracts.settings import Features, FeeRates, Limits
from giving.contracts.states import ProcessorName, ProviderMode
from giving.contracts.tenancy import TenantSettings
from giving.core.clock import FakeClock, local_date
from giving.core.errors import Conflict, NotFound
from giving.core.ids import (
    AdjustmentId,
    AttemptId,
    GiftId,
    PaymentMethodId,
    ProviderAccountId,
    TenantId,
)
from giving.core.money import Cents
from giving.db.pool import Conn
from tests.fixtures.factories import church_profile

SIGNATURE_HEADER = "Fake-Signature"
TOLERANCE = timedelta(minutes=5)
ZONE = "America/New_York"

_event_numbers = itertools.count(1)
_object_numbers = itertools.count(1)


def ref(prefix: str) -> str:
    return f"{prefix}_FAKE{next(_object_numbers):06d}"


# --- The processor --------------------------------------------------------------------------


@dataclass
class Delivery:
    """One webhook as the processor would send it."""

    event_id: str
    body: bytes
    headers: dict[str, str]


class FakeProcessor:
    """One processor account (see the module docstring)."""

    def __init__(self, clock: FakeClock, secret: str, *, livemode: bool = False) -> None:
        self.clock = clock
        self.secret = secret
        self.livemode = livemode
        self.objects: dict[str, ProviderObject] = {}
        self.events: list[ProviderEvent] = []
        self.fetches: list[str] = []
        self.down = False
        self.listing_fails = False
        self.wrong_object: ProviderObject | None = None

    # Setting state and emitting events.

    def put(self, obj: ProviderObject) -> None:
        self.objects[obj.ref] = obj

    def emit(
        self, type_: str, obj: ProviderObject, *, livemode: bool | None = None, extra: Any = None
    ) -> Delivery:
        """Set ``obj`` as the current state and produce a signed event about it."""
        self.put(obj)
        event = ProviderEvent(
            event_id=f"evt_FAKE{next(_event_numbers):06d}",
            type=type_,
            object_kind=obj.kind,
            object_ref=obj.ref,
            livemode=self.livemode if livemode is None else livemode,
            created_at=self.clock.now(),
        )
        self.events.append(event)
        return self.deliver(event, extra=extra)

    def deliver(
        self, event: ProviderEvent, *, extra: Any = None, secret: str | None = None
    ) -> Delivery:
        """The signed delivery of an emitted event (again, for a replay)."""
        payload = {
            "id": event.event_id,
            "type": event.type,
            "object_kind": event.object_kind.value,
            "object_ref": event.object_ref,
            "livemode": event.livemode,
            "created": event.created_at.isoformat(),
        }
        if extra is not None:
            payload["data"] = extra  # what a real body carries: never stored or logged
        body = json.dumps(payload).encode()
        return Delivery(event.event_id, body, sign(body, secret or self.secret, self.clock.now()))

    # PaymentProvider (only what P07 uses).

    def verify_webhook(self, raw_body: bytes, headers: Mapping[str, str]) -> ProviderEvent:
        lowered = {k.lower(): v for k, v in headers.items()}
        header = lowered.get(SIGNATURE_HEADER.lower())
        if header is None:
            raise WebhookRejected("no signature")
        try:
            parts = dict(part.split("=", 1) for part in header.split(","))
            stamp = int(parts["t"])
            given = parts["v1"]
        except (KeyError, ValueError) as exc:
            raise WebhookRejected("malformed signature") from exc
        expected = _mac(self.secret, stamp, raw_body)
        if not hmac.compare_digest(expected, given):
            raise WebhookRejected("bad signature")
        if abs(self.clock.now() - datetime.fromtimestamp(stamp, UTC)) > TOLERANCE:
            raise WebhookRejected("stale")
        try:
            data = json.loads(raw_body)
            return ProviderEvent(
                event_id=data["id"],
                type=data["type"],
                object_kind=ProviderObjectKind(data["object_kind"]),
                object_ref=data["object_ref"],
                livemode=bool(data["livemode"]),
                created_at=datetime.fromisoformat(data["created"]),
            )
        except (KeyError, ValueError, TypeError) as exc:
            raise WebhookRejected("malformed body") from exc

    def fetch_event_object(self, event: ProviderEvent) -> ProviderObject:
        self.fetches.append(event.event_id)
        if self.down:
            raise ProviderUnavailable("down")
        if self.wrong_object is not None:
            return self.wrong_object
        return self.objects[event.object_ref]

    def fetch_payment(self, ref_: str) -> PaymentState:
        if self.down:
            raise ProviderUnavailable("down")
        payment = self.objects[ref_].payment
        if payment is None:
            raise ProviderError("not a payment")
        return payment

    def fetch_checkout(self, ref_: str) -> CheckoutResult:
        checkout = self.objects[ref_].checkout
        if checkout is None:
            raise ProviderError("not a checkout")
        return checkout

    def list_events_since(self, cursor: str | None) -> Iterable[ProviderEvent]:
        if self.listing_fails:
            raise ProviderUnavailable("down")
        ids = [e.event_id for e in self.events]
        start = 0 if cursor is None else ids.index(cursor) + 1
        return list(self.events[start:])


def _mac(secret: str, stamp: int, body: bytes) -> str:
    return hmac.new(secret.encode(), f"{stamp}.".encode() + body, hashlib.sha256).hexdigest()


def sign(body: bytes, secret: str, at: datetime) -> dict[str, str]:
    stamp = int(at.timestamp())
    return {SIGNATURE_HEADER: f"t={stamp},v1={_mac(secret, stamp, body)}"}


# --- Objects --------------------------------------------------------------------------------


def payment_obj(
    payment_ref: str,
    *,
    status: PaymentStatus,
    amount: int,
    gift_id: object | None,
    attempt_id: object | None,
    created_at: datetime,
    method_kind: MethodKind | None = MethodKind.CARD,
    **more: Any,
) -> ProviderObject:
    return ProviderObject(
        kind=ProviderObjectKind.PAYMENT,
        ref=payment_ref,
        payment=PaymentState(
            payment_ref=payment_ref,
            status=status,
            amount_cents=Cents(amount),
            reference=None if gift_id is None else str(gift_id),
            attempt_reference=None if attempt_id is None else str(attempt_id),
            customer_ref="cus_FAKE000001",
            payment_method_ref="pm_FAKE000001",
            method_kind=method_kind,
            created_at=created_at,
            **more,
        ),
    )


def with_payment(obj: ProviderObject, **changes: Any) -> ProviderObject:
    assert obj.payment is not None
    return replace(obj, payment=replace(obj.payment, **changes))


def checkout_obj(
    checkout_ref: str,
    *,
    gift_id: object,
    status: CheckoutStatus,
    amount: int,
    payment_ref: str | None,
    method_kind: MethodKind = MethodKind.CARD,
) -> ProviderObject:
    complete = status is CheckoutStatus.COMPLETE
    return ProviderObject(
        kind=ProviderObjectKind.CHECKOUT,
        ref=checkout_ref,
        checkout=CheckoutResult(
            checkout_ref=checkout_ref,
            reference=str(gift_id),
            mode=CheckoutMode.PAYMENT,
            status=status,
            amount_cents=Cents(amount),
            payment_ref=payment_ref if complete else None,
            payment_method_ref="pm_FAKE000001" if complete else None,
            customer_ref="cus_FAKE000001" if complete else None,
            method_kind=method_kind if complete else None,
            mandate_ref=None,
        ),
    )


# --- The factory ----------------------------------------------------------------------------


class FakeFactory:
    """``ProviderFactory.provider_for_account`` over a registry of ``FakeProcessor``s."""

    def __init__(self) -> None:
        self.processors: dict[ProviderAccountId, FakeProcessor] = {}

    def provider_for_account(
        self, tenant_id: TenantId, conn: Conn, account_id: ProviderAccountId
    ) -> BoundProvider:
        # No tenant filter here on purpose: row-level security alone must hide another
        # church's account, as it will for P04's factory.
        row = conn.execute(
            "select processor, mode from provider_accounts where id = %s", (account_id,)
        ).fetchone()
        if row is None:
            raise NotFound("no such processor account")
        return BoundProvider(
            account_id=account_id,
            processor=ProcessorName(row[0]),
            mode=ProviderMode(row[1]),
            provider=self.processors[account_id],  # type: ignore[arg-type]
        )

    def provider_for(self, tenant_id: TenantId, conn: Conn) -> BoundProvider:
        raise AssertionError("webhooks never start anything new")


# --- The ledger, on the real tables ---------------------------------------------------------

_GIFT_SELECT = (
    "select id, giver_id, fund_id, schedule_id, due_date, provider_account_id, amount_cents,"
    " fee_cover_cents, total_cents, method_kind, payment_method_id, status, checkout_ref,"
    " payment_ref, next_attempt_on, effective_date, created_at from gifts where "
)


def _gift(row: tuple[Any, ...]) -> GiftRecord:
    return GiftRecord(
        id=GiftId(row[0]),
        giver_id=row[1],
        fund_id=row[2],
        schedule_id=row[3],
        due_date=row[4],
        provider_account_id=ProviderAccountId(row[5]),
        amount_cents=Cents(row[6]),
        fee_cover_cents=Cents(row[7]),
        total_cents=Cents(row[8]),
        method_kind=None if row[9] is None else MethodKind(row[9]),
        payment_method_id=row[10],
        status=GiftStatus(row[11]),
        checkout_ref=row[12],
        payment_ref=row[13],
        next_attempt_on=row[14],
        effective_date=row[15],
        created_at=row[16],
    )


_ATTEMPT_SELECT = (
    "select id, gift_id, attempt_no, kind, provider_account_id, amount_cents, idempotency_key,"
    " status, checkout_ref, payment_ref, failure_code, started_at, finished_at,"
    " next_check_at, check_count, needs_person from gift_attempts where id = %s"
)


def _attempt(row: tuple[Any, ...]) -> AttemptRecord:
    return AttemptRecord(
        id=AttemptId(row[0]),
        gift_id=GiftId(row[1]),
        attempt_no=row[2],
        kind=AttemptKind(row[3]),
        provider_account_id=ProviderAccountId(row[4]),
        amount_cents=Cents(row[5]),
        idempotency_key=row[6],
        status=AttemptStatus(row[7]),
        checkout_ref=row[8],
        payment_ref=row[9],
        failure_code=None if row[10] is None else FailureCode(row[10]),
        started_at=row[11],
        finished_at=row[12],
        next_check_at=row[13],
        check_count=row[14],
        needs_person=row[15],
    )


class DbLedger:
    """The ``LedgerApi`` functions P07 calls, on the real tables (module docstring)."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def get_gift(self, conn: Conn, gift_id: GiftId) -> GiftRecord:
        row = conn.execute(_GIFT_SELECT + "id = %s", (gift_id,))
        found = row.fetchone()
        if found is None:
            raise NotFound("no such gift")
        return _gift(found)

    def gift_by_payment_ref(self, conn: Conn, payment_ref: str) -> GiftRecord | None:
        row = conn.execute(_GIFT_SELECT + "payment_ref = %s", (payment_ref,)).fetchone()
        return None if row is None else _gift(row)

    def move_gift(
        self,
        conn: Conn,
        gift_id: GiftId,
        to: GiftStatus,
        *,
        reason: Any,
        at: datetime,
        zone: str,
        attempt_id: AttemptId | None = None,
        provider_event_id: str | None = None,
        payment: PaymentFacts | None = None,
    ) -> GiftRecord:
        self.calls.append(f"move_gift:{to.value}")
        row = conn.execute(
            "select tenant_id, status from gifts where id = %s for update", (gift_id,)
        ).fetchone()
        if row is None:
            raise NotFound("no such gift")
        tenant_id, current = row[0], GiftStatus(row[1])
        if current is to:
            return self.get_gift(conn, gift_id)
        if not gift_transition_allowed(current, to):
            raise Conflict("that gift move is not allowed")
        if to is GiftStatus.SUCCEEDED and payment is None:
            raise Conflict("a gift succeeds only with its payment")
        try:
            conn.execute(
                "insert into gift_events (tenant_id, gift_id, from_status, to_status,"
                " occurred_at, reason_code, attempt_id, provider_event_id)"
                " values (%s, %s, %s, %s, %s, %s, %s, %s)",
                (tenant_id, gift_id, current, to, at, reason, attempt_id, provider_event_id),
            )
            if payment is not None and to is GiftStatus.SUCCEEDED:
                card = payment.method_kind is MethodKind.CARD
                conn.execute(
                    "update gifts set status = %s, succeeded_at = %s, effective_date = %s,"
                    " payment_ref = %s, method_kind = %s, funding = %s, card_brand = %s,"
                    " updated_at = %s where id = %s",
                    (
                        to,
                        at,
                        effective_date_for(payment.method_kind, payment.payment_created_at, at,
                                           zone),
                        payment.payment_ref,
                        payment.method_kind,
                        payment.funding if card else None,
                        payment.card_brand if card else None,
                        at,
                        gift_id,
                    ),
                )  # fmt: skip
            else:
                conn.execute(
                    "update gifts set status = %s, updated_at = %s where id = %s",
                    (to, at, gift_id),
                )
        except psycopg.Error as exc:
            raise Conflict("the database refused the gift move") from exc
        return self.get_gift(conn, gift_id)

    def finish_attempt(
        self, conn: Conn, attempt_id: AttemptId, outcome: AttemptOutcome, *, at: datetime
    ) -> AttemptRecord:
        self.calls.append(f"finish_attempt:{outcome.status.value}")
        row = conn.execute(
            "select status from gift_attempts where id = %s for update", (attempt_id,)
        ).fetchone()
        if row is None:
            raise NotFound("no such attempt")
        # The status machine is left to the database's trigger, so a refused move leaves the
        # transaction aborted, as a ledger that relies on the database would.
        finished = None if outcome.status in OPEN_ATTEMPT_STATUSES else at
        try:
            conn.execute(
                "update gift_attempts set status = %s, payment_ref = %s, failure_code = %s,"
                " processor_code = %s, finished_at = %s where id = %s",
                (
                    outcome.status,
                    outcome.payment_ref,
                    outcome.failure_code,
                    outcome.processor_code,
                    finished,
                    attempt_id,
                ),
            )
        except psycopg.Error as exc:
            raise Conflict("the database refused the attempt move") from exc
        found = conn.execute(_ATTEMPT_SELECT, (attempt_id,)).fetchone()
        assert found is not None
        return _attempt(found)

    def set_next_attempt(
        self, conn: Conn, gift_id: GiftId, on: date | None, *, at: object = None
    ) -> None:
        self.calls.append("set_next_attempt")
        conn.execute("update gifts set next_attempt_on = %s where id = %s", (on, gift_id))

    def record_adjustment(
        self,
        conn: Conn,
        gift_id: GiftId,
        *,
        kind: Any,
        amount_cents: int,
        processor_ref: str,
        occurred_at: datetime,
        zone: str,
        at: datetime,
    ) -> AdjustmentId | None:
        self.calls.append(f"record_adjustment:{kind.value}")
        try:
            row = conn.execute(
                "insert into adjustments (tenant_id, gift_id, kind, amount_cents,"
                " processor_ref, occurred_at, recorded_at, effective_date)"
                " select tenant_id, id, %s, %s, %s, %s, %s, %s from gifts where id = %s"
                " on conflict (tenant_id, kind, processor_ref) do nothing returning id",
                (
                    kind,
                    amount_cents,
                    processor_ref,
                    occurred_at,
                    at,
                    local_date(occurred_at, zone),
                    gift_id,
                ),
            ).fetchone()
        except psycopg.Error as exc:
            raise Conflict("the database refused the adjustment") from exc
        return None if row is None else AdjustmentId(row[0])

    def record_unmatched_payment(
        self,
        conn: Conn,
        *,
        provider_account_id: ProviderAccountId,
        payment_ref: str,
        amount_cents: int,
        claimed_gift_id: GiftId | None,
        reason: Any,
        at: datetime,
    ) -> bool:
        self.calls.append(f"record_unmatched_payment:{reason.value}")
        row = conn.execute(
            "insert into unmatched_payments (tenant_id, provider_account_id, payment_ref,"
            " amount_cents, claimed_gift_id, reason_code, seen_at)"
            " select tenant_id, id, %s, %s, %s, %s, %s from provider_accounts where id = %s"
            " on conflict (tenant_id, payment_ref) do nothing returning id",
            (payment_ref, amount_cents, claimed_gift_id, reason, at, provider_account_id),
        ).fetchone()
        return row is not None


# --- Checkout (P05's completion path, reduced) ----------------------------------------------


class FakeCheckout:
    """Completes a checkout the way P05 will: from the fetched result, idempotently."""

    def __init__(self, ledger: DbLedger, processors: FakeFactory) -> None:
        self.ledger = ledger
        self.processors = processors
        self.calls: list[str] = []

    def complete_checkout(self, conn: Conn, result: CheckoutResult, *, at: datetime) -> Completed:
        self.calls.append(f"{result.checkout_ref}:{result.status.value}")
        gift = self.ledger.get_gift(conn, GiftId(uuid.UUID(result.reference)))
        if gift.status is not GiftStatus.PENDING:
            return Completed(gift_id=gift.id, schedule_id=None, already=True)
        attempt = conn.execute(
            "select id from gift_attempts where gift_id = %s and status = 'started'", (gift.id,)
        ).fetchone()
        assert attempt is not None
        attempt_id = AttemptId(attempt[0])
        if result.status is CheckoutStatus.EXPIRED:
            self.ledger.finish_attempt(
                conn, attempt_id, AttemptOutcome(AttemptStatus.EXPIRED), at=at
            )
            self.ledger.move_gift(conn, gift.id, GiftStatus.CANCELLED, reason="checkout_expired",
                                  at=at, zone=ZONE, attempt_id=attempt_id)  # fmt: skip
            return Completed(gift_id=gift.id, schedule_id=None, already=False)
        assert result.payment_ref is not None
        processor = self.processors.processors[gift.provider_account_id]
        payment = processor.fetch_payment(result.payment_ref)
        if payment.status is PaymentStatus.SUCCEEDED:
            to, status = GiftStatus.SUCCEEDED, AttemptStatus.SUCCEEDED
        else:
            to, status = GiftStatus.PROCESSING, AttemptStatus.PROCESSING
        self.ledger.finish_attempt(
            conn, attempt_id, AttemptOutcome(status, payment_ref=payment.payment_ref), at=at
        )
        facts = PaymentFacts(
            payment_ref=payment.payment_ref,
            method_kind=payment.method_kind or MethodKind.CARD,
            payment_created_at=payment.created_at,
            succeeded_at=payment.succeeded_at or payment.created_at,
            amount_cents=payment.amount_cents,
        )
        self.ledger.move_gift(conn, gift.id, to, reason="payment_succeeded", at=at, zone=ZONE,
                              attempt_id=attempt_id, payment=facts)  # fmt: skip
        return Completed(gift_id=gift.id, schedule_id=None, already=False)


# --- Spies ----------------------------------------------------------------------------------


@dataclass
class Email:
    kind: str
    recipient: Any
    params: dict[str, Any]


@dataclass
class SpyOutbox:
    """``enqueue_email``: checks parameters exactly as P11 will and de-duplicates."""

    emails: list[Email] = field(default_factory=list)
    keys: set[str] = field(default_factory=set)

    def __call__(
        self,
        conn: Conn,
        *,
        kind: Any,
        recipient: Any,
        params: Mapping[str, Any],
        vault: Any,
        at: datetime,
        send_after: datetime | None = None,
    ) -> Any:
        check_params(kind, params)
        key = dedupe_key_for(kind, params)
        if key in self.keys:
            return None
        self.keys.add(key)
        self.emails.append(Email(kind.value, recipient, dict(params)))
        return uuid.uuid4()

    def kinds(self) -> list[str]:
        return [e.kind for e in self.emails]


@dataclass
class SpyGivers:
    blocked: list[PaymentMethodId] = field(default_factory=list)

    def set_payment_method_status(
        self, conn: Conn, method_id: PaymentMethodId, status: Any, *, at: datetime
    ) -> Any:
        self.blocked.append(method_id)


@dataclass
class SpyReconcile:
    observed: list[str] = field(default_factory=list)

    def observe_payment_fee(self, conn: Conn, payment: PaymentState, *, at: datetime) -> None:
        self.observed.append(payment.payment_ref)


@dataclass
class SpyTenancy:
    reads: int = 0

    def get_settings(self, conn: Conn) -> TenantSettings:
        self.reads += 1
        row = conn.execute("select tenant_id from tenant_settings").fetchone()
        assert row is not None
        return TenantSettings(
            tenant_id=TenantId(row[0]),
            time_zone=ZONE,
            profile=church_profile(1),
            policy=ChurchPolicy(),
            features=Features(),
            fee_rates=FeeRates(),
            limits=Limits(),
            giving_enabled=True,
            recurring_paused=False,
            updated_at=datetime(2026, 12, 1, tzinfo=UTC),
        )
