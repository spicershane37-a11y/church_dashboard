# SPDX-License-Identifier: AGPL-3.0-or-later
"""Deposits, month sign-off, the self-check and the nonprofit rate check: what P08
(``giving.reconcile``) provides (ENGINEERING-STANDARDS M7; PLAN part 3; review B1, H4).

**Ownership.** P08 is the only writer of ``payouts``, ``payout_lines``, ``month_signoffs`` and
``rate_check``. The database keeps a signed month's payouts frozen and takes one per-church
lock for payouts and sign-off (``LockName.PAYOUTS``), so P08 needs no lock of its own for
that; pulling payouts runs under ``LockName.PAYOUT_PULL``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import TYPE_CHECKING, Final, Protocol

from giving.contracts.provider import PayoutLineCategory
from giving.core.ids import FundId, GiftId, GiverId, PayoutId, PayoutLineId
from giving.core.money import SignedCents

if TYPE_CHECKING:
    from uuid import UUID

    from giving.contracts.authz import Principal
    from giving.contracts.provider import PaymentState
    from giving.contracts.reasons import LineAcknowledgement
    from giving.contracts.settings import FeeRate, RateCheck
    from giving.core.ids import TenantId, UserId
    from giving.db.pool import Conn


RATE_CHECK_MIN_CENTS: Final = 500
"""A gift under this is never "clean" for verifying the rate (decision 9)."""


@dataclass(frozen=True, slots=True)
class DepositLine:
    """One payout line as ``authz`` reads it: never shown as is except to the steward."""

    line_id: PayoutLineId
    category: PayoutLineCategory
    gross_cents: SignedCents
    fee_cents: SignedCents
    net_cents: SignedCents
    fund_id: FundId | None
    giver_id: GiverId | None
    acknowledged: bool


@dataclass(frozen=True, slots=True)
class PayoutListing:
    """One deposit in the officers' list (join note item 7): the bank deposit's own date,
    amount and states; never anyone's gift."""

    id: PayoutId
    arrival_date: date
    amount_cents: SignedCents
    processor_status: str
    reconcile_status: str


@dataclass(frozen=True, slots=True)
class MonthSignoff:
    """One person's sign-off of one month (the church export, fix-round-2 C5): the month,
    who (a church user's id) and when; not the totals it recorded."""

    month: date
    signed_by: UserId
    signed_at: datetime


@dataclass(frozen=True, slots=True)
class LineToExplain:
    """A processor line of a payout still waiting to be explained that is **no giver's**
    (``NOT_A_GIFT``: reserves, the processor's adjustments, re-sent payouts, lump fees). A
    charge, refund, dispute or return line is one giver's money and is never listed
    (decision 13): only the steward sees those, through ``DepositsApi.deposit_lines``."""

    id: PayoutLineId
    payout_id: PayoutId
    category: PayoutLineCategory
    net_cents: SignedCents


@dataclass(frozen=True, slots=True)
class UnmatchedLine:
    """A deposit line holding a payment no gift's, waiting for the steward
    (``ReconcileApi.unmatched_line``): the processor's payment reference and the gift the
    payment named, if any (its money is held for a person, fix-round-3 item 1)."""

    payment_ref: str
    claimed_gift_id: GiftId | None


@dataclass(frozen=True, slots=True)
class ChangeToExplain:
    """A payout whose status changed after its month was signed, not yet acknowledged
    (decision 8)."""

    id: UUID
    payout_id: PayoutId
    from_status: str
    to_status: str


NOT_A_GIFT: Final = frozenset(
    {
        PayoutLineCategory.ADJUSTMENT,
        PayoutLineCategory.RESERVE,
        PayoutLineCategory.PAYOUT_REVERSAL,
        PayoutLineCategory.FEE,
        PayoutLineCategory.OTHER,
    }
)
"""Line categories that are the processor's own, never one giver's gift or correction."""


class ReconcileApi(Protocol):
    """P08. Errors: ``Conflict`` (a month that cannot be signed), ``InvalidInput``."""

    def get_rate_check(self, conn: Conn) -> RateCheck:
        """The church's rate state, for ``contracts.settings.fee_rate_for`` (P05)."""
        ...

    def record_rate_decision(
        self, conn: Conn, *, entered_card_rate: FeeRate, approved_on: date, at: datetime
    ) -> RateCheck:
        """The officer pressed "Stripe said yes" (PLAN 3.2 step 1). Locks the ``rate_check``
        row (``select ... for update``) before reading it (decision 9, review F3)."""
        ...

    def record_rate_applied(self, conn: Conn, *, applied_on: date, at: datetime) -> RateCheck:
        """The officer applied for the nonprofit rate: ``not_applied -> applied``
        (contract-gaps 35). Locks the row."""
        ...

    def observe_payment_fee(self, conn: Conn, payment: PaymentState, *, at: datetime) -> None:
        """Judge one card payment for the rate check (PLAN 3.2 step 2). Called by P07 when a
        payment's fee is known. Never reads a zero fee as free. Locks the ``rate_check`` row
        first (decision 9). Counts a payment once: it inserts ``rate_check_payments``
        ``(tenant_id, payment_ref)`` and counts only a new row (contract-gaps 32). A gift under
        ``RATE_CHECK_MIN_CENTS`` is never clean, nor one made on or before the approval day,
        nor one whose fee is the same at both rates (review F9, F10)."""
        ...

    def pull_payouts(self, tenant_id: TenantId, *, since: date) -> int:
        """Fetch payouts and their lines from **every non-pending account**
        (``ProviderFactory.accounts_to_visit``), match each line to a gift or adjustment, and
        mark each payout matched or mismatched to the cent (officer alert when a verdict
        changes, not every day). Returns how many payouts were recorded or re-checked.

        Matching rules (decision 8): a charge line's gross equals its gift's total and its net
        equals gross less fee; a resolved unmatched payment explains exactly one charge line of
        its own amount, once; a ``payout_reversal`` line is explained by a recorded failed
        payout of that reference and amount; any other line the books cannot explain keeps
        the payout ``mismatch`` until acknowledged. A payout whose processor status changes
        after its month was signed raises ``AlertCode.PAYOUT_REOPENED`` and is recorded
        (``payout.reopened`` audit entry); the month is not silently left as it was. Fetches
        run with no transaction open (R5); each payout in its own transaction (R2)."""
        ...

    def acknowledge_line(
        self,
        conn: Conn,
        line_id: PayoutLineId,
        *,
        code: LineAcknowledgement,
        note_sealed: bytes,
        by: Principal,
        at: datetime,
    ) -> None:
        """An officer explains a processor line the books cannot (decision 8): the code, the
        officer's sealed note (``SealPurpose.AUDIT_REASON_NOTE``) and who (``by``, a church
        user of this church), once; then the payout is matched again. The caller had
        ``decide`` allow ``ACKNOWLEDGE_DEPOSIT_LINE`` for ``by`` (officer, fresh code) and
        calls ``decide`` itself, not ``Guard.require``: **reconcile writes the
        ``acknowledge_deposit_line`` audit entry**, in the same transaction (lead decision at
        the integration). The database refuses it in a signed month."""
        ...

    def acknowledge_status_change(
        self,
        conn: Conn,
        change_id: UUID,
        *,
        code: LineAcknowledgement,
        note_sealed: bytes,
        by: Principal,
        at: datetime,
    ) -> PayoutId:
        """An officer answers a signed month's payout that changed status afterwards
        (``payout_status_changes``, decision 8): the code, the sealed note and who, once;
        returns the payout. ``NotFound`` for no such change still unanswered. Decided as
        ``ACKNOWLEDGE_DEPOSIT_LINE`` (the caller, with ``decide``); reconcile writes the
        ``payout.status_change_acknowledged`` audit entry in the same transaction."""
        ...

    def deposit_lines(self, conn: Conn, payout_id: PayoutId) -> list[DepositLine]:
        """One payout's lines with the fund and giver each belongs to, for ``authz``'s
        ``DepositsApi`` only (which sums them by fund and never shows them to anyone but the
        steward)."""
        ...

    def list_payouts(self, conn: Conn, *, limit: int = 100) -> list[PayoutListing]:
        """The church's deposits, newest first (the deposits screen; ``VIEW_DEPOSITS``)."""
        ...

    def signoffs(self, conn: Conn) -> list[MonthSignoff]:
        """Every month sign-off of the church, oldest month first (the church export)."""
        ...

    def unmatched_line(
        self, conn: Conn, payout_id: PayoutId, line_id: PayoutLineId
    ) -> UnmatchedLine:
        """The steward is about to explain one payment no gift's (fix-round-3 item 4): the
        charge line ``line_id`` of ``payout_id`` whose payment is an open unmatched payment.
        ``NotFound`` for any other line (another payout's, a gift's, one explained already);
        ``Conflict`` while the payout's stored verdict is not what its rows show (pull it
        again first). Reads only; ``recheck_payout`` after the ledger records the decision."""
        ...

    def recheck_payout(self, conn: Conn, payout_id: PayoutId, *, at: datetime) -> None:
        """Work the payout's verdict out again from the rows and store it (after an
        unmatched payment on it was explained): ``matched`` once every line is."""
        ...

    def lines_to_explain(self, conn: Conn) -> list[LineToExplain]:
        """``LineToExplain`` rows of mismatched payouts not yet acknowledged, oldest first
        (the explain screen; ``ACKNOWLEDGE_DEPOSIT_LINE``)."""
        ...

    def changes_to_explain(self, conn: Conn) -> list[ChangeToExplain]:
        """Payout status changes not yet acknowledged, oldest first."""
        ...

    def sign_off_month(self, conn: Conn, month: date, *, by: UserId, at: datetime) -> int:
        """Record one person's sign-off of ``month`` (its first day) with its totals;
        returns how many have signed. The database refuses while any payout of the month
        is pending or mismatched. Refuses (``Conflict``) unless a payout pull finished after
        the month ended plus the settle days (review F5), and takes the payouts lock before
        reading the totals (review F6)."""
        ...

    def self_check(self, tenant_id: TenantId) -> bool:
        """The ledger against itself and against the processor (M7); alerts on failure. Also
        counts: gifts whose corrections add up to more than the gift (review ledger M6),
        ``provider_events`` that ended ``failed``, and items set aside in ``stuck_items``
        (R1). Visits every non-pending account."""
        ...
