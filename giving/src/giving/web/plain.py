# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plain words for every status, kind, alert and reason a church screen shows (R4 finding 26).

The record page used to show ``sign_in.code_confirmed`` and "operator operator", the
set-aside page ``unknown_attempt``, the deposit lines ``refund_failure``. An older treasurer
cannot read those. Every such code now goes through **one table** here: ``PLAIN`` (by
enumeration), ``ACTIONS`` (the record's actions, ``contracts.audit.AUDIT_ACTIONS``) and
``SUBJECTS`` (what an entry is about). Templates print them only through the ``plain``,
``action`` and ``subject`` filters; ``tests/web/test_plain_words.py`` fails if any value has
no wording, if a wording is not plain, or if a template prints a raw code.

All wording is DRAFT, written for an older congregation, with no dashes standing in for
commas. "Cancelled" is spelled one way.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from enum import StrEnum
from typing import Final

from giving.contracts.authz import PrincipalKind
from giving.contracts.ledger import FundStatus
from giving.contracts.provider import PayoutLineCategory
from giving.contracts.reasons import AccessReason, UnmatchedReason
from giving.contracts.states import (
    ProcessorName,
    ProviderAccountStatus,
    ProviderMode,
    TenantStatus,
    UserStatus,
)
from giving.contracts.stuck import StuckKind
from giving.scheduler.settle import ItemKind

PLAIN: Final[Mapping[type[StrEnum], Mapping[str, str]]] = {
    PayoutLineCategory: {
        "charge": "A gift",
        "refund": "Money given back",
        "refund_failure": "Money given back that did not go through",
        "dispute": "A gift the giver's bank disputed",
        "dispute_reversal": "A disputed gift returned to the church",
        "return": "A bank gift that came back",
        "fee": "The processor's fee",
        "adjustment": "A change the processor made",
        "reserve": "Money the processor held back",
        "payout": "The deposit itself",
        "payout_reversal": "A deposit that came back",
        "other": "Something else",
    },
    StuckKind: {
        "checkout_expiry": "Closing a gift page nobody finished",
        "scheduled_gift": "A repeating gift due today",
        "unknown_attempt": "A gift whose result was never confirmed",
        "provider_event": "A message from the processor",
        "payout": "A deposit",
        "outbox_email": "An email",
        "statement": "A year-end statement",
        "sign_in_request": "A sign-in link request",
        "events_catch_up": "Catching up on the processor's messages",
        "payout_account": "Reading the deposits of a processor account",
        "ops_job": "A daily task",
        "held_attempt": "A gift held for a person to check",
        "money_held": "Money held for a gift that was still open",
    },
    PrincipalKind: {
        "giver": "A giver",
        "user": "A church user",
        "operator": "The service operator",
        "system": "The program",
        "anonymous": "Someone not signed in",
    },
    AccessReason: {
        "giver_asked": "The giver asked",
        "fix_failed_gift": "To fix a gift that failed",
        "resend_statement": "To send a statement again",
        "correct_record": "To correct a record",
        "board_review": "A review by the board",
        "legal_request": "A legal request",
        "operator_emergency": "An emergency, by the service operator",
        "other": "Another reason",
    },
    UnmatchedReason: {
        "duplicate_payment": "A giver paid twice",
        "unknown_reference": "A payment that names no gift",
        "amount_differs": "A payment of a different amount than the gift",
        "gift_cancelled": "A payment for a gift already closed",
        "method_kind_differs": "A payment made another way than the gift",
    },
    FundStatus: {"active": "Open", "archived": "Closed"},
    UserStatus: {"invited": "Invited", "active": "Active", "disabled": "Turned off"},
    ProviderAccountStatus: {
        "pending": "Not in use yet",
        "active": "In use",
        "disabled": "No longer used",
    },
    ProviderMode: {"test": "Test", "live": "Live"},
    ProcessorName: {"fake": "The pretend processor", "stripe": "Stripe"},
    TenantStatus: {
        "pending": "Not open yet",
        "active": "Open for giving",
        "suspended": "Paused",
        "closed": "Closed",
    },
    ItemKind: {
        "unknown": "The result was never confirmed",
        "held": "Held for a person to check",
        "never_confirmed": "Closed without confirmation",
    },
}

ACTIONS: Final[Mapping[str, str]] = {
    "access.denied": "Was refused",
    "acknowledge_deposit_line": "Explained a line of a deposit",
    "audit.head_sent": "Sent the weekly record check",
    "change.applied": "A change took effect",
    "change.approved": "Approved a change",
    "change.cancelled": "Cancelled a change",
    "change.proposed": "Asked for a change",
    "change.stopped": "Stopped a change with the link in its email",
    "church.status": "Changed whether the church is open",
    "explain_unmatched_payment": "Explained a payment",
    "export_audit_log": "Downloaded the record",
    "export_church_data": "Downloaded the church's data",
    "gift.claim_confirmed": "Said a gift was theirs",
    "gift.claim_not_mine": "Said a gift was not theirs",
    "look_up_giver": "Opened one giver's record",
    "manage_funds": "Changed the funds",
    "manage_processor": "Changed the processor account",
    "manage_settings": "Changed the settings",
    "manage_users": "Changed people and roles",
    "operate_switches": "Used an off switch",
    "operator.access": "The service operator looked at the church's data",
    "payout.reopened": "A signed month's deposit changed",
    "payout.status_change_acknowledged": "Explained a deposit's change",
    "policy.applied": "A privacy change took effect",
    "policy.approved": "Approved a privacy change",
    "policy.proposed": "Asked for a privacy change",
    "policy.withdrawn": "Withdrew a privacy change",
    "processor.connect": "Connected a processor account",
    "provider.key_opened": "Used the processor key",
    "record_rate_decision": "Recorded the nonprofit card rate",
    "resend_statement": "Sent a statement again",
    "role.grant_cancelled": "Cancelled a new role",
    "role.granted": "Gave a role",
    "role.removed": "Took away a role",
    "schedule.changed": "Changed a repeating gift",
    "settings.update": "Changed the settings",
    "settle_unknown": "Asked the processor about a gift",
    "sign_in.code_confirmed": "Signed in with the app code",
    "sign_in.code_refused": "Typed a wrong app code",
    "sign_in.locked": "Was locked out after wrong codes",
    "sign_off_month": "Signed off a month",
    "switch.church": "Used the church's off switch",
    "switch.global": "Used the service's off switch",
    "unmatched.refund_seen": "A payment was refunded by the processor",
    "user.authenticator_reset": "Reset someone's app",
    "view_alerts": "Looked at the alerts",
    "view_audit_log": "Looked at the record",
    "view_deposit_lines": "Looked at a deposit's lines",
    "view_deposits": "Looked at a deposit",
    "view_rate_state": "Looked at the card rate",
    "view_totals": "Looked at the totals",
}

SUBJECTS: Final[Mapping[str, str]] = {
    "alerts": "The alerts",
    "audit_log": "The record",
    "church": "The church",
    "church_change": "A change to where gifts go or the contact address",
    "church_export": "The church's data",
    "deposit": "A deposit",
    "fund": "A fund",
    "gift": "A gift",
    "gift_attempt": "A charge",
    "gift_claim": "A gift given in someone's name",
    "giver": "A giver",
    "giver_record": "A giver's record",
    "month_signoff": "A month's sign-off",
    "payout": "A deposit",
    "payout_line": "A deposit line",
    "payment_method": "A card or bank account",
    "processor_account": "A processor account",
    "provider_account": "A processor account",
    "rate_state": "The card rate",
    "schedule": "A repeating gift",
    "settings": "The settings",
    "statement": "A statement",
    "switch": "An off switch",
    "totals": "The totals",
    "user": "A church user",
}


def plain(value: StrEnum) -> str:
    """The plain words for a status, kind or reason (``KeyError``: none written, which the
    tests catch before anyone sees it)."""
    return PLAIN[type(value)][value.value]


def plain_code(enum: type[StrEnum], code: str | None) -> str:
    """The plain words for a stored code of ``enum`` (empty for none)."""
    return "" if code is None else PLAIN[enum][enum(code).value]


def action(code: str) -> str:
    """A record entry's action in plain words."""
    return ACTIONS[code]


CODE_FILTERS: Final[Mapping[str, type[StrEnum]]] = {
    "actor": PrincipalKind,
    "reason": AccessReason,
    "processor": ProcessorName,
    "account_mode": ProviderMode,
    "account_status": ProviderAccountStatus,
    "user_status": UserStatus,
    "unmatched": UnmatchedReason,
    "church_status": TenantStatus,
}
"""Template filters for codes stored as text: each reads its enumeration's plain words."""


def code_filter(enum: type[StrEnum]) -> Callable[[str | None], str]:
    def words(code: str | None) -> str:
        return plain_code(enum, code)

    return words


def percent(basis_points: int) -> str:
    """Hundredths of a percent as a person writes a percent: 220 is "2.20%"."""
    whole, rest = divmod(int(basis_points), 100)
    return f"{whole}.{rest:02d}%"


def subject(code: str) -> str:
    """What a record entry is about, in plain words (an unknown kind is shown as "Other")."""
    return SUBJECTS.get(code, "Other")


__all__ = [
    "ACTIONS",
    "CODE_FILTERS",
    "PLAIN",
    "SUBJECTS",
    "action",
    "code_filter",
    "percent",
    "plain",
    "plain_code",
    "subject",
]
