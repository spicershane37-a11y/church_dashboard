# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a gift request must satisfy before anything is written or asked of the processor.

Pure functions over the request, the church's settings and "today" in the church's time
zone. The server checks all of this itself; nothing the giver's browser says is trusted
(PLAN 4.1, ENGINEERING-STANDARDS S16). Every refusal is ``InvalidInput`` with a message that
names no person and no amount.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import TYPE_CHECKING, Final

from giving.contracts.ledger import AuthorizationKind, Cadence
from giving.contracts.provider import MethodKind
from giving.core.errors import InvalidInput

if TYPE_CHECKING:
    from giving.contracts.checkout import GiftRequest
    from giving.contracts.tenancy import TenantSettings

CHECKOUT_LIFETIME: Final = timedelta(hours=1)
"""How long a hosted checkout page stays open (``CheckoutRequest.expires_at``). After it, an
unpaid page is expired by the processor and ``expire_abandoned`` asks the processor and
cancels the gift (Stripe allows 30 minutes to 24 hours)."""

SETUP_ABANDONED_AFTER: Final = timedelta(days=4)
"""A set-up-only schedule (start date in the future) whose giver never finished is cancelled
this long after it was made. Its page is not stored anywhere we can ask the processor about
(no column holds a set-up checkout's reference), so we wait well past the page's hour and
past the processor's webhook retries (Stripe: up to three days) before giving up on it."""

MAX_START_AHEAD: Final = timedelta(days=366)
"""A repeating gift may start at most about a year ahead."""

MAX_NAME_LENGTH: Final = 200
MAX_EMAIL_LENGTH: Final = 254
_EMAIL: Final = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,189}\.[^@\s]{2,63}$")


@dataclass(frozen=True, slots=True)
class Anchors:
    """How a schedule's due dates are pinned (``schedules.anchor_*``)."""

    weekday: int | None = None
    day_1: int | None = None
    day_2: int | None = None


@dataclass(frozen=True, slots=True)
class RecurringPlan:
    """A repeating gift, checked: its method (chosen first), cadence, start date in the
    church's time zone, anchors, and whether its first gift is taken now."""

    method_kind: MethodKind
    cadence: Cadence
    start_date: date
    anchors: Anchors
    first_gift_now: bool


@dataclass(frozen=True, slots=True)
class GiftPlan:
    """What the request turns into: the methods offered on the hosted page, and the
    repeating gift (``None`` for a one-time gift)."""

    method_kinds: tuple[MethodKind, ...]
    recurring: RecurringPlan | None


def schedule_anchors(cadence: Cadence, start: date) -> Anchors:
    """The anchors for a schedule starting on ``start`` (its first due date).

    Weekly and every two weeks: ``start``'s weekday. Monthly: ``start``'s day. Twice a
    month: ``start``'s day and the day 15 days from it within a month, smaller first
    (the 1st and 16th, the 10th and 25th, the 2nd and 17th for a start on the 17th).
    ``GiftRequest`` carries one date only, so this is P05's rule (shared with P06's
    ``DueDates`` through the stored anchors; see the hand-back note).
    """
    if cadence in {Cadence.WEEKLY, Cadence.BIWEEKLY}:
        return Anchors(weekday=start.isoweekday())
    if cadence is Cadence.MONTHLY:
        return Anchors(day_1=start.day)
    if start.day <= 16:
        return Anchors(day_1=start.day, day_2=start.day + 15)
    return Anchors(day_1=start.day - 15, day_2=start.day)


def authorization_kind(method: MethodKind) -> AuthorizationKind:
    """The authorization a repeating gift by ``method`` needs."""
    if method is MethodKind.BANK:
        return AuthorizationKind.RECURRING_BANK
    return AuthorizationKind.RECURRING_CARD


def page_description(fund_name: str) -> str:
    """The line on the hosted page: the fund, never a person (``CheckoutRequest``)."""
    return f"Gift to {fund_name.strip()}"


def check_giver_details(name: str, email: str) -> None:
    """A name of 1 to 200 printable characters on one line, and one plausible address."""
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= MAX_NAME_LENGTH:
        raise InvalidInput("the name must be 1 to 200 characters")
    if name != name.strip() or any(ch < " " or ch == "\x7f" for ch in name):
        raise InvalidInput("the name must be one line without surrounding spaces")
    if (
        not isinstance(email, str)
        or len(email) > MAX_EMAIL_LENGTH
        or not _EMAIL.match(email)
        or any(ch < " " or ch == "\x7f" for ch in email)
    ):
        raise InvalidInput("the email address is not valid")


def plan_gift(request: GiftRequest, settings: TenantSettings, today: date) -> GiftPlan:
    """Check ``request`` against the church's limits and features (server side) and say
    what it becomes. ``today`` is the date in the church's time zone."""
    amount: object = request.amount_cents
    if isinstance(amount, bool) or not isinstance(amount, int):
        raise InvalidInput("the amount must be a whole number of cents")
    if not settings.limits.allows(request.amount_cents):
        raise InvalidInput("the amount is outside the church's limits")
    check_giver_details(request.name, request.email)

    features = settings.features
    offered = features.method_kinds()
    if request.method_kind is not None and request.method_kind not in offered:
        raise InvalidInput("the church does not offer that way to give")
    if request.cover_fee and not features.cover_fee:
        raise InvalidInput("the church does not offer covering the fee")
    kinds = offered if request.method_kind is None else (request.method_kind,)

    if request.cadence is None:
        if not features.one_time:
            raise InvalidInput("the church does not offer one-time gifts")
        return GiftPlan(method_kinds=kinds, recurring=None)

    start = request.start_date
    if start is None:  # GiftRequest refuses this; checked again for the type checker
        raise InvalidInput("a repeating gift needs a start date")
    if not features.recurring or request.cadence not in features.cadences:
        raise InvalidInput("the church does not offer that repeating gift")
    if request.method_kind is None:
        # The wording the giver accepts differs for bank and card (PLAN 4.4), and the
        # authorization is recorded before the hosted page, so the method is chosen first.
        raise InvalidInput("a repeating gift needs the way to give chosen first")
    if start < today:
        raise InvalidInput("a repeating gift cannot start in the past")
    if start - today > MAX_START_AHEAD:
        raise InvalidInput("a repeating gift must start within a year")
    return GiftPlan(
        method_kinds=kinds,
        recurring=RecurringPlan(
            method_kind=request.method_kind,
            cadence=request.cadence,
            start_date=start,
            anchors=schedule_anchors(request.cadence, start),
            first_gift_now=start == today,
        ),
    )
