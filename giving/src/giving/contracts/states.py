# SPDX-License-Identifier: AGPL-3.0-or-later
"""The remaining status vocabularies stored in the database (migration 0001).

Each value list equals the matching ``CHECK`` constraint; ``tests/integration`` compares.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Final


class TenantStatus(StrEnum):
    """A church. Created ``pending`` by the database function ``create_tenant``; every change
    goes through ``set_tenant_status``, which refuses ``active`` unless the church has an
    active processor account (whose ``CHECK`` proves the key safe and able to take
    payments) and a complete profile (decision D31)."""

    PENDING = "pending"  # being set up; takes no gifts
    ACTIVE = "active"  # takes gifts (subject to the switches)
    SUSPENDED = "suspended"  # stopped by the operator; nothing is charged, nothing is lost
    CLOSED = "closed"  # final


_T = TenantStatus

TENANT_TRANSITIONS: Final[frozenset[tuple[TenantStatus, TenantStatus]]] = frozenset(
    {
        (_T.PENDING, _T.ACTIVE),
        (_T.PENDING, _T.CLOSED),
        (_T.ACTIVE, _T.PENDING),  # for example while its processor account is replaced
        (_T.ACTIVE, _T.SUSPENDED),
        (_T.ACTIVE, _T.CLOSED),
        (_T.SUSPENDED, _T.ACTIVE),
        (_T.SUSPENDED, _T.CLOSED),
    }
)
"""Every allowed church status change; the database function ``tenant_transition_allowed``
is generated from it (a test compares them). ``closed`` is final."""


class ProcessorName(StrEnum):
    FAKE = "fake"  # FakeProvider: tests and development only
    STRIPE = "stripe"


class ProviderMode(StrEnum):
    TEST = "test"
    LIVE = "live"


class ProviderAccountStatus(StrEnum):
    PENDING = "pending"  # key pasted, not yet probed or not safe
    ACTIVE = "active"  # probed and safe (enforced by a CHECK)
    DISABLED = "disabled"


class GlobalSwitch(StrEnum):
    """The service-wide off switches (``service_switches``; ENGINEERING-STANDARDS S21).

    ``all_giving``: no new gift of any kind, at any church. ``recurring_runs``: the scheduler
    charges nothing at any church. Both rows exist from migration 0001, set to "on".
    ``outgoing_mail`` (migration 0004): the jobs that send mail (outbox delivery and the
    sign-in queue, ``giving.ops``) send nothing at any church; what is queued stays queued.
    """

    ALL_GIVING = "all_giving"
    RECURRING_RUNS = "recurring_runs"
    OUTGOING_MAIL = "outgoing_mail"


class RateState(StrEnum):
    """The nonprofit rate check (PLAN part 3.2)."""

    NOT_APPLIED = "not_applied"
    APPLIED = "applied"
    CHURCH_SAYS_APPROVED = "church_says_approved"
    VERIFIED = "verified"
    MISMATCH = "mismatch"  # the alarm: "Rate no longer matches"


RATE_CHECK_CLEAN_MATCHES_TO_VERIFY: Final = 2
"""PLAN 3.2: "After two clean gifts in a row match, the state becomes Verified"."""


class ReconcileStatus(StrEnum):
    PENDING = "pending"  # not yet checked; a month with one cannot be signed off
    MATCHED = "matched"  # every line matched to the cent
    MISMATCH = "mismatch"  # a month with one cannot be signed off (trigger)


class ProviderEventOutcome(StrEnum):
    RECEIVED = "received"
    APPLIED = "applied"
    IGNORED = "ignored"
    RETRY_LATER = "retry_later"  # our own record was not ready yet
    FAILED = "failed"  # final; always with an officer alert (R1)
    SKIPPED = "skipped"  # no object id, or a kind we do not act on (decision 31)


class SchedulerRunOutcome(StrEnum):
    RUNNING = "running"
    COMPLETED = "completed"
    STOPPED_CEILING = "stopped_ceiling"  # the church's daily ceiling would have been passed
    STOPPED_SWITCH = "stopped_switch"  # an off switch or the recurring pause
    FAILED = "failed"


class UserStatus(StrEnum):
    INVITED = "invited"  # has not yet signed in and enrolled an authenticator
    ACTIVE = "active"
    DISABLED = "disabled"


class LoginPurpose(StrEnum):
    GIVER_SIGN_IN = "giver_sign_in"
    USER_SIGN_IN = "user_sign_in"  # the emailed link; a TOTP code is also always needed (D16)


class SubjectKind(StrEnum):
    """Who a sign-in token or session belongs to."""

    GIVER = "giver"
    USER = "user"


class DataKeyKind(StrEnum):
    """A church's data keys (``tenant_keys.kind``). One family each, versioned."""

    SEAL = "seal"  # AES-256-GCM key for sealed values
    INDEX = "index"  # HMAC-SHA256 key for blind indexes
    AUDIT = "audit"  # HMAC-SHA256 key for the audit entries' MACs (hardening fix A item 7)


class SignInRequestStatus(StrEnum):
    """``sign_in_requests.status`` (decision 22)."""

    QUEUED = "queued"
    PROCESSED = "processed"  # a link was sent, or the email is not known: the same to anyone
    SET_ASIDE = "set_aside"


class StuckItemStatus(StrEnum):
    """``stuck_items.status`` (R1, R2)."""

    FAILING = "failing"  # failed at least once, still being tried
    SET_ASIDE = "set_aside"  # tried ``SET_ASIDE_AFTER_TRIES`` times; alerted; skipped by sweeps
    RESOLVED = "resolved"  # it later succeeded, or a person dealt with it


class UnmatchedStatus(StrEnum):
    """``unmatched_payments.status``: an officer has not, or has, decided what it was."""

    OPEN = "open"
    RESOLVED = "resolved"
