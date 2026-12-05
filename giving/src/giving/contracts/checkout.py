# SPDX-License-Identifier: AGPL-3.0-or-later
"""Starting and completing gifts on the processor's hosted page: what P05
(``giving.checkout``) provides (review B1, B5, H7, H8, M9).

**One completion path.** The giver's return to our success page (I1) and the processor's
event (P07) both call ``complete_checkout`` with the result **fetched from the processor**
(never the return URL's word). It is idempotent: whichever comes second finds the work
done and changes nothing. A second payment for a gift that already has one (two tabs) is
recorded in ``unmatched_payments`` and the officers are alerted.

**Who records what.** P05 writes the attempt row (kind ``checkout``) before creating the
page; records the authorization the giver accepted, with the exact text rendered, through
``LedgerApi.record_authorization``; stores the processor customer on the giver
(``GiversApi.set_customer_ref``); saves the method (``GiversApi.save_payment_method``);
moves the gift through ``LedgerApi.move_gift``; and queues the receipt or schedule
confirmation with ``enqueue_email``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import TYPE_CHECKING, Protocol

from giving.contracts.ledger import Cadence
from giving.contracts.provider import MethodKind
from giving.core.errors import InvalidInput
from giving.core.money import Cents

if TYPE_CHECKING:
    from giving.contracts.provider import CheckoutRedirect, CheckoutResult
    from giving.core.ids import FundId, GiftId, ScheduleId
    from giving.db.pool import Conn


@dataclass(frozen=True, slots=True)
class GiftRequest:
    """What the giver asked for on our page. ``method_kind`` is required when
    ``cover_fee`` is chosen (the giver picks bank or card on our page first, review H7);
    otherwise ``None`` offers every method the church allows. For a recurring gift,
    ``cadence`` and ``start_date`` (a date in the church's time zone; today means "take the
    first gift now") are set together."""

    fund_id: FundId
    amount_cents: Cents
    email: str
    name: str
    cover_fee: bool = False
    method_kind: MethodKind | None = None
    cadence: Cadence | None = None
    start_date: date | None = None

    def __post_init__(self) -> None:
        if self.cover_fee and self.method_kind is None:
            raise InvalidInput("covering the fee needs the one method it is worked out for")
        if (self.cadence is None) != (self.start_date is None):
            raise InvalidInput("a recurring gift has both a cadence and a start date")

    def __repr__(self) -> str:
        return f"GiftRequest(fund_id={self.fund_id}, <hidden>)"


@dataclass(frozen=True, slots=True)
class Completed:
    """What ``complete_checkout`` found or did. ``already`` is true when an earlier call
    had already completed it."""

    gift_id: GiftId | None
    schedule_id: ScheduleId | None
    already: bool


class CheckoutApi(Protocol):
    """P05. Built with the pool, ``ProviderFactory``, ``Clock``, ``KeyVault`` and the other
    packages' APIs. Errors: ``SwitchedOff``, ``InvalidInput`` (limits, features),
    ``Conflict``."""

    def start(self, conn: Conn, request: GiftRequest, *, at: datetime) -> CheckoutRedirect:
        """Validate on the server (``require_giving_enabled``, ``Limits.allows``,
        ``Features``), find or create the giver, create the gift (and the pending schedule
        and first gift for a recurring gift), write the attempt, and create the page."""
        ...

    def complete_checkout(self, conn: Conn, result: CheckoutResult, *, at: datetime) -> Completed:
        """Apply a fetched ``CheckoutResult``: complete, expired, or still open (nothing)."""
        ...

    def expire_abandoned(self, conn: Conn, *, at: datetime) -> int:
        """Cancel gifts (``checkout_expired``) and schedules whose page has expired."""
        ...
