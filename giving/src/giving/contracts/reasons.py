# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every "why" the program records, as a code (decision D27; review findings B3, B4).

No append-only or long-lived column holds free text. Where a record says why something
happened, it stores one of these codes; the database ``CHECK`` lists equal these
enumerations (a test compares them). Where a person must explain in their own words (the
steward's look-up), the words are **sealed** under the church's key
(``SealPurpose.AUDIT_REASON_NOTE``) and stored beside the code, never in plain text.

Codes are lower-case words joined by ``_``. Adding a code is a schema change (a new
migration), so this list is meant to be complete for this build.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Final


class GiftEventReason(StrEnum):
    """``gift_events.reason_code``: why a gift moved from one status to another."""

    GIFT_CREATED = "gift_created"  # null -> created (always the first event)
    CHECKOUT_OPENED = "checkout_opened"  # created -> pending (the giver was sent to the page)
    CHECKOUT_EXPIRED = "checkout_expired"  # pending -> cancelled (page abandoned)
    PROCESSOR_ACCEPTED = "processor_accepted"  # -> processing (bank debit on its way)
    PAYMENT_SUCCEEDED = "payment_succeeded"  # -> succeeded
    PAYMENT_FAILED = "payment_failed"  # -> failed (declined, returned before success)
    OUTCOME_UNKNOWN = "outcome_unknown"  # -> unknown (decision D19)
    RESOLVER_FOUND_PAYMENT = "resolver_found_payment"  # unknown -> what the processor reports
    RESOLVER_NOT_SENT = "resolver_not_sent"  # unknown -> failed: no longer written (decision
    #                                          2 replaced it with outcome_never_confirmed); kept
    #                                          because events are append-only
    GIVER_CANCELLED = "giver_cancelled"  # -> cancelled by the giver (Manage My Giving)
    SCHEDULE_CANCELLED = "schedule_cancelled"  # -> cancelled because its schedule ended
    PAYMENT_METHOD_BLOCKED = "payment_method_blocked"  # -> cancelled: method can't be used
    NOT_WANTED_AT_CHARGE_TIME = "not_wanted_at_charge_time"  # M9 re-check said no
    SWITCHED_OFF = "switched_off"  # -> cancelled: an off switch or the recurring pause
    OVER_DAILY_CEILING = "over_daily_ceiling"  # -> cancelled: the run would pass the ceiling
    PERSON_DECIDED = "person_decided"  # an officer settled an unknown gift by hand (M5)
    OUTCOME_NEVER_CONFIRMED = "outcome_never_confirmed"  # unknown -> failed: not found after
    #                                                      the window; never retried (dec. 2)
    RETRY_EXPIRED = "retry_expired"  # failed -> cancelled: no retry 10 days after due (dec. 4)


class RevocationReason(StrEnum):
    """``authorizations.revoked_reason_code``: why a giver's permission ended."""

    GIVER_STOPPED = "giver_stopped"
    GIVER_CHANGED_METHOD = "giver_changed_method"  # a new authorization replaces it
    GIVER_CHANGED_GIFT = "giver_changed_gift"  # new amount or dates: a new authorization
    SCHEDULE_CANCELLED = "schedule_cancelled"
    PAYMENT_METHOD_BLOCKED = "payment_method_blocked"
    PAYMENT_METHOD_REMOVED = "payment_method_removed"
    CHURCH_CLOSED = "church_closed"


class SwitchReason(StrEnum):
    """``service_switches.reason_code``: why the operator moved a service-wide switch."""

    INCIDENT = "incident"
    MAINTENANCE = "maintenance"
    CHURCH_REQUEST = "church_request"
    SECURITY_REVIEW = "security_review"
    TEST = "test"  # the regular test of the switch (S21)
    RESOLVED = "resolved"  # switched back on


class AccessReason(StrEnum):
    """``audit_log.reason_code``: why a person did something that needs a reason
    (``authz.REASON_REQUIRED``). ``OTHER`` needs a sealed note of at least
    ``authz.MIN_REASON_LENGTH`` characters; every other code may carry one."""

    GIVER_ASKED = "giver_asked"  # the giver asked for help with their own record
    FIX_FAILED_GIFT = "fix_failed_gift"
    RESEND_STATEMENT = "resend_statement"
    CORRECT_RECORD = "correct_record"
    BOARD_REVIEW = "board_review"  # the church's own audit or review
    LEGAL_REQUEST = "legal_request"
    OPERATOR_EMERGENCY = "operator_emergency"  # S15: the church is told
    OTHER = "other"


REASON_NOTE_REQUIRED: Final[frozenset[AccessReason]] = frozenset({AccessReason.OTHER})
"""Access reasons that need the person's own words (sealed) as well as the code."""


class UnmatchedReason(StrEnum):
    """``unmatched_payments.reason_code``: why a payment the processor reports has no gift.

    For example a giver with two browser tabs paid twice for one gift: the second payment
    cannot be the gift's (``gifts.payment_ref`` is unique and frozen), so it is recorded here
    and the officers are alerted to refund it in the processor's dashboard (decision D20)."""

    DUPLICATE_PAYMENT = "duplicate_payment"  # the gift it names already has a payment
    UNKNOWN_REFERENCE = "unknown_reference"  # it names no gift of ours, or none at all
    AMOUNT_DIFFERS = "amount_differs"  # it names a gift but the amount is not the gift's
    GIFT_CANCELLED = "gift_cancelled"  # it names a gift that was cancelled (contract-gaps 18)
    METHOD_KIND_DIFFERS = "method_kind_differs"  # paid by another method kind (decision 5)


class UnmatchedResolution(StrEnum):
    """``unmatched_payments.resolution_code``: what an officer decided."""

    REFUNDED_BY_CHURCH = "refunded_by_church"  # refunded in the processor's dashboard
    NOT_A_GIFT = "not_a_gift"  # not giving at all (for example a test by the church)
    REFUND_SEEN = "refund_seen"  # the processor's own refund line, of its whole amount, was
    #                              seen in a deposit: recorded by the program, no person
    #                              (hardening fix A item 4; migration 0009)
    # "kept as new gift" is removed until a flow makes a real gift of it (decision 36).


class LineAcknowledgement(StrEnum):
    """``payout_lines.ack_code`` / ``payouts.ack_code``: why an officer accepted a processor
    line or payout the books cannot explain (decision 8). Every acknowledgement also needs a
    sealed note (the officer's own words) and a fresh code, and is audited."""

    PROCESSOR_RESERVE = "processor_reserve"  # money held back or released by the processor
    PROCESSOR_ADJUSTMENT = "processor_adjustment"  # the processor's own correction
    PAYOUT_RESENT = "payout_resent"  # money of a failed payout sent again
    PAYOUT_FAILED = "payout_failed"  # a payout the bank refused; its money comes back later
    FEES_BILLED_SEPARATELY = "fees_billed_separately"  # a lump fee line
    OTHER = "other"
