# SPDX-License-Identifier: AGPL-3.0-or-later
"""Deposits, month sign-off, the self-check and the nonprofit rate check: what P08
(``giving.reconcile``) provides (ENGINEERING-STANDARDS M7; PLAN part 3; review B1, H4).

**Ownership.** P08 is the only writer of ``payouts``, ``payout_lines``, ``month_signoffs`` and
``rate_check``. The database keeps a signed month's payouts frozen and takes one per-church
lock for payouts and sign-off (``LockName.PAYOUTS``), so P08 needs no lock of its own for
that; pulling payouts runs under ``LockName.PAYOUT_PULL``.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from giving.contracts.provider import PaymentState
    from giving.contracts.settings import FeeRate, RateCheck
    from giving.core.ids import TenantId, UserId
    from giving.db.pool import Conn


class ReconcileApi(Protocol):
    """P08. Errors: ``Conflict`` (a month that cannot be signed), ``InvalidInput``."""

    def get_rate_check(self, conn: Conn) -> RateCheck:
        """The church's rate state, for ``contracts.settings.fee_rate_for`` (P05)."""
        ...

    def record_rate_decision(
        self, conn: Conn, *, entered_card_rate: FeeRate, approved_on: date, at: datetime
    ) -> RateCheck:
        """The officer pressed "Stripe said yes" (PLAN 3.2 step 1)."""
        ...

    def observe_payment_fee(self, conn: Conn, payment: PaymentState, *, at: datetime) -> None:
        """Judge one card payment for the rate check (PLAN 3.2 step 2). Called by P07 when a
        payment's fee is known. Never reads a zero fee as free."""
        ...

    def pull_payouts(self, tenant_id: TenantId, *, since: date) -> int:
        """Fetch payouts and their lines, match each line to a gift or adjustment, and mark
        each payout matched or mismatched to the cent (officer alert on mismatch)."""
        ...

    def sign_off_month(self, conn: Conn, month: date, *, by: UserId, at: datetime) -> int:
        """Record one person's sign-off of ``month`` (its first day) with its totals;
        returns how many have signed. The database refuses while any payout of the month
        is pending or mismatched."""
        ...

    def self_check(self, tenant_id: TenantId) -> bool:
        """The ledger against itself and against the processor (M7); alerts on failure."""
        ...
