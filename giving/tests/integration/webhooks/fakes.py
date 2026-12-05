# SPDX-License-Identifier: AGPL-3.0-or-later
"""What P07's own tests are built from (R6: the real neighbour wherever it exists).

* ``FakeProcessor``: a tiny in-memory processor for one account, so a test can put any
  object state there. It holds the **current** state of each object, signs each event it
  emits with the account's secret (HMAC-SHA256 over ``"<t>." + body``, header
  ``Fake-Signature: t=<unix>,v1=<hex>``, five minutes' tolerance), and lists every event it
  emitted for the catch-up job. An object it does not have is ``ObjectGone``, as
  ``contracts.provider`` says. P04's real ``FakeProvider`` is used in
  ``test_webhooks_real_stack.py``.
* ``FakeFactory``: ``verifier_for_account`` and ``provider_for_account``, finding the account
  **through the church's own transaction** (so row-level security is really exercised). It
  counts each key opening (``opened``), which P04's factory audits.
* ``ContractLedger``: **P03's real ``Ledger``**, with only what its fix adds stood in exactly as
  ``contracts.ledger`` says (``get_attempt``, ``latest_attempt``; ``record_unmatched_payment``
  returning the row's id; ``move_gift``'s refusals of a payment of another amount, of another
  payment while the gift has one, and of success while another attempt is open; a correction
  beyond what is left of the gift).
* ``ContractGivers``: **P02's real ``Givers``** with ``payment_method_by_ref`` stood in.
* The scheduler and tenancy are **the real ``Scheduler`` and ``Tenancy``** (built in
  ``conftest.py``).
* ``FakeCheckout``: P05's one completion path, reduced to moving the gift and its attempt
  with the reasons the real ledger accepts (review F14).
* ``SpyOutbox`` checks parameters and de-duplicates as P11 does; ``SpyReconcile`` refuses
  anything but a card payment (``ReconcileApi.observe_payment_fee`` judges card payments).

Fake data only: ``rk_test_FAKE``, ``whsec_FAKE``, ``pi_FAKE`` ...
"""

from __future__ import annotations

import hashlib
import hmac
import itertools
import json
import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from giving.contracts.checkout import Completed
from giving.contracts.email import check_params, dedupe_key_for
from giving.contracts.givers import PaymentMethodRecord
from giving.contracts.ledger import (
    OPEN_ATTEMPT_STATUSES,
    AdjustmentKind,
    AttemptKind,
    AttemptOutcome,
    AttemptRecord,
    AttemptStatus,
    GiftStatus,
    PaymentFacts,
)
from giving.contracts.provider import (
    BoundProvider,
    CheckoutMode,
    CheckoutResult,
    CheckoutStatus,
    CursorExpired,
    MethodKind,
    ObjectGone,
    PaymentState,
    PaymentStatus,
    ProviderEvent,
    ProviderObject,
    ProviderObjectKind,
    ProviderUnavailable,
    WebhookRejected,
)
from giving.contracts.reasons import GiftEventReason, UnmatchedReason
from giving.contracts.states import ProcessorName, ProviderMode
from giving.core.clock import FakeClock
from giving.core.errors import ConfigError, Conflict, InvalidInput, NotFound
from giving.core.ids import (
    AdjustmentId,
    AttemptId,
    GiftId,
    ProviderAccountId,
    TenantId,
    UnmatchedPaymentId,
)
from giving.core.money import Cents, SignedCents
from giving.db.pool import Conn
from giving.givers import Givers
from giving.ledger import Ledger
from giving.ledger import repository as ledger_sql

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
        self.unreachable: set[str] = set()  # objects whose fetch fails for now
        self.listing_fails = False
        self.cursor_expired = False
        self.wrong_object: ProviderObject | None = None
        self.on_fetch: Callable[[], None] | None = None  # runs while the processor "answers"

    # Setting state and emitting events.

    def put(self, obj: ProviderObject) -> None:
        self.objects[obj.ref] = obj

    def emit(
        self, type_: str, obj: ProviderObject, *, livemode: bool | None = None, extra: Any = None
    ) -> Delivery:
        """Set ``obj`` as the current state and produce a signed event about it."""
        self.put(obj)
        return self.announce(type_, obj.kind, obj.ref, livemode=livemode, extra=extra)

    def announce(
        self,
        type_: str,
        kind: ProviderObjectKind,
        object_ref: str | None,
        *,
        livemode: bool | None = None,
        extra: Any = None,
    ) -> Delivery:
        """A signed event about whatever the processor has (or no longer has) under
        ``object_ref``; ``None``: an event whose object has no id (``object_ref`` is the
        event's own id, as ``contracts.provider`` says)."""
        event_id = f"evt_FAKE{next(_event_numbers):06d}"
        event = ProviderEvent(
            event_id=event_id,
            type=type_,
            object_kind=kind,
            object_ref=object_ref or event_id,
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

    # PaymentProvider / WebhookVerifier (only what P07 uses).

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
        if self.on_fetch is not None:
            self.on_fetch()
        if self.down or event.object_ref in self.unreachable:
            raise ProviderUnavailable("down")
        if self.wrong_object is not None:
            return self.wrong_object
        return self._object(event.object_ref)

    def fetch_payment(self, ref_: str) -> PaymentState:
        self.fetches.append(ref_)
        if self.down:
            raise ProviderUnavailable("down")
        payment = self._object(ref_).payment
        if payment is None:
            raise ObjectGone("not a payment")
        return payment

    def fetch_checkout(self, ref_: str) -> CheckoutResult:
        self.fetches.append(ref_)
        checkout = self._object(ref_).checkout
        if checkout is None:
            raise ObjectGone("not a checkout")
        return checkout

    def list_events_since(self, cursor: str | None) -> Iterable[ProviderEvent]:
        if self.listing_fails:
            raise ProviderUnavailable("down")
        ids = [e.event_id for e in self.events]
        if cursor is not None and (self.cursor_expired or cursor not in ids):
            raise CursorExpired("the processor no longer keeps that event")
        start = 0 if cursor is None else ids.index(cursor) + 1
        return list(self.events[start:])

    def _object(self, ref_: str) -> ProviderObject:
        found = self.objects.get(ref_)
        if found is None:
            raise ObjectGone("no such object at the processor")
        return found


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
    """A payment as the processor reports it; a succeeded one says when the money was
    taken (``PaymentState.succeeded_at``, decision 1) unless the test says otherwise."""
    if status is PaymentStatus.SUCCEEDED:
        more.setdefault("succeeded_at", created_at + timedelta(seconds=2))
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
    if changes.get("status") is PaymentStatus.SUCCEEDED and obj.payment.succeeded_at is None:
        changes.setdefault("succeeded_at", obj.payment.created_at + timedelta(seconds=2))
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
    """``ProviderFactory``'s two webhook members over a registry of ``FakeProcessor``s."""

    def __init__(self) -> None:
        self.processors: dict[ProviderAccountId, FakeProcessor] = {}
        self.opened: list[ProviderAccountId] = []
        self.broken: set[ProviderAccountId] = set()

    def _row(self, conn: Conn, account_id: ProviderAccountId) -> tuple[Any, ...]:
        # No tenant filter here on purpose: row-level security alone must hide another
        # church's account, as it will for P04's factory.
        row = conn.execute(
            "select processor, mode from provider_accounts where id = %s", (account_id,)
        ).fetchone()
        if row is None:
            raise NotFound("no such processor account")
        return tuple(row)

    def verifier_for_account(
        self, tenant_id: TenantId, conn: Conn, account_id: ProviderAccountId
    ) -> FakeProcessor:
        """Opens only the webhook secret: nothing counted, nothing audited."""
        self._row(conn, account_id)
        return self.processors[account_id]

    def provider_for_account(
        self, tenant_id: TenantId, conn: Conn, account_id: ProviderAccountId
    ) -> BoundProvider:
        """Opens the key to act (P04 audits this)."""
        processor, mode = self._row(conn, account_id)
        if account_id in self.broken:
            raise ConfigError("the account's key cannot be opened")
        self.opened.append(account_id)
        return BoundProvider(
            account_id=account_id,
            processor=ProcessorName(processor),
            mode=ProviderMode(mode),
            provider=self.processors[account_id],  # type: ignore[arg-type]
        )

    def provider_for(self, tenant_id: TenantId, conn: Conn) -> BoundProvider:
        raise AssertionError("webhooks never start anything new")


# --- The ledger: P03's own, with its fix-phase members stood in by the contract ------------

_ATTEMPT = (
    "select id, gift_id, attempt_no, kind, provider_account_id, amount_cents,"
    " idempotency_key, status, checkout_ref, payment_ref, failure_code, started_at,"
    " finished_at, next_check_at, check_count, needs_person from gift_attempts"
)


class ContractLedger(Ledger):
    """The real ``Ledger`` plus the ``LedgerApi`` members and refusals its fix adds, exactly
    as ``contracts.ledger`` states them (module docstring). ``calls`` records what P07
    asked for, in order."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.calls: list[str] = []

    def get_attempt(
        self, conn: Conn, attempt_id: AttemptId, *, for_update: bool = False
    ) -> AttemptRecord:
        lock = " for update" if for_update else ""
        row = conn.execute(_ATTEMPT + " where id = %s" + lock, (attempt_id,)).fetchone()
        if row is None:
            raise NotFound("no such attempt")
        return ledger_sql.attempt_record(row)

    def latest_attempt(
        self, conn: Conn, gift_id: GiftId, *, kind: AttemptKind | None = None
    ) -> AttemptRecord | None:
        row = conn.execute(
            _ATTEMPT + " where gift_id = %s and (%s::text is null or kind = %s)"
            " order by attempt_no desc limit 1",
            (gift_id, None if kind is None else kind.value, None if kind is None else kind.value),
        ).fetchone()
        return None if row is None else ledger_sql.attempt_record(row)

    def move_gift(self, conn: Conn, gift_id: GiftId, to: GiftStatus, **kwargs: Any) -> Any:
        self.calls.append(f"move_gift:{to.value}")
        payment: PaymentFacts | None = kwargs.get("payment")
        gift = self.get_gift(conn, gift_id)
        if payment is not None:
            if gift.payment_ref is not None and gift.payment_ref != payment.payment_ref:
                raise Conflict("the gift already has another payment")
            if to is GiftStatus.SUCCEEDED and payment.amount_cents != gift.total_cents:
                raise Conflict("the payment is not the gift's total")
        attempt_id = kwargs.get("attempt_id")
        if to is GiftStatus.SUCCEEDED and attempt_id is not None and gift.status is not to:
            latest = self.latest_attempt(conn, gift_id)
            if (
                latest is not None
                and latest.id != attempt_id
                and latest.status in OPEN_ATTEMPT_STATUSES
            ):
                raise Conflict("another attempt of the gift is open")
        return super().move_gift(conn, gift_id, to, **kwargs)

    def finish_attempt(
        self, conn: Conn, attempt_id: AttemptId, outcome: AttemptOutcome, *, at: datetime
    ) -> AttemptRecord:
        self.calls.append(f"finish_attempt:{outcome.status.value}")
        return super().finish_attempt(conn, attempt_id, outcome, at=at)

    def record_adjustment(
        self, conn: Conn, gift_id: GiftId, *, kind: AdjustmentKind, **kwargs: Any
    ) -> AdjustmentId | None:
        self.calls.append(f"record_adjustment:{kind.value}")
        amount: SignedCents = kwargs["amount_cents"]
        if amount < 0:
            row = conn.execute(
                "select coalesce(sum(amount_cents), 0) from adjustments where gift_id = %s",
                (gift_id,),
            ).fetchone()
            assert row is not None
            gift = self.get_gift(conn, gift_id)
            known = conn.execute(
                "select 1 from adjustments where kind = %s and processor_ref = %s",
                (kind.value, kwargs["processor_ref"]),
            ).fetchone()
            if known is None and gift.total_cents + int(row[0]) + amount < 0:
                raise Conflict("the corrections would take back more than the gift")
        return super().record_adjustment(conn, gift_id, kind=kind, **kwargs)

    def record_unmatched_payment(  # type: ignore[override]
        self, conn: Conn, *, payment_ref: str, reason: UnmatchedReason, **kwargs: Any
    ) -> UnmatchedPaymentId | None:
        self.calls.append(f"record_unmatched_payment:{reason.value}")
        new = super().record_unmatched_payment(
            conn, payment_ref=payment_ref, reason=reason, **kwargs
        )
        if not new:
            return None
        row = conn.execute(
            "select id from unmatched_payments where payment_ref = %s", (payment_ref,)
        ).fetchone()
        assert row is not None
        return UnmatchedPaymentId(row[0])

    def set_next_attempt(self, conn: Conn, gift_id: GiftId, on: Any, **kwargs: Any) -> None:
        self.calls.append("set_next_attempt")
        super().set_next_attempt(conn, gift_id, on, **kwargs)


class ContractGivers(Givers):
    """The real ``Givers`` plus ``payment_method_by_ref`` as ``contracts.givers`` states it."""

    def payment_method_by_ref(self, conn: Conn, processor_ref: str) -> PaymentMethodRecord | None:
        row = conn.execute(
            "select id from payment_methods where processor_ref = %s", (processor_ref,)
        ).fetchone()
        return None if row is None else self.get_payment_method(conn, row[0])


# --- Checkout (P05's completion path, reduced) ----------------------------------------------


class FakeCheckout:
    """Completes a checkout the way P05 does: from the fetched result, idempotently, with
    the reasons the real ledger accepts."""

    def __init__(self, ledger: ContractLedger, processors: FakeFactory) -> None:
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
            self.ledger.move_gift(conn, gift.id, GiftStatus.CANCELLED,
                                  reason=GiftEventReason.CHECKOUT_EXPIRED, at=at, zone=ZONE,
                                  attempt_id=attempt_id)  # fmt: skip
            return Completed(gift_id=gift.id, schedule_id=None, already=False)
        assert result.payment_ref is not None
        processor = self.processors.processors[gift.provider_account_id]
        payment = processor.fetch_payment(result.payment_ref)
        if payment.status is PaymentStatus.SUCCEEDED:
            to, status = GiftStatus.SUCCEEDED, AttemptStatus.SUCCEEDED
            reason = GiftEventReason.PAYMENT_SUCCEEDED
        else:
            to, status = GiftStatus.PROCESSING, AttemptStatus.PROCESSING
            reason = GiftEventReason.PROCESSOR_ACCEPTED  # review F14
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
        self.ledger.move_gift(conn, gift.id, to, reason=reason, at=at, zone=ZONE,
                              attempt_id=attempt_id,
                              payment=facts if to is GiftStatus.SUCCEEDED else None)  # fmt: skip
        return Completed(gift_id=gift.id, schedule_id=None, already=False)


# --- Spies ----------------------------------------------------------------------------------


@dataclass
class Email:
    kind: str
    recipient: Any
    params: dict[str, Any]


@dataclass
class SpyOutbox:
    """``enqueue_email``: checks parameters exactly as P11 does and de-duplicates."""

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

    def alerts(self) -> list[tuple[str, str]]:
        return [
            (e.params["alert"], e.params["subject_id"])
            for e in self.emails
            if e.kind == "officer_alert"
        ]


@dataclass
class SpyReconcile:
    """``observe_payment_fee`` judges card payments only (``contracts.reconcile``)."""

    observed: list[str] = field(default_factory=list)

    def observe_payment_fee(self, conn: Conn, payment: PaymentState, *, at: datetime) -> None:
        if payment.method_kind is not MethodKind.CARD:
            raise InvalidInput("the rate check judges card payments only")
        self.observed.append(payment.payment_ref)
