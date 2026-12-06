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
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol

from giving.contracts.ledger import Cadence
from giving.contracts.provider import MethodKind
from giving.core.errors import InvalidInput
from giving.core.money import Cents

if TYPE_CHECKING:
    from giving.contracts.provider import (
        CheckoutRedirect,
        CheckoutResult,
        PaymentMethodState,
        PaymentState,
    )
    from giving.contracts.scheduler import ScheduleChange
    from giving.core.ids import AuthorizationId, FundId, GiftId, GiverId, ScheduleId, TenantId
    from giving.db.pool import Conn


@dataclass(frozen=True, slots=True)
class GiftRequest:
    """What the giver asked for on our page. ``method_kind`` is required when
    ``cover_fee`` is chosen (the giver picks bank or card on our page first, review H7);
    otherwise ``None`` offers every method the church allows. For a recurring gift,
    ``cadence`` and ``start_date`` (a date in the church's time zone; today means "take the
    first gift now") are set together. For twice a month the two anchor days are the start
    date's day and the day 15 later, wrapping past the month's end (contract-gaps 90); P05
    never sends a start date that is not a due date of the rule (review scheduler L3).

    ``shown_text_sha256``: the SHA-256 of the authorization text the giver was shown (our page
    posts it back); ``start`` refuses (``Conflict``, "please review again") when its own
    rendering differs, so the stored authorization is always the text the giver saw (review
    checkout F5). ``None`` only for a one-time card gift, which has no authorization text.

    ``signed_in_giver``: the giver of the session the page was given in, if any (R3 F6). The
    gift is confirmed as theirs at once only when the address belongs to that giver; otherwise
    it is attached to the address as unconfirmed (``ClaimStatus``)."""

    fund_id: FundId
    amount_cents: Cents
    email: str
    name: str
    cover_fee: bool = False
    method_kind: MethodKind | None = None
    cadence: Cadence | None = None
    start_date: date | None = None
    shown_text_sha256: bytes | None = None
    signed_in_giver: GiverId | None = None

    def __post_init__(self) -> None:
        if self.cover_fee and self.method_kind is None:
            raise InvalidInput("covering the fee needs the one method it is worked out for")
        if (self.cadence is None) != (self.start_date is None):
            raise InvalidInput("a recurring gift has both a cadence and a start date")

    def __repr__(self) -> str:
        return f"GiftRequest(fund_id={self.fund_id}, <hidden>)"


@dataclass(frozen=True, slots=True)
class CheckoutReadAhead:
    """What the caller of ``complete_checkout`` already read from the processor with no
    transaction open (R5): the completed page's payment and its saved method (or why the
    method could not be read: the money is recorded whatever the method does)."""

    payment: PaymentState | None = None
    method: PaymentMethodState | None = None
    method_error: str | None = None


@dataclass(frozen=True, slots=True)
class Completed:
    """What ``complete_checkout`` found or did. ``already`` is true exactly when this call
    changed nothing because an earlier one had done it all (review checkout F14)."""

    gift_id: GiftId | None
    schedule_id: ScheduleId | None
    already: bool


class ReturnOutcome(StrEnum):
    """What the public return page may say (review checkout F7): thanks only for
    ``COMPLETED``."""

    COMPLETED = "completed"
    NOT_FINISHED = "not_finished"  # the page is still open or the processor has not said
    NOTHING_TO_DO = "nothing_to_do"  # no such gift, or already final: no processor call made


class CheckoutApi(Protocol):
    """P05. Built with the pool, ``ProviderFactory``, ``Clock``, ``KeyVault`` and the other
    packages' APIs. Errors: ``SwitchedOff``, ``InvalidInput`` (limits, features),
    ``Conflict``."""

    def start(self, tenant_id: TenantId, request: GiftRequest, *, at: datetime) -> CheckoutRedirect:
        """**Two transactions (decision 5, R5).** First, in a ``tenant_tx`` it opens and
        commits: validate on the server (``require_giving_enabled``, ``Limits.allows``,
        ``Features``), find or create the giver, make sure the giver has **one** processor
        customer (created under ``LockName.CUSTOMER`` before any hosted page, so two tabs
        never make two customers), create the gift (and the pending schedule and first gift
        for a recurring gift) and write the attempt. Then, with no transaction open, create
        the page with the attempt's key. Then, in a second ``tenant_tx``, name the page
        (``set_checkout_ref``) and move the gift to ``pending``. A crash between leaves a
        ``created`` gift with a ``started`` checkout attempt, which ``expire_abandoned``
        settles by replaying ``create_checkout`` with the same key. I1 sends the redirect only
        after ``start`` returns."""
        ...

    def complete_checkout(
        self,
        conn: Conn,
        result: CheckoutResult,
        *,
        at: datetime,
        read_ahead: CheckoutReadAhead | None = None,
    ) -> Completed:
        """Apply a fetched ``CheckoutResult``: complete, expired, or still open (nothing).

        **R5:** pass ``read_ahead`` (the page's payment and saved method, read with no
        transaction open) and nothing is asked of the processor inside ``conn``; P07 does.
        Without it the payment and method are read here, inside the caller's transaction.

        **Records the money first (decision 5, R4):** finish the attempt, move the gift,
        queue the receipt; only then, in a savepoint, store the customer, save the method
        and activate the schedule. A refusal there (another customer, giver not active,
        method not ready) is logged by id, alerted to officers, and leaves the schedule
        ``pending_setup``; it never undoes the gift and never raises out. A payment that does
        not fit the gift (amount, method kind, cancelled gift, a second payment) is recorded
        with ``record_unmatched_payment`` **only once it is ``succeeded``**, with an alert.
        Never raises on a payment that took money (review checkout F1, F3)."""
        ...

    def complete_from_return(
        self, tenant_id: TenantId, *, reference: str, checkout_ref: str | None, at: datetime
    ) -> ReturnOutcome:
        """The public return page. Makes no processor call for a gift already final (review
        F6). I1 rate-limits it per address first (``RETURN_PAGE_PER_ADDRESS``).

        **Opens its own transactions (R5)**, like ``start``: a short one to read the gift or
        schedule and bind its account, then the processor is asked with **no transaction
        open**, then a new one records the answer under the completion lock. The caller
        holds no transaction of its own across this call."""
        ...

    def expire_abandoned(self, tenant_id: TenantId, *, at: datetime) -> int:
        """Cancel gifts (``checkout_expired``) and schedules whose page has expired, **each in
        its own transaction** (R2, review F2/F11): one that fails is recorded in
        ``stuck_items``, retried on later sweeps, set aside and alerted after its tries; the
        rest go on. A set-up is cancelled only after asking the processor about its page
        (``SchedulerApi.set_setup_checkout``) and the giver is told (review F8)."""
        ...

    def authorization_text_for_change(
        self, conn: Conn, schedule_id: ScheduleId, change: ScheduleChange, *, at: datetime
    ) -> str:
        """The wording the giver is shown for a change to a schedule (contract-gaps 23)."""
        ...

    def record_change_authorization(
        self,
        conn: Conn,
        schedule_id: ScheduleId,
        change: ScheduleChange,
        *,
        shown_text_sha256: bytes,
        at: datetime,
    ) -> AuthorizationId:
        """Render the change's wording again, refuse if it differs from what was shown, and
        record it (sealed) for the schedule; the caller then calls
        ``SchedulerApi.change_schedule`` with the returned id."""
        ...
