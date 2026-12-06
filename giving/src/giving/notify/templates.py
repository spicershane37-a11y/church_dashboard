# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every word a person reads in an email, in one place (ENGINEERING-STANDARDS 3.4: "Words
givers see live in one place and are approved by the church").

**All of it is DRAFT.** No wording here has been approved by the church, its attorney or its
CPA (BUILD.md "What this build is not"). Every subject starts with ``[DRAFT]`` and every
body with ``DRAFT_LINE``; a test checks both. The giver-facing texts follow the drafts in
``docs/giving/PLAN.md`` part 4.4 and its rules: plain words, short sentences, no em dashes.

**Versions.** Each kind has a template version (``TEMPLATE_VERSIONS``), stored on the
outbox row when the email is queued. When a wording changes, its version changes; a row
queued under an older version is not rendered with words it was never queued for: it is
given up with ``unknown_template_version`` (``RenderProblem``). Keep the old renderer here
if old rows must still go out.

**Every email to officers carries the record's latest entry** (``ChainHead``: its number and
the first 16 hex digits of its fingerprint, read when the email is rendered; decision 17), so
a cut or rewritten record is noticed within a week.

Everything in this module is pure: no database, no clock, no input or output. The views it
renders are filled by ``giving.notify.delivery`` from the current rows.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Final

from giving.contracts.email import AlertCode, TemplateKind
from giving.contracts.ledger import Cadence
from giving.contracts.provider import CardBrand, FailureCode, MethodKind
from giving.contracts.settings import ChurchProfile
from giving.core.errors import InvalidInput

DRAFT_LINE: Final = "DRAFT: this wording is not yet approved by the church."
SUBJECT_PREFIX: Final = "[DRAFT] "

TEMPLATE_VERSIONS: Final[Mapping[TemplateKind, str]] = {
    **dict.fromkeys(TemplateKind, "draft-1"),
    # Changed in the fix phase: the receipt opens with the church's common name and never
    # says "online" (review N15); a confirmation names the card or account it covers (review,
    # PLAN 4.4); every email to officers carries the record's latest entry (decision 17).
    TemplateKind.GIFT_RECEIPT: "draft-2",
    TemplateKind.SCHEDULE_CONFIRMATION: "draft-2",
    TemplateKind.SCHEDULE_CHANGED: "draft-2",
    TemplateKind.OFFICER_ALERT: "draft-2",
    TemplateKind.AUDIT_MONTHLY_SUMMARY: "draft-2",
    TemplateKind.OPERATOR_ACCESS_NOTICE: "draft-2",
    # The digest carries the count of sealed entries (CONFIRM N4).
    TemplateKind.AUDIT_DIGEST: "draft-2",
}
"""The current template version of each kind (``outbox_emails.template_version``)."""

REQUIRED_SENTENCE: Final = (
    "No goods or services were provided in exchange for these gifts, "
    "other than intangible religious benefits."
)
"""The sentence every year-end statement carries (PLAN 4.5, 6.7). Wording for the CPA."""

RECEIPT_SENTENCE: Final = (
    "No goods or services were provided in exchange for this gift, "
    "other than intangible religious benefits."
)
"""The same sentence on each receipt (PLAN 4.4)."""

LINK_MINUTES: Final = 15  # contracts.auth.LOGIN_LINK_LIFETIME, in words
HEAD_DIGITS: Final = 16  # how much of the chain head's fingerprint every officer email shows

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
_WEEKDAYS: Final = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_CONTROL = re.compile("[\\x00-\\x1f\\x7f\\u2028\\u2029]+")
_MONTH_TEXT = re.compile(r"^(\d{4})-(\d{2})$")
_WEEK_TEXT = re.compile(r"^(\d{4})-W(\d{2})$")
_HEX = re.compile(r"^[0-9a-f]{64}$")


class RenderProblem(Exception):  # noqa: N818 - "raise RenderProblem" reads as a sentence
    """An email that cannot be rendered now. ``code`` goes in ``last_error_code``.
    ``final``: give it up (``failed``), or with ``cancel`` mark it ``cancelled`` because it
    is no longer wanted (a statement replaced by a newer version, a sign-in link past its
    lifetime). Otherwise wait and try again later (the church profile is not complete)."""

    def __init__(self, code: str, *, final: bool, cancel: bool = False) -> None:
        super().__init__(code)
        self.code = code
        self.final = final or cancel
        self.cancel = cancel


@dataclass(frozen=True, slots=True)
class Rendered:
    subject: str
    text: str


@dataclass(frozen=True, slots=True)
class ChainHead:
    """The latest entry of the church's record of who did what: its number and fingerprint
    (``audit_log.seq`` and ``hash`` as 64 lower-case hex digits; ``0`` and 64 zeros when the
    record is empty)."""

    seq: int
    hash_hex: str

    def __post_init__(self) -> None:
        if isinstance(self.seq, bool) or not isinstance(self.seq, int) or self.seq < 0:
            raise InvalidInput("an entry number is a whole number")
        if not _HEX.match(self.hash_hex):
            raise InvalidInput("a fingerprint is 64 lower-case hex digits")


# --- Small pieces --------------------------------------------------------------------------


def clean(value: str) -> str:
    """One line of text from data (a fund's name, a person's name): control characters and
    line breaks become a space, so a value can never add a line or a header."""
    return _CONTROL.sub(" ", value).strip()


def format_cents(amount: int) -> str:
    """``123456`` -> ``$1,234.56``. Whole-number arithmetic only (M1)."""
    if isinstance(amount, bool) or not isinstance(amount, int):
        raise InvalidInput("an amount is a whole number of cents")
    sign = "-" if amount < 0 else ""
    dollars, cents = divmod(abs(amount), 100)
    return f"{sign}${dollars:,}.{cents:02d}"


def format_date(day: date) -> str:
    """``December 31, 2026``."""
    return f"{_MONTHS[day.month - 1]} {day.day}, {day.year}"


def format_month(month: str) -> str:
    """``2026-11`` -> ``November 2026``."""
    found = _MONTH_TEXT.match(month)
    if not found or not 1 <= int(found.group(2)) <= 12:
        raise InvalidInput("a month is YYYY-MM")
    return f"{_MONTHS[int(found.group(2)) - 1]} {found.group(1)}"


def format_week(week: str) -> str:
    """``2026-W49`` -> ``the week of November 30, 2026`` (the Monday of the ISO week)."""
    found = _WEEK_TEXT.match(week)
    try:
        if not found:
            raise ValueError(week)
        monday = date.fromisocalendar(int(found.group(1)), int(found.group(2)), 1)
    except ValueError as exc:
        raise InvalidInput("a week is YYYY-Www") from exc
    return f"the week of {format_date(monday)}"


def ordinal(day: int) -> str:
    """``1`` -> ``1st``, ``22`` -> ``22nd``, ``13`` -> ``13th``."""
    suffix = "th" if 11 <= day % 100 <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
    return f"{day}{suffix}"


def weekday_name(iso_weekday: int) -> str:
    return _WEEKDAYS[iso_weekday - 1]


def describe_cadence(
    cadence: Cadence, *, weekday: int | None, day_1: int | None, day_2: int | None
) -> str:
    """How often, in words: ``every week on Sunday``, ``every month on the 31st (or the last
    day of a shorter month)``."""
    if cadence is Cadence.WEEKLY and weekday is not None:
        return f"every week on {weekday_name(weekday)}"
    if cadence is Cadence.BIWEEKLY and weekday is not None:
        return f"every two weeks on {weekday_name(weekday)}"
    if cadence is Cadence.MONTHLY and day_1 is not None:
        return f"every month on the {ordinal(day_1)}{_month_end_note(day_1)}"
    if cadence is Cadence.SEMIMONTHLY and day_1 is not None and day_2 is not None:
        return (
            f"twice a month, on the {ordinal(day_1)} and the {ordinal(day_2)}"
            f"{_month_end_note(day_2)}"
        )
    raise InvalidInput("the schedule's anchors do not match its cadence")


def _month_end_note(day: int) -> str:
    return " (or the last day of a shorter month)" if day >= 29 else ""


def church_name(profile: ChurchProfile) -> str:
    return clean(profile.legal_name) if profile.legal_name else "your church"


def common_name(display_name: str | None, profile: ChurchProfile) -> str:
    """The name people call the church, as PLAN 4.4 opens a receipt: the profile's own
    ``display_name``, else ``tenants.display_name`` (passed in), else the legal name."""
    name = clean(profile.display_name or display_name or "")
    return name or church_name(profile)


def contact_footer(profile: ChurchProfile) -> str:
    """``[Legal name], [address]. Questions: [phone], [email].`` (PLAN 4.4)."""
    address = ", ".join(clean(line) for line in profile.address_lines)
    return (
        f"{church_name(profile)}, {address}. "
        f"Questions: {clean(profile.phone or '')}, {clean(profile.contact_email or '')}."
    )


def require_complete(profile: ChurchProfile) -> None:
    """No giver-facing email before the church's details are complete (package contract:
    "never render a receipt before the church profile is complete")."""
    if not profile.is_complete():
        raise RenderProblem("profile_incomplete", final=False)


def head_line(head: ChainHead) -> str:
    """The record's latest entry, on every email to officers (decision 17)."""
    return (
        f"Record check: the latest entry is number {head.seq}, fingerprint"
        f" {head.hash_hex[:HEAD_DIGITS]}. Keep this email."
    )


def _email(subject: str, lines: Sequence[str]) -> Rendered:
    return Rendered(
        subject=SUBJECT_PREFIX + clean(subject), text="\n".join([DRAFT_LINE, "", *lines]) + "\n"
    )


_PAID_BY: Final[Mapping[MethodKind, str]] = {MethodKind.CARD: "card", MethodKind.BANK: "bank"}


def _paid_by(kind: MethodKind | None) -> str:
    """``bank`` or ``card`` (PLAN 4.4). A gift with no method is not receipted (review N15):
    the ledger requires one on every succeeded gift, so this is a damaged row."""
    if kind is None:
        raise RenderProblem("method_unknown", final=True)
    return _PAID_BY[kind]


_BRAND_NAMES: Final[Mapping[CardBrand, str]] = {
    CardBrand.VISA: "Visa card",
    CardBrand.MASTERCARD: "Mastercard",
    CardBrand.AMEX: "American Express card",
    CardBrand.DISCOVER: "Discover card",
    CardBrand.DINERS: "Diners Club card",
    CardBrand.JCB: "JCB card",
    CardBrand.UNIONPAY: "UnionPay card",
    CardBrand.OTHER: "card",
}


# --- Failure reasons, in plain words --------------------------------------------------------

FAILURE_WORDS: Final[Mapping[FailureCode, tuple[str, str]]] = {
    FailureCode.INSUFFICIENT_FUNDS: (
        "There was not enough money in the account.",
        "No need to do anything if the money is there before the next try.",
    ),
    FailureCode.GENERIC_DECLINE: (
        "Your card company said no. They did not tell us why.",
        "Please call your card company, or use another card.",
    ),
    FailureCode.DO_NOT_HONOR: (
        "Your card company said no. They did not tell us why.",
        "Please call your card company, or use another card.",
    ),
    FailureCode.TRY_AGAIN_LATER: (
        "Your card company could not answer in time.",
        "No need to do anything. If it keeps happening, please call your card company.",
    ),
    FailureCode.PROCESSING_ERROR: (
        "Something went wrong while the payment was being made.",
        "No need to do anything. If it keeps happening, please call the church.",
    ),
    FailureCode.EXPIRED_CARD: (
        "The card has expired.",
        "Please add your new card in Manage My Giving.",
    ),
    FailureCode.INCORRECT_DETAILS: (
        "Some of the card details were not right.",
        "Please check the card in Manage My Giving, or add it again.",
    ),
    FailureCode.LOST_OR_STOLEN: (
        "Your card company said this card can no longer be used.",
        "Please add another card in Manage My Giving.",
    ),
    FailureCode.FRAUD_SUSPECTED: (
        "Your card company stopped the payment to keep you safe.",
        "Please call your card company, then add the card again in Manage My Giving.",
    ),
    FailureCode.AUTHENTICATION_REQUIRED: (
        "Your card company wants you to confirm the payment yourself.",
        "Please give this gift again in Manage My Giving, so you can confirm it.",
    ),
    FailureCode.CARD_NOT_SUPPORTED: (
        "This card cannot be used for this gift.",
        "Please add another card or a bank account in Manage My Giving.",
    ),
    FailureCode.ACCOUNT_CLOSED: (
        "The bank account is closed.",
        "Please add another bank account or a card in Manage My Giving.",
    ),
    FailureCode.NO_ACCOUNT: (
        "The bank could not find this account.",
        "Please check the account in Manage My Giving, or add it again.",
    ),
    FailureCode.INVALID_ACCOUNT: (
        "The account number was not right.",
        "Please check the account in Manage My Giving, or add it again.",
    ),
    FailureCode.DEBIT_NOT_AUTHORIZED: (
        "Your bank said this payment was not allowed.",
        "Please call your bank, or add another account in Manage My Giving.",
    ),
    FailureCode.AUTHORIZATION_REVOKED: (
        "Your bank says you took back your permission for this gift.",
        "If you want to keep giving, please set the gift up again in Manage My Giving.",
    ),
    FailureCode.PAYMENT_STOPPED: (
        "Your bank stopped this payment, as asked.",
        "If you want to keep giving, please set the gift up again in Manage My Giving.",
    ),
    FailureCode.ACCOUNT_FROZEN: (
        "Your bank has frozen the account.",
        "Please call your bank, or add another account in Manage My Giving.",
    ),
    FailureCode.OTHER: (
        "The payment did not go through.",
        "Please check your details in Manage My Giving, or call the church.",
    ),
}
"""Why a gift failed, and what the giver can do, for every ``FailureCode`` (a test checks
that none is missing)."""


ALERT_WORDS: Final[Mapping[AlertCode, tuple[str, str]]] = {
    AlertCode.DAILY_CEILING_REACHED: (
        "Daily limit reached",
        "Today's repeating gifts stopped at the church's daily limit. The rest will wait.",
    ),
    AlertCode.DEPOSIT_MISMATCH: (
        "A deposit does not match",
        "A deposit from the processor does not match our records to the cent.",
    ),
    AlertCode.RATE_MISMATCH: (
        "The fee rate does not match",
        "A fee did not match the nonprofit rate the church expects.",
    ),
    AlertCode.SELF_CHECK_FAILED: (
        "The self-check found a problem",
        "The daily check of the records found something that does not add up.",
    ),
    AlertCode.UNMATCHED_PAYMENT: (
        "A payment needs a decision",
        "A payment came in that belongs to no gift. It may need a refund in the processor's site.",
    ),
    AlertCode.UNKNOWN_NEEDS_PERSON: (
        "A gift needs a person to check it",
        "We could not learn whether a payment went through. A person must look at it.",
    ),
    AlertCode.SWITCH_CHANGED: (
        "An off switch changed",
        "Someone turned giving on or off, or paused repeating gifts.",
    ),
    AlertCode.PROVIDER_KEY_UNSAFE: (
        "The processor key is not safe",
        "The church's processor key can do more than take gifts."
        " Giving is stopped until it is replaced.",
    ),
    # Added after the Phase 1 reviews (DRAFT like every other wording; reviewed by P11).
    AlertCode.EVENT_FAILED: (
        "A message from the processor could not be recorded",
        "A message about a payment could not be applied. A person must look at it.",
    ),
    AlertCode.ITEM_SET_ASIDE: (
        "Something was set aside",
        "A task could not be finished and was set aside, so the others could go on."
        " A person must look at it.",
    ),
    AlertCode.GIFT_FAILED_FINAL: (
        "A gift will not be tried again",
        "A gift did not go through and will not be tried again. The giver was told.",
    ),
    AlertCode.OUTCOME_NEVER_CONFIRMED: (
        "A charge could not be confirmed",
        "We could not confirm whether a repeating gift was charged. It will not be tried"
        " again. The giver was told. A person can check it in the processor's site.",
    ),
    AlertCode.GIFT_SKIPPED: (
        "A repeating gift was skipped",
        "A repeating gift could not be taken in time and was skipped. The giver was told.",
    ),
    AlertCode.SIGN_IN_LOCKED: (
        "A sign-in was locked",
        "Five wrong codes were entered for one of the church's people. Sign-in is paused"
        " for 15 minutes.",
    ),
    AlertCode.STEWARD_GRANTED: (
        "Someone was made a steward",
        "An officer made someone a steward. It takes effect in 24 hours. Any officer can"
        " cancel it before then.",
    ),
    AlertCode.AUTHENTICATOR_RESET: (
        "An authenticator was reset",
        "A church user's authenticator app was reset. They must set it up again.",
    ),
    AlertCode.PAYOUT_REOPENED: (
        "A signed month needs another look",
        "A deposit in a signed month changed at the processor. An officer must check it.",
    ),
    AlertCode.STATEMENT_UNSENT: (
        "A statement was not sent",
        "A giving statement could not be made or sent. It will be tried again when"
        " statements are next run. A person must look at it.",
    ),
    AlertCode.SCHEDULE_NOT_STARTED: (
        "A repeating gift was not set up",
        "A giver's first gift was received, but their repeating gift could not be set up."
        " Nothing more will be taken until a person looks at it.",
    ),
    AlertCode.POLICY_CHANGED: (
        "Who may see what has changed",
        "An officer changed the church's privacy settings. Check that you expected it.",
    ),
    AlertCode.POLICY_PROPOSED: (
        "A privacy change waits for a second officer",
        "An officer proposed a change to who may see what. A different officer must approve"
        " it on the settings page within 3 days, or it lapses. If you did not expect it, any"
        " officer can withdraw it there.",
    ),
    AlertCode.POLICY_APPROVED: (
        "A privacy change was approved",
        "A second officer approved a change to who may see what. It is now in force. Check"
        " that you expected it.",
    ),
    AlertCode.LATE_MONEY_RECORDED: (
        "A gift we could not confirm was paid after all",
        "A gift whose charge could not be confirmed has now shown as paid at the processor."
        " The money is recorded as the gift, on the day the processor took it, and the giver"
        " was sent a receipt. Nothing was charged again. Check it when you reconcile the"
        " deposit.",
    ),
    AlertCode.MONEY_HELD: (
        "Money arrived for a gift that was still open",
        "The processor took money for a gift that we had not yet recorded as paid. We"
        " recorded the money as a payment to explain and stopped any further charge for that"
        " gift, so the giver is not charged twice. A steward must look at it, and refund the"
        " giver in the processor's site if they paid twice.",
    ),
    # Added in hardening fix A: each goes to every officer and the church's contact address.
    AlertCode.ACCOUNT_CONNECTED: (
        "A payment account was connected",
        "An officer connected the payment account that receives your church's gifts. It is"
        " in use now. If you did not expect this, call the other officers at once.",
    ),
    AlertCode.ACCOUNT_KEY_REPLACED: (
        "The payment account's key was replaced",
        "An officer gave a new key for the same payment account. Your church's gifts still go"
        " to the same account. Check that you expected it.",
    ),
    AlertCode.ACCOUNT_CHANGE_PROPOSED: (
        "The account that receives your church's gifts is about to change",
        "An officer asked to send your church's gifts to a different payment account. Until"
        " the change takes effect, gifts still go to the account you have now. Another"
        " officer must approve it, and then it waits at least 72 hours after everyone has"
        " been emailed; if the church has no other officer who can approve, it waits at least"
        " 7 days. If you did not expect this, use the link below to stop it. You do not need"
        " to sign in.",
    ),
    AlertCode.ACCOUNT_CHANGE_APPROVED: (
        "The account that receives your church's gifts will change in 72 hours or more",
        "A second officer approved sending your church's gifts to a different payment"
        " account. It takes effect at least 72 hours after this email. Until then gifts still"
        " go to the account you have now. If you did not expect this, use the link below to"
        " stop it. You do not need to sign in.",
    ),
    AlertCode.ACCOUNT_CHANGED: (
        "The account that receives your church's gifts has changed",
        "Your church's gifts now go to a different payment account. Repeating gifts saved"
        " with the old account are paused. Their givers will be asked to set them up again"
        " in 7 days, and you will be emailed then. If you did not expect this, call the other"
        " officers and the processor at once.",
    ),
    AlertCode.CHANGE_CANCELLED: (
        "A change was cancelled",
        "A change to where your church's gifts go, to its contact address or to its officers"
        " was cancelled. Nothing was changed.",
    ),
    AlertCode.OFFICER_GRANTED: (
        "Someone is being made an officer",
        "An officer made someone an officer of your church. It takes effect in 24 hours. Any"
        " officer can cancel it on the people page before then. If you did not expect this,"
        " act now.",
    ),
    AlertCode.OFFICER_ADDED_BY_OPERATOR: (
        "The service operator is adding an officer",
        "Your church has no active officer, so the person who runs the giving service is"
        " adding one at someone's request. It takes effect in 72 hours.",
    ),
    AlertCode.CONTACT_CHANGE_PROPOSED: (
        "Your church's contact address may change",
        "An officer asked to change the church's contact address, where notices like this one"
        " go. It never changes at once: another officer must approve it if one can, and it"
        " then waits at least 7 days after everyone has been emailed. While it waits, the"
        " account that receives your church's gifts cannot change. If you did not expect"
        " this, use the link below to stop it. You do not need to sign in.",
    ),
    AlertCode.CONTACT_CHANGED: (
        "Your church's contact address changed",
        "The church's contact address was changed. Notices like this one now go to the new"
        " address.",
    ),
    AlertCode.POLICY_WAITING: (
        "A privacy change will take effect in 7 days",
        "An officer proposed a change to who may see what. The church has no other officer"
        " who can approve it, so it takes effect in 7 days unless an officer withdraws it on"
        " the settings page. If you did not expect it, act now.",
    ),
    AlertCode.GIFT_NOT_MINE: (
        "A gift was not given by its address's owner",
        "Someone gave a gift using another person's email address, and that person said it"
        " was not theirs. It is no longer linked to them, and if it repeated, it has stopped."
        " The money stays with the church. Nothing else is needed unless the payer asks.",
    ),
    # Added after the confirming review (CONFIRM N1, N2, N3, N14).
    AlertCode.CONTACT_CHANGE_APPROVED: (
        "Your church's contact address will change in 7 days or more",
        "A second officer approved changing the church's contact address. It takes effect at"
        " least 7 days after this email. If you did not expect this, use the link below to"
        " stop it. You do not need to sign in.",
    ),
    AlertCode.OFFICER_REMOVAL_PROPOSED: (
        "An officer is about to be removed",
        "An officer asked to remove another officer, or to take away their officer role. It"
        " takes effect at least 24 hours after everyone has been emailed. The officer being"
        " removed is told too. If you did not expect this, use the link below to stop it."
        " You do not need to sign in.",
    ),
    AlertCode.OFFICER_REMOVED: (
        "An officer was removed",
        "An officer of your church was removed, lost the officer role, or left. For 30 days"
        " they are still told of any change to where your church's gifts go or to its contact"
        " address, and any change to where the gifts go waits at least 14 days.",
    ),
    AlertCode.CHANGE_STOPPED: (
        "A change was stopped with its link",
        "Someone used the link in an alert email to stop a change to where your church's"
        " gifts go, to its contact address or to its officers. Nothing was changed. If an"
        " officer still wants the change, they must ask for it again, and everyone will be"
        " told again.",
    ),
    AlertCode.ACCOUNT_CHANGE_COMPLETE: (
        "The change of payment account is complete",
        "Seven days ago your church's gifts started going to a different payment account."
        " Givers whose repeating gifts were paused are now being asked to set them up again."
        " If you did not expect this change, call the other officers and the processor at"
        " once.",
    ),
    AlertCode.ACCOUNT_NOT_CONFIRMED: (
        "A payment account was refused",
        "The program found a payment account marked as in use that no confirmed change made"
        " active. It will not take any gift on it. This can mean someone changed the database"
        " behind the program. Call the other officers and the person who runs the service."
        " Nothing is charged until it is put right.",
    ),
    AlertCode.DELIVERY_NOT_PROVEN: (
        "A change is waiting because an alert could not be proven sent",
        "An alert about a change to where your church's gifts go, to its contact address or"
        " to its officers was marked sent, but the program cannot prove it was. The change"
        " will not take effect. This can mean someone changed the database behind the"
        " program. Call the other officers and the person who runs the service.",
    ),
    AlertCode.INTEGRITY_FAILED: (
        "A record failed its check and was refused",
        "DRAFT. The program found a record it depends on (a sign-in, a role, a change, an"
        " alert or its proof of sending) that it did not write itself, or that was changed"
        " after it wrote it. It refused that record and will not act on it. This can mean"
        " someone changed the database behind the program. Call the other officers and the"
        " person who runs the service.",
    ),
    AlertCode.INTEGRITY_RECOVERY_REQUESTED: (
        "The person who runs the service asked to accept your church's records as they are",
        "DRAFT. Your church's records no longer match the list the program signed, so every"
        " change has been on hold. The person who runs the service asked to accept the records"
        " as they stand now. In 72 hours they can finish: every change still open will be"
        " cancelled and must be proposed again, and the officers and contact address the"
        " records then name will be the ones the program trusts. If you did not expect this,"
        " or an officer or the contact address looks wrong when you sign in, call the other"
        " officers and the person who runs the service before then.",
    ),
    AlertCode.INTEGRITY_RECOVERED: (
        "Your church's records were accepted as they stand",
        "DRAFT. The person who runs the service accepted your church's records as they stand,"
        " 72 hours after everyone was told. Every change that was open was cancelled: propose"
        " it again if you still want it. Please sign in and check the officers, the contact"
        " address and the payment account.",
    ),
    AlertCode.STOP_LINKS_ENDED: (
        "Links in earlier emails no longer work",
        'DRAFT. The person who runs the service retired an old key. Every "Stop this change"'
        " link and sign-in link in emails sent before now no longer works, and everyone signs"
        " in again. A change that is waiting can still be stopped: an officer signs in and"
        " cancels it on the settings page, and new alerts carry new links. If you did not"
        " expect this, call the person who runs the service.",
    ),
    AlertCode.OFFICER_RESET_PROPOSED: (
        "An officer's authenticator is about to be reset",
        "DRAFT. An officer asked to reset another officer's authenticator. Until they set up"
        " again, that officer cannot sign in. It takes effect at least 24 hours after"
        " everyone, the officer too, has been emailed, and that officer still gets every"
        " alert. If you did not expect this, use the link below to stop it. You do not need"
        " to sign in.",
    ),
    AlertCode.CHANGE_PAUSED: (
        "The church's contact address stopped a change",
        "DRAFT. The church's contact address used its stop link, so this change will not take"
        " effect now. The officers can propose it again. If the same change is stopped from"
        " the contact address three times, each time approved by two officers who are not"
        " linked, it takes effect after 30 days instead, with an email every week.",
    ),
    AlertCode.CHANGE_OVERRIDING_STOPS: (
        "A change stopped three times will take effect in 30 days",
        "DRAFT. This change was stopped from the church's contact address three times, each"
        " time after two officers who are not linked approved it. It now takes effect 30 days"
        " after this email reached everyone; you will get this email every week until then."
        " An officer can still stop it with the link below or on the screens. If the contact"
        " address is not in your hands, read the recovery steps in the officer-changing"
        " runbook.",
    ),
}
"""What each officer alert says (a test checks that none is missing)."""


# --- Views: what each template needs, read from the current rows ----------------------------


@dataclass(frozen=True, slots=True)
class GiftView:
    amount_cents: int  # the gift's total: one total on the receipt (PLAN 4.3)
    fund_name: str
    day: date | None  # effective date for a receipt, due date for a failure
    method_kind: MethodKind | None
    next_try_on: date | None = None


@dataclass(frozen=True, slots=True)
class ScheduleView:
    amount_cents: int  # gift plus covered fee: what is taken each time
    fund_name: str
    how_often: str  # describe_cadence(...)
    start_date: date
    next_date: date | None


@dataclass(frozen=True, slots=True)
class MethodView:
    kind: MethodKind
    card_brand: CardBrand | None
    last4: str | None


def describe_method(method: MethodView) -> str:
    """``your Visa card ending in 4242``, ``your bank account ending in 6789``."""
    ending = f" ending in {clean(method.last4)}" if method.last4 else ""
    if method.kind is MethodKind.CARD:
        return f"your {_BRAND_NAMES[method.card_brand or CardBrand.OTHER]}{ending}"
    return f"your bank account{ending}"


# --- The templates -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ClaimLinks:
    """The two links in a receipt for a gift given under an address its owner has not
    confirmed (R3 F6): "this is mine" and "this was not me"."""

    confirm: str
    not_mine: str


def claim_lines(links: ClaimLinks | None) -> list[str]:
    """The lines a receipt adds for an unconfirmed gift (none when it is confirmed)."""
    if links is None:
        return []
    return [
        "",
        "This gift was given using your email address. If it was you, please confirm it, so"
        " it shows in Manage My Giving and on your year-end statement:",
        links.confirm,
        "",
        f"This was not me: {links.not_mine}",
    ]


def gift_receipt(
    profile: ChurchProfile,
    gift: GiftView,
    manage_url: str,
    *,
    display_name: str | None,
    claim: ClaimLinks | None = None,
) -> Rendered:
    """PLAN 4.4: opens with the church's common name; ``Paid by: bank`` or ``card``. With
    ``claim``, the gift is not yet confirmed by the address's owner (R3 F6)."""
    require_complete(profile)
    if gift.day is None:
        raise RenderProblem("gift_not_succeeded", final=True)
    church = common_name(display_name, profile)
    return _email(
        f"Thank you for your gift to {church}",
        [
            f"Thank you. {church} received your gift.",
            f"Date: {format_date(gift.day)}. Amount: {format_cents(gift.amount_cents)}. "
            f"Fund: {clean(gift.fund_name)}. Paid by: {_paid_by(gift.method_kind)}.",
            RECEIPT_SENTENCE,
            *claim_lines(claim),
            "",
            f"See or change your giving: {manage_url}",
            contact_footer(profile),
        ],
    )


def gift_failed(
    profile: ChurchProfile, gift: GiftView, failure: FailureCode, manage_url: str
) -> Rendered:
    require_complete(profile)
    why, what_to_do = FAILURE_WORDS[failure]
    due = f", due {format_date(gift.day)}," if gift.day else ""
    next_try = (
        f"We will try again on {format_date(gift.next_try_on)}."
        if gift.next_try_on
        else "We will not try this gift again."
    )
    return _email(
        "Your gift did not go through",
        [
            f"Your gift of {format_cents(gift.amount_cents)} to {clean(gift.fund_name)}{due}"
            " did not go through. No money was taken.",
            f"Why: {why}",
            f"What to do: {what_to_do}",
            next_try,
            "",
            f"Manage My Giving: {manage_url}",
            contact_footer(profile),
        ],
    )


def gift_not_confirmed(profile: ChurchProfile, gift: GiftView, manage_url: str) -> Rendered:
    """Decision 2: we asked for a repeating gift and could not learn whether it was taken.
    It is never tried again by itself, so the giver is never charged twice."""
    require_complete(profile)
    due = f", due {format_date(gift.day)}," if gift.day else ""
    return _email(
        "We could not confirm your gift",
        [
            f"We asked for your gift of {format_cents(gift.amount_cents)} to"
            f" {clean(gift.fund_name)}{due} but could not confirm it.",
            "We do not know whether the money was taken.",
            "We will not try it again, so you are never charged twice for it.",
            "Please look at your bank or card statement.",
            "If the money was taken, there is nothing to do. Please call the church so we can"
            " record it.",
            "If it was not taken and you still want to give it, you can give it in Manage My"
            " Giving.",
            "Your repeating gift carries on as usual.",
            "",
            f"Manage My Giving: {manage_url}",
            contact_footer(profile),
        ],
    )


def gift_skipped(
    profile: ChurchProfile, schedule: ScheduleView, day: date, manage_url: str
) -> Rendered:
    """Decisions 3 and 35: a repeating gift missed by more than 3 days, or due while giving
    was switched off, is skipped, not made up later."""
    require_complete(profile)
    next_gift = (
        f"Your next gift is on {format_date(schedule.next_date)}."
        if schedule.next_date
        else "Your repeating gift carries on as usual."
    )
    return _email(
        "A repeating gift was skipped",
        [
            f"Your repeating gift of {format_cents(schedule.amount_cents)} to"
            f" {clean(schedule.fund_name)} for {format_date(day)} was skipped. No money was"
            " taken.",
            "It will not be taken later.",
            next_gift,
            "If you want to give it, you can give it in Manage My Giving.",
            "",
            f"Manage My Giving: {manage_url}",
            contact_footer(profile),
        ],
    )


AUTHORIZATION_START: Final = "----- Your permission, exactly as you saw it -----"
AUTHORIZATION_END: Final = "----- End of your permission -----"


def schedule_confirmation(
    profile: ChurchProfile,
    schedule: ScheduleView,
    authorization_text: str,
    manage_url: str,
    *,
    changed: bool,
    method: MethodView | None,
    claim: ClaimLinks | None = None,
) -> Rendered:
    """The confirmation of a new (or changed) repeating gift, with a copy of exactly what
    the giver agreed to (PLAN 4.2: "A copy is emailed and can be printed"), naming the card
    or account it covers so the copy the giver keeps says which one (review, PLAN 4.4)."""
    require_complete(profile)
    opening = "Your repeating gift has changed." if changed else "Your repeating gift is set up."
    first = (
        f"Next gift: {format_date(schedule.next_date)}."
        if changed and schedule.next_date
        else f"First gift: {format_date(schedule.start_date)}."
    )
    paid_with = [f"Paid with: {describe_method(method)}."] if method else []
    return _email(
        "Your repeating gift has changed" if changed else "Your repeating gift is set up",
        [
            opening,
            f"Amount: {format_cents(schedule.amount_cents)}. Fund: {clean(schedule.fund_name)}. "
            f"How often: {schedule.how_often}. {first}",
            *paid_with,
            "Here is a copy of what you agreed to. Please keep it.",
            "",
            AUTHORIZATION_START,
            authorization_text.rstrip("\n"),
            AUTHORIZATION_END,
            *claim_lines(claim),
            "",
            f"To stop or change this gift, use Manage My Giving: {manage_url}",
            f"You can ask for a paper copy. Call {clean(profile.phone or '')}.",
            contact_footer(profile),
        ],
    )


def schedule_paused(profile: ChurchProfile, schedule: ScheduleView, manage_url: str) -> Rendered:
    """Hardening fix A item 1: the church changed the processor account that receives its
    gifts. A saved card or bank account belongs to the old account, so it cannot be charged
    on the new one without the giver's new permission: the repeating gift is paused."""
    require_complete(profile)
    return _email(
        "Your repeating gift is paused",
        [
            f"Your repeating gift of {format_cents(schedule.amount_cents)} to"
            f" {clean(schedule.fund_name)} is paused. No more gifts will be taken from the"
            " card or bank account you saved.",
            "The church changed the payment account that receives its gifts. Your saved card"
            " or bank account was saved with the old account, so we will not charge it on the"
            " new one.",
            "If you want to keep giving, please set up your repeating gift again on the"
            " church's giving page. Gifts already made are not changed.",
            "If you did not expect this, please call the church.",
            "",
            f"Manage My Giving: {manage_url}",
            contact_footer(profile),
        ],
    )


def schedule_cancelled(profile: ChurchProfile, schedule: ScheduleView, manage_url: str) -> Rendered:
    require_complete(profile)
    return _email(
        "Your repeating gift is stopped",
        [
            f"Your repeating gift of {format_cents(schedule.amount_cents)} to "
            f"{clean(schedule.fund_name)} is stopped. No more gifts will be taken.",
            "Gifts already made are not changed.",
            "If you did not ask for this, please call the church.",
            "",
            f"Manage My Giving: {manage_url}",
            contact_footer(profile),
        ],
    )


def payment_method_blocked(
    profile: ChurchProfile, method: MethodView, failure: FailureCode, manage_url: str
) -> Rendered:
    require_complete(profile)
    why, _ = FAILURE_WORDS[failure]
    return _email(
        "We can no longer use your saved payment",
        [
            f"We can no longer use {describe_method(method)}.",
            f"Why: {why}",
            "Your repeating gifts that use it are on hold. No money will be taken.",
            "To start them again, add a new card or bank account in Manage My Giving.",
            "",
            f"Manage My Giving: {manage_url}",
            contact_footer(profile),
        ],
    )


def statement_email(
    profile: ChurchProfile, year: int, content: str, *, corrected: bool, copy: bool = False
) -> Rendered:
    """The email body **is** the statement content, byte for byte, so the sealed copy is
    exactly what was sent (PLAN 4.5). ``copy``: a steward re-sent it (contract-gaps 77)."""
    require_complete(profile)
    church = church_name(profile)
    if copy:
        subject = f"A copy of your {year} giving statement from {church}"
    elif corrected:
        subject = f"Corrected: your {year} giving statement from {church}"
    else:
        subject = f"Your {year} giving statement from {church}"
    return Rendered(subject=SUBJECT_PREFIX + clean(subject), text=content)


def giver_sign_in_link(profile: ChurchProfile, link: str) -> Rendered:
    return _email(
        "Your sign-in link",
        [
            f"Here is your link to sign in to Manage My Giving at {church_name(profile)}.",
            f"It works once, for {LINK_MINUTES} minutes.",
            "",
            link,
            "",
            "If you did not ask for this, you can ignore this email.",
            "Nobody can sign in without the link.",
        ],
    )


def user_sign_in_link(profile: ChurchProfile, link: str) -> Rendered:
    return _email(
        "Your sign-in link",
        [
            f"Here is your link to sign in to the giving pages of {church_name(profile)}.",
            f"It works once, for {LINK_MINUTES} minutes.",
            "You will also need the code from your authenticator app.",
            "",
            link,
            "",
            "If you did not ask for this, please tell another officer, or the person who runs"
            " this service for your church.",
        ],
    )


_SWITCH_SENTENCES: Final = {
    ("giving", "off"): "turned giving off: the church takes no new gifts.",
    ("giving", "on"): "turned giving back on.",
    ("recurring", "off"): "paused every repeating gift.",
    ("recurring", "on"): "started repeating gifts again.",
    ("mail", "off"): (
        "turned the church's mail off. Receipts and notices wait; sign-in links and alerts"
        " like this one still go."
    ),
    ("mail", "on"): "turned the church's mail back on. Waiting emails go now.",
}
_SWITCH_WHO: Final = {"operator": "The service operator", "officer": "An officer"}


def switch_sentence(subject_id: str) -> str | None:
    """``"mail.off.operator"`` (switch, way, who: ``ops.switches``) in words, or ``None``
    for a subject not in that form."""
    parts = subject_id.split(".")
    if len(parts) != 3:
        return None
    what = _SWITCH_SENTENCES.get((parts[0], parts[1]))
    who = _SWITCH_WHO.get(parts[2])
    if what is None or who is None:
        return None
    return f"{who} {what}"


def officer_alert(
    profile: ChurchProfile,
    alert: AlertCode,
    subject_id: str,
    day: date,
    church_url: str,
    head: ChainHead,
    *,
    cancel_url: str | None = None,
    stop_url: str | None = None,
) -> Rendered:
    title, sentence = ALERT_WORDS[alert]
    cancel = (
        []
        if cancel_url is None
        else ["", "If you did not ask for this, cancel it here before then:", cancel_url]
    )
    if stop_url is not None:
        cancel += [
            "",
            "Stop this change (works once, without signing in, until the change takes effect):",
            stop_url,
        ]
    about = f"About: {clean(subject_id)}. "
    if alert is AlertCode.SWITCH_CHANGED and (said := switch_sentence(subject_id)):
        sentence, about = said, ""
    return _email(
        f"Giving alert: {title}",
        [
            sentence,
            f"{about}Day: {format_date(day)}.",
            *cancel,
            "",
            f"Sign in to see more: {church_url}",
            f"This alert is for {church_name(profile)}.",
            "",
            head_line(head),
        ],
    )


def audit_monthly_summary(
    profile: ChurchProfile,
    month: str,
    head_seq: int,
    head_hash: str,
    church_url: str,
    head: ChainHead,
) -> Rendered:
    """The officers' copy of the record's latest fingerprint, held outside the database
    (review L7). If anyone changes a past entry, the record will no longer match it.
    ``head_seq``/``head_hash`` are the month's copy, taken when it was queued; ``head`` is
    the record as it stands when the email is sent."""
    return _email(
        f"Monthly record check for {format_month(month)}",
        [
            f"This is the monthly copy of {church_name(profile)}'s record of who did what.",
            "Please keep this email. If an old entry in the record is ever changed,"
            " it will no longer match this copy.",
            "",
            f"Month: {format_month(month)}.",
            f"Latest entry number: {head_seq}.",
            f"Latest entry fingerprint: {head_hash}",
            "",
            f"To check the record, sign in: {church_url}",
            "",
            head_line(head),
        ],
    )


def audit_digest(
    profile: ChurchProfile,
    week: str,
    head_seq: int,
    head_hash: str,
    church_url: str,
    head: ChainHead,
    sealed_count: int = 0,
    manifest: str = "none",
) -> Rendered:
    """The weekly copy of the record's latest fingerprint (decision 17), so a cut or a
    rewrite of the record is noticed within a week; with the count of entries sealed by the
    key vault (CONFIRM N4), and the version and fingerprint of the church's signed manifest
    (fix-integrity-2 item 5): only an email kept outside the server can check these."""
    return _email(
        f"Weekly record check for {format_week(week)}",
        [
            f"This is the weekly copy of {church_name(profile)}'s record of who did what.",
            "Please keep this email. If an old entry in the record is ever changed or removed,",
            "the record will no longer match this copy.",
            "",
            f"Week: {format_week(week)}.",
            f"Latest entry number: {head_seq}.",
            f"Latest entry fingerprint: {head_hash}",
            f"Entries sealed by the key vault: {sealed_count}.",
            f"Signed list of officers, contact address and changes: {manifest}.",
            "",
            "If the record you see when you sign in has a lower number, or another fingerprint",
            "for this number, please tell the other officers at once.",
            f"To check the record, sign in: {church_url}",
            "The person who runs the service can check it against this email with one command,",
            "verify-audit, given these lines after the church's name:",
            f"--expect-count {sealed_count}",
            f"--expect-head {head_seq}:{head_hash}",
            f"--expect-manifest {manifest}",
            "",
            head_line(head),
        ],
    )


def operator_access_notice(
    profile: ChurchProfile, audit_seq: int, church_url: str, head: ChainHead
) -> Rendered:
    """S15: the church is told of any access by the service operator."""
    return _email(
        "The service operator opened your church's data",
        [
            f"The service operator opened data of {church_name(profile)}.",
            f"It is entry number {audit_seq} in your church's record of who did what.",
            "If you did not expect this, please ask the operator why.",
            "",
            f"See the record: {church_url}",
            "",
            head_line(head),
        ],
    )


# --- Statements ----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StatementRow:
    day: date
    amount_cents: int
    fund_name: str


def statement_content(
    profile: ChurchProfile,
    *,
    year: int,
    giver_name: str,
    rows: Sequence[StatementRow],
    corrected: bool,
    waiting: int = 0,
    manage_url: str = "",
) -> str:
    """A year-end statement (PLAN 4.5): every gift with date, amount and fund, the total and
    the required sentence. Deterministic: the same rows give the same bytes, so a statement
    whose content has not changed is not made again. ``waiting``: gifts given under the
    giver's address that year that nobody has yet confirmed as theirs; the statement says so
    plainly, and how to confirm them (CONFIRM N5, N9: a giver is never silently short on a
    tax statement)."""
    require_complete(profile)
    total = sum(row.amount_cents for row in rows)
    count = len(rows)
    heading = (
        f"Corrected giving statement for {year}" if corrected else f"Giving statement for {year}"
    )
    lines = [DRAFT_LINE, "", heading, church_name(profile)]
    lines += [clean(line) for line in profile.address_lines]
    if profile.tax_id:
        lines.append(f"Tax id: {profile.tax_id}")
    lines += ["", f"For: {clean(giver_name)}"]
    if corrected:
        lines += [
            "This statement replaces the one we sent before.",
            "A gift was added, refunded or returned, or a record was corrected, so the"
            " total changed.",
        ]
    lines += ["", f"Your gifts in {year}:"]
    lines += [
        f"{format_date(row.day)}. {format_cents(row.amount_cents)}. {clean(row.fund_name)}."
        for row in rows
    ]
    if not rows:
        lines.append("None.")
    if waiting:
        lines += [
            "",
            f"Waiting for you: {waiting} {'gift' if waiting == 1 else 'gifts'} given using your"
            f" email address in {year} {'is' if waiting == 1 else 'are'} not on this statement,"
            " because nobody has said yet that they are yours. If they are, sign in to Manage"
            f' My Giving at {manage_url} and answer "Is this yours?", or use the link in each'
            " receipt. We will then send you a corrected statement.",
        ]
    lines += [
        "",
        f"Total: {format_cents(total)} ({count} {'gift' if count == 1 else 'gifts'}).",
        "",
        REQUIRED_SENTENCE,
        "",
        f"Questions: {clean(profile.phone or '')}, {clean(profile.contact_email or '')}.",
    ]
    return "\n".join(lines) + "\n"
