# SPDX-License-Identifier: AGPL-3.0-or-later
"""Checkout against the real packages (``tests/fixtures/real_stack.py``, R6).

``CheckoutService`` now opens its own transactions (``start``, ``expire_abandoned``), so it
needs the pool; the shared ``build_real_stack`` (which P05 may not edit) builds it without
one, so ``checkout_for`` builds it again from the same real neighbours, with the pool.

**Interim neighbours** (fix-phase rule 5). Three contract members P05 now calls are not built
yet by the packages being fixed at the same time: ``LedgerApi.get_attempt`` and
``latest_attempt``, ``record_unmatched_payment`` returning the new row's id (P03), and
``PaymentState.succeeded_at`` from ``FakeProvider.fetch_payment`` (P04). ``interim_neighbours``
adds exactly those, written from the contracts' docstrings and nothing more, on top of the
real classes; every other rule of the real packages applies. Each test that needs them has a
twin on the untouched stack marked ``xfail(strict=True)`` (``NEEDS_NEIGHBOURS``), which the
integrator un-marks once P03 and P04 are merged.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from datetime import date, datetime
from typing import TYPE_CHECKING, Any

import pytest

from giving.checkout import CheckoutService, HttpsReturnUrls, PgCheckoutReads
from giving.contracts.checkout import GiftRequest
from giving.contracts.ledger import AttemptKind, AttemptRecord, Cadence
from giving.contracts.provider import MethodKind, PaymentState, PaymentStatus
from giving.contracts.vault import SealPurpose
from giving.core.errors import NotFound
from giving.core.ids import AttemptId, FundId, GiftId, UnmatchedPaymentId
from giving.core.money import Cents
from giving.db import tenant_tx
from giving.ledger import Ledger
from giving.ledger.repository import attempt_record
from giving.providers.fake import FakeProvider
from giving.vault import seal
from tests.fixtures.factories import giver_email, giver_name, user_email, user_name
from tests.fixtures.real_stack import BASE_URL, ReadyChurch, RealStack, ready_church

if TYPE_CHECKING:
    from giving.db.pool import Conn

NEEDS_NEIGHBOURS = pytest.mark.xfail(
    strict=True,
    reason="needs the ledger fix (latest_attempt, get_attempt, unmatched id) and the providers"
    " fix (PaymentState.succeeded_at)",
)

_ATTEMPT_COLUMNS = (
    "id, gift_id, attempt_no, kind, provider_account_id, amount_cents, idempotency_key,"
    " status, checkout_ref, payment_ref, failure_code, started_at, finished_at,"
    " next_check_at, check_count, needs_person"
)


def _get_attempt(
    self: Ledger, conn: Conn, attempt_id: AttemptId, *, for_update: bool = False
) -> AttemptRecord:
    lock = " for update" if for_update else ""
    sql = f"select {_ATTEMPT_COLUMNS} from gift_attempts where id = %s{lock}"  # noqa: S608
    row = conn.execute(sql, (attempt_id,)).fetchone()
    if row is None:
        raise NotFound("no such attempt")
    return attempt_record(row)


def _latest_attempt(
    self: Ledger, conn: Conn, gift_id: GiftId, *, kind: AttemptKind | None = None
) -> AttemptRecord | None:
    sql = (
        f"select {_ATTEMPT_COLUMNS} from gift_attempts"  # noqa: S608
        " where gift_id = %s and (%s::text is null or kind = %s)"
        " order by attempt_no desc limit 1"
    )
    value = None if kind is None else kind.value
    row = conn.execute(sql, (gift_id, value, value)).fetchone()
    return None if row is None else attempt_record(row)


def interim_neighbours(monkeypatch: pytest.MonkeyPatch) -> None:
    """Add the three missing contract members (module docstring)."""
    if not hasattr(Ledger, "latest_attempt"):
        monkeypatch.setattr(Ledger, "latest_attempt", _latest_attempt, raising=False)
        monkeypatch.setattr(Ledger, "get_attempt", _get_attempt, raising=False)
    original = Ledger.record_unmatched_payment

    def record_unmatched_payment(self: Ledger, conn: Conn, **kw: Any) -> object:
        made = original(self, conn, **kw)
        if not isinstance(made, bool):
            return made
        if not made:
            return None
        row = conn.execute(
            "select id from unmatched_payments where payment_ref = %s", (kw["payment_ref"],)
        ).fetchone()
        assert row is not None
        return UnmatchedPaymentId(row[0])

    monkeypatch.setattr(Ledger, "record_unmatched_payment", record_unmatched_payment)
    fetch = FakeProvider.fetch_payment

    def fetch_payment(self: FakeProvider, ref: str) -> PaymentState:
        state = fetch(self, ref)
        if state.status is not PaymentStatus.SUCCEEDED or state.succeeded_at is not None:
            return state
        # The processor's time of success: a card at its charge, a bank debit when the fake
        # settled it (the shared clock when first seen succeeded).
        seen: dict[str, datetime] = self.__dict__.setdefault("_succeeded_seen", {})
        if state.method_kind is MethodKind.CARD:
            return replace(state, succeeded_at=state.created_at)
        return replace(state, succeeded_at=seen.setdefault(ref, self._clock.now()))

    monkeypatch.setattr(FakeProvider, "fetch_payment", fetch_payment)


def checkout_for(stack: RealStack) -> CheckoutService:
    """``CheckoutService`` on the stack's real neighbours, with the pool (module docstring)."""
    return CheckoutService(
        tenancy=stack.tenancy, givers=stack.givers, ledger=stack.ledger,
        scheduler=stack.scheduler, reconcile=stack.reconciler, providers=stack.factory,
        enqueue_email=stack.outbox, vault=stack.vault, return_urls=HttpsReturnUrls(BASE_URL),
        reads=PgCheckoutReads(), pool=stack.pool,
    )  # fmt: skip


@dataclass
class Giving:
    """One ready church, its fund, the real checkout and the fake processor's controls."""

    stack: RealStack
    church: ReadyChurch
    checkout: CheckoutService
    fund_id: FundId

    @property
    def fake(self) -> FakeProvider:
        return self.stack.fakes.get(self.church.tenant_id, self.church.account_id)

    def now(self) -> datetime:
        return self.stack.clock.now()

    def tx(self) -> Any:
        return tenant_tx(self.stack.pool, self.church.tenant_id)

    def one_time(self, amount: int = 5000, n: int = 1, **changes: Any) -> GiftRequest:
        request = GiftRequest(
            fund_id=self.fund_id, amount_cents=Cents(amount), name=giver_name(n),
            email=giver_email(n),
        )  # fmt: skip
        return replace(request, **changes)

    def recurring(
        self,
        start: date,
        kind: MethodKind = MethodKind.CARD,
        amount: int = 5000,
        n: int = 1,
        cadence: Cadence = Cadence.MONTHLY,
        **changes: Any,
    ) -> GiftRequest:
        request = GiftRequest(
            fund_id=self.fund_id, amount_cents=Cents(amount), name=giver_name(n),
            email=giver_email(n), cadence=cadence, start_date=start, method_kind=kind,
            **changes,
        )  # fmt: skip
        return self.shown(request)

    def shown(self, request: GiftRequest) -> GiftRequest:
        """The request as our page posts it: with the hash of the text it showed."""
        with self.tx() as conn:
            text = self.checkout.authorization_text(conn, request, at=self.now())
        assert text is not None
        return replace(request, shown_text_sha256=hashlib.sha256(text.encode()).digest())

    def rows(self, sql: str, *params: object) -> list[tuple[Any, ...]]:
        with self.tx() as conn:
            return list(conn.execute(sql, params).fetchall())


def giving_for(stack: RealStack) -> Giving:
    church = ready_church(stack)
    with tenant_tx(stack.pool, church.tenant_id) as conn:
        fund_id = stack.ledger.create_fund(
            conn, name="General Fund", description=None, at=stack.clock.now()
        )
        # ``ready_church`` makes the officer with a placeholder sealed identity (its
        # FIX-PHASE(tenancy) note), which the real outbox cannot open to send an officer alert.
        # Seal a real one, as ``AuthService.invite_user`` will (a shared problem in the note).
        identity = json.dumps({"name": user_name(900), "email": user_email(900)}).encode()
        sealed = seal(
            identity, tenant_id=church.tenant_id, purpose=SealPurpose.USER_IDENTITY,
            vault=stack.vault, conn=conn,
        )  # fmt: skip
        conn.execute(
            "update users set identity_sealed = %s where id = %s", (sealed.encode(), church.officer)
        )
    return Giving(stack=stack, church=church, checkout=checkout_for(stack), fund_id=fund_id)
