# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a gift request must satisfy before anything is written or asked of the processor.

Pure functions over the request, the church's settings and "today" in the church's time
zone. The server checks all of this itself; nothing the giver's browser says is trusted
(PLAN 4.1, ENGINEERING-STANDARDS S16). Every refusal is ``InvalidInput`` with a message that
names no person and no amount.
"""

from __future__ import annotations

import re
import unicodedata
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
"""How long a hosted checkout page stays open (``CheckoutRequest.expires_at``), payment and
set-up pages alike. After it, ``expire_abandoned`` asks the processor about the page (its
reference is on the gift, or on the schedule through ``SchedulerApi.set_setup_checkout``)
and applies the answer: completed after all, or expired and cancelled (Stripe allows 30
minutes to 24 hours)."""

REFUSED_CHARACTERS: Final = frozenset({"Cc", "Cf", "Zl", "Zp"})
"""Unicode categories never allowed in a name or an address (review checkout F10): control
characters (C0, C1, DEL), format characters (bidirectional overrides such as U+202E, zero
widths) and the line and paragraph separators. They could break a line of the sealed
authorization or an email, or make one name look like another."""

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
    month: ``start``'s day and the day 15 days from it, wrapping past the month's end,
    smaller first (the 1st and 16th, the 10th and 25th, the 2nd and 17th for a start on the
    17th; contract-gaps 90, written into ``GiftRequest``). ``start`` is always one of the two
    days, so it is a due date of the rule P06 charges by (review scheduler L3).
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


def one_line(text: str) -> bool:
    """Whether ``text`` has no character of a ``REFUSED_CHARACTERS`` category."""
    return not any(unicodedata.category(ch) in REFUSED_CHARACTERS for ch in text)


def check_giver_details(name: str, email: str) -> None:
    """A name of 1 to 200 printable characters on one line, and one plausible address."""
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= MAX_NAME_LENGTH:
        raise InvalidInput("the name must be 1 to 200 characters")
    if name != name.strip() or not one_line(name):
        raise InvalidInput("the name must be one line without surrounding spaces")
    if (
        not isinstance(email, str)
        or len(email) > MAX_EMAIL_LENGTH
        or not _EMAIL.match(email)
        or not one_line(email)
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
