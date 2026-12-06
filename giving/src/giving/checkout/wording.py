# SPDX-License-Identifier: AGPL-3.0-or-later
"""The authorization a giver accepts for a repeating gift (PLAN 4.2, 4.4), as one pure function.

``render_authorization(terms)`` is **the only code that makes the wording**. Our page shows
its output (``CheckoutService.authorization_text``) in the authorization box, and
``CheckoutService.start`` records the same output, byte for byte, with
``LedgerApi.record_authorization`` when the giver presses ``AGREE_BUTTON``. Both call it with
the same ``AuthorizationTerms`` built from the same request, settings and date, so what is
stored is what was shown (BUILD P05).

**Every wording here is a DRAFT** (BUILD.md "What this build is not"): it is based on the
drafts for the attorney in PLAN 4.4 and starts with a line that says so. Changing a word
means a new ``WORDING_VERSIONS`` entry, so a stored authorization always names the wording
it was rendered from.

The giver's bank name, card brand and last four digits are not known until the processor's
hosted page has been used, which is after the giver accepts on our page, so the drafts say
"the bank account (card) I choose on the next page" instead (a departure from PLAN 4.4,
recorded in ``docs/build-notes/checkout.md``). The confirmation email names the method.

Text only: no HTML, every line ends with ``\\n``; the caller escapes it when rendering a page.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Final

from giving.checkout.rules import one_line
from giving.contracts.ledger import AuthorizationKind, Cadence
from giving.core.errors import InvalidInput
from giving.core.money import Cents

WORDING_VERSIONS: Final[dict[AuthorizationKind, str]] = {
    AuthorizationKind.RECURRING_BANK: "draft-2026-12-06.recurring-bank-retries",
    AuthorizationKind.RECURRING_CARD: "draft-2026-12-06.recurring-card",
}
"""The wording version stored with each authorization (``authorizations.wording_version``).
The card wording changed on 2026-12-06 to say what the retry rules do (decision 38); the
bank wording at the integration says the same of a bank debit, so both say "within 10 days
of the date it was due" (lead decision: the scheduler's ``RETRY_EXPIRES_AFTER``)."""

CHANGE_WORDING_VERSIONS: Final[dict[AuthorizationKind, str]] = {
    AuthorizationKind.RECURRING_BANK: "draft-2026-12-06.recurring-bank-retries-change",
    AuthorizationKind.RECURRING_CARD: "draft-2026-12-06.recurring-card-change",
}
"""The wording version of a giver's change to a schedule (contract-gaps 23): the same text
without the giver's name, which P05 cannot open (``AuthorizationTerms.giver_name``).

**One-time gifts have no wording of ours** (decision 37): a one-time card gift needs none, and
a one-time bank gift relies on the processor's own mandate wording on its hosted page, which
is flagged for the church's attorney (``docs/build-notes/checkout.md``)."""

DRAFT_LINE: Final = "DRAFT WORDING: not yet approved by the church or its attorney."

_MONTHS: Final = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
WEEKDAYS: Final = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


@dataclass(frozen=True, slots=True)
class AuthorizationTerms:
    """Everything the wording says. ``amount_cents`` is the gift; ``fee_cover_cents`` the
    extra the giver chose to add (0 if none); each charge is their sum. ``accepted_on`` is
    "today" in the church's time zone. ``giver_name`` is ``None`` only for a change to a
    schedule: ``CheckoutApi.authorization_text_for_change`` is given no name and P05 may not
    open a giver's identity (only a ``Decision`` from authz can), so the change wording says
    "I" and the record names the giver by id (``authorizations.giver_id``)."""

    kind: AuthorizationKind
    giver_name: str | None
    church_name: str
    church_phone: str
    fund_name: str
    amount_cents: Cents
    fee_cover_cents: Cents
    cadence: Cadence
    start_date: date
    anchor_weekday: int | None
    anchor_day_1: int | None
    anchor_day_2: int | None
    accepted_on: date

    def __repr__(self) -> str:
        return f"AuthorizationTerms(kind={self.kind.value}, <hidden>)"


def format_cents(amount: int) -> str:
    """``$1,234.05`` from whole cents (never negative here)."""
    if isinstance(amount, bool) or not isinstance(amount, int) or amount < 0:
        raise InvalidInput("an amount is a whole number of cents, not below zero")
    return f"${amount // 100:,}.{amount % 100:02d}"


def ordinal(day: int) -> str:
    """``1st``, ``2nd``, ``3rd``, ``4th`` ... ``11th`` ... ``21st`` ... ``31st``."""
    suffix = "th" if 10 <= day % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
    return f"{day}{suffix}"


def format_date(day: date) -> str:
    """``January 1, 2027``: the same in every locale."""
    return f"{_MONTHS[day.month - 1]} {day.day}, {day.year}"


def _day_of_month(day: int) -> str:
    if day > 28:
        return f"the {ordinal(day)} (or the last day of a shorter month)"
    return f"the {ordinal(day)}"


def describe_cadence(
    cadence: Cadence,
    *,
    anchor_weekday: int | None,
    anchor_day_1: int | None,
    anchor_day_2: int | None,
) -> str:
    """``every week on Sunday``, ``every month on the 1st`` ... (PLAN 4.2 "Month ends")."""
    if cadence in {Cadence.WEEKLY, Cadence.BIWEEKLY}:
        if anchor_weekday is None or not 1 <= anchor_weekday <= 7:
            raise InvalidInput("a weekly gift needs its weekday")
        every = "every week" if cadence is Cadence.WEEKLY else "every two weeks"
        return f"{every} on {WEEKDAYS[anchor_weekday - 1]}"
    if anchor_day_1 is None or not 1 <= anchor_day_1 <= 31:
        raise InvalidInput("a monthly gift needs its day of the month")
    if cadence is Cadence.MONTHLY:
        return f"every month on {_day_of_month(anchor_day_1)}"
    if anchor_day_2 is None or not anchor_day_1 < anchor_day_2 <= 31:
        raise InvalidInput("a twice-monthly gift needs two days of the month")
    return f"twice a month, on {_day_of_month(anchor_day_1)} and {_day_of_month(anchor_day_2)}"


AGREE_BUTTON: Final = "I agree. Continue to the payment page"
"""The label of the one button the giver presses to agree (``give_review.html``). The
permission text names it exactly, and names no box: the page has none (fix B item 6; R4
finding 23). A test renders the page and compares the two."""


def _fund_words(name: str) -> str:
    """ "the General Fund", "the Building fund": never "the General Fund fund"."""
    return f"the {name}" if name.lower().endswith("fund") else f"the {name} fund"


def _what_is_given(terms: AuthorizationTerms) -> str:
    fund = _fund_words(terms.fund_name)
    if terms.fee_cover_cents:
        return (
            f"Each time, {format_cents(terms.amount_cents)} is my gift to {fund} and"
            f" {format_cents(terms.fee_cover_cents)} is the amount I chose to add to pay the"
            " payment processor's fee, so the church receives about my full gift."
        )
    return f"Each gift goes to {fund}."


def render_authorization(terms: AuthorizationTerms) -> str:
    """The exact wording for ``terms``. Pure: the same terms always give the same text."""
    for label, value in (
        ("giver_name", "I" if terms.giver_name is None else terms.giver_name),
        ("church_name", terms.church_name),
        ("church_phone", terms.church_phone),
        ("fund_name", terms.fund_name),
    ):
        if not value or value != value.strip() or not one_line(value):
            raise InvalidInput(f"{label} must be one line of text")
    if terms.amount_cents <= 0 or not 0 <= terms.fee_cover_cents <= terms.amount_cents:
        raise InvalidInput("a gift is above zero and its covered fee is at most the gift")
    total = format_cents(terms.amount_cents + terms.fee_cover_cents)
    when = describe_cadence(
        terms.cadence,
        anchor_weekday=terms.anchor_weekday,
        anchor_day_1=terms.anchor_day_1,
        anchor_day_2=terms.anchor_day_2,
    )
    start = format_date(terms.start_date)
    today = format_date(terms.accepted_on)
    me = "I" if terms.giver_name is None else f"I, {terms.giver_name},"
    if terms.kind is AuthorizationKind.RECURRING_BANK:
        lines = [
            DRAFT_LINE,
            "Permission For A Repeating Bank Gift",
            f"{me} give {terms.church_name} permission to take {total} from"
            f" the bank account I choose on the next page, {when}, starting {start}, until I"
            " stop it.",
            _what_is_given(terms),
            "If a date falls on a weekend or holiday, the gift may be taken the next business day.",
            "If a gift does not go through because there is not enough money in the account,"
            " the church will email me. It may try it up to two more times, within 10 days of"
            " the date it was due. Then it will stop trying.",
            "If the church ever needs to change the amount or the date, it will tell me in"
            " writing first: 10 days ahead for the amount, 7 days ahead for the date.",
            "To stop or change this gift: use the Manage My Giving link in any email from the"
            f" church, or call {terms.church_phone}. Please do this at least 3 business days"
            " before the next gift. I can also ask my bank to stop a payment.",
            "I own this account or am allowed to use it.",
            f'Today is {today}. By pressing the button "{AGREE_BUTTON}", I am signing'
            " this. A copy will be emailed to me. I can ask for a paper copy.",
        ]
    elif terms.kind is AuthorizationKind.RECURRING_CARD:
        lines = [
            DRAFT_LINE,
            "Permission For A Repeating Card Gift",
            f"{me} give {terms.church_name}, {terms.church_phone},"
            f" permission to charge the card I choose on the next page, or the card that"
            f" replaces it, {total} {when}, starting {start}, until I stop it.",
            _what_is_given(terms),
            f"To stop: use the Manage My Giving link in any receipt, or call {terms.church_phone}.",
            "If a charge does not go through, the church will email me. For some reasons, such"
            " as a temporary decline, it may try the charge up to three more times, within 10"
            " days of the date it was due. Then it will stop trying.",
            f'Today is {today}. By pressing the button "{AGREE_BUTTON}", I agree. I will'
            " get a receipt after each gift.",
        ]
    else:
        raise InvalidInput("this build has wording only for repeating bank and card gifts")
    return "".join(f"{line}\n" for line in lines)
