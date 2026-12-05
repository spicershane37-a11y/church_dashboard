# SPDX-License-Identifier: AGPL-3.0-or-later
"""Checkout against the real packages (``tests/fixtures/real_stack.py``, R6): the stack's own
``CheckoutService``, built with the pool, on every real neighbour. (Until the integration this
module rebuilt the service with the pool and added three neighbour members P03 and P04 had not
built yet; both stand-ins are gone.)
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from datetime import date, datetime
from typing import TYPE_CHECKING, Any

from giving.checkout import CheckoutService
from giving.contracts.checkout import GiftRequest
from giving.contracts.ledger import Cadence
from giving.contracts.provider import MethodKind
from giving.core.ids import FundId
from giving.core.money import Cents
from giving.db import tenant_tx
from giving.providers.fake import FakeProvider
from tests.fixtures.factories import giver_email, giver_name
from tests.fixtures.real_stack import ReadyChurch, RealStack, ready_church

if TYPE_CHECKING:
    pass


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
    return Giving(stack=stack, church=church, checkout=stack.checkout, fund_id=fund_id)
