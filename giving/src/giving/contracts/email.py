# SPDX-License-Identifier: AGPL-3.0-or-later
"""The email contract (BUILD.md 4.6, decision D21). Built by P11.

Every email is first a row in ``outbox_emails`` (de-duplicated by ``dedupe_key``), then
rendered from a versioned template and handed to an ``EmailSender``. This build's sender
writes to the outbox and the console only: nothing leaves the machine. Every template is
marked DRAFT until the church approves its wording.

**How other packages ask for an email (review B1):** they call ``EnqueueEmail`` (P11's
``notify.enqueue_email``) **in the same transaction** as the change the email is about, so
the email exists exactly when the change commits. They never write ``outbox_emails``
themselves and never render anything. The scheduler, checkout, webhooks, reconcile and
sign-in all use it the same way.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Final, Protocol

from giving.core.errors import InvalidInput
from giving.core.ids import GiverId, OutboxEmailId, TenantId, UserId

if TYPE_CHECKING:
    from giving.contracts.audit import JsonValue
    from giving.contracts.vault import KeyVault
    from giving.db.pool import Conn


class TemplateKind(StrEnum):
    """Every kind of email the program sends. ``outbox_emails.kind`` allows exactly these."""

    # To givers
    GIFT_RECEIPT = "gift_receipt"
    GIFT_FAILED = "gift_failed"  # a gift did not go through; how to fix it
    SCHEDULE_CONFIRMATION = "schedule_confirmation"  # with a copy of the authorization
    SCHEDULE_CHANGED = "schedule_changed"
    SCHEDULE_CANCELLED = "schedule_cancelled"
    PAYMENT_METHOD_BLOCKED = "payment_method_blocked"
    YEAR_END_STATEMENT = "year_end_statement"
    CORRECTED_STATEMENT = "corrected_statement"
    GIVER_SIGN_IN_LINK = "giver_sign_in_link"
    # To church users
    USER_SIGN_IN_LINK = "user_sign_in_link"
    OFFICER_ALERT = "officer_alert"  # ceiling reached, deposit mismatch, rate alarm, self-check
    AUDIT_MONTHLY_SUMMARY = "audit_monthly_summary"
    OPERATOR_ACCESS_NOTICE = "operator_access_notice"  # S15: the church is told of any access


class OutboxStatus(StrEnum):
    QUEUED = "queued"
    SENT = "sent"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class OutgoingEmail:
    """One rendered email. ``repr`` hides the address, subject and bodies, which can name a
    person and an amount, so that a log line can never carry them."""

    outbox_id: OutboxEmailId
    tenant_id: TenantId
    kind: TemplateKind
    template_version: str
    dedupe_key: str
    to_address: str
    subject: str
    text_body: str
    html_body: str | None = None

    def __post_init__(self) -> None:
        if "@" not in self.to_address or any(c in self.to_address for c in "\r\n "):
            raise InvalidInput("to_address is not a single email address")
        if any(c in self.subject for c in "\r\n"):
            raise InvalidInput("the subject must be one line")
        if not self.template_version or not self.dedupe_key:
            raise InvalidInput("template_version and dedupe_key are required")

    def __repr__(self) -> str:
        return (
            f"OutgoingEmail(outbox_id={self.outbox_id}, tenant_id={self.tenant_id}, "
            f"kind={self.kind.value}, template_version={self.template_version!r}, <hidden>)"
        )


class EmailSender(Protocol):
    """Delivers one email. Must not log the address, subject or body."""

    def send(self, msg: OutgoingEmail) -> None: ...


# --- Asking for an email -------------------------------------------------------------------


class RecipientKind(StrEnum):
    GIVER = "giver"  # the giver's own address, from their sealed identity
    USER = "user"  # one church user's address
    OFFICERS = "officers"  # every active user holding the officer role, one email each


@dataclass(frozen=True, slots=True)
class Recipient:
    """Who an email is for, by our ids. P11 opens the address (with a ``SYSTEM`` decision
    for ``Action.SEND_MESSAGE``) and stores it sealed in ``recipient_sealed`` when the email
    is queued, so the outbox row records exactly which address it went to (PLAN 4.5)."""

    kind: RecipientKind
    giver_id: GiverId | None = None
    user_id: UserId | None = None

    def __post_init__(self) -> None:
        if (self.kind is RecipientKind.GIVER) != (self.giver_id is not None):
            raise InvalidInput("giver_id is set exactly for a giver recipient")
        if (self.kind is RecipientKind.USER) != (self.user_id is not None):
            raise InvalidInput("user_id is set exactly for a user recipient")


class AlertCode(StrEnum):
    """What an ``officer_alert`` is about (its ``alert`` parameter)."""

    DAILY_CEILING_REACHED = "daily_ceiling_reached"
    DEPOSIT_MISMATCH = "deposit_mismatch"
    RATE_MISMATCH = "rate_mismatch"
    SELF_CHECK_FAILED = "self_check_failed"
    UNMATCHED_PAYMENT = "unmatched_payment"
    UNKNOWN_NEEDS_PERSON = "unknown_needs_person"
    SWITCH_CHANGED = "switch_changed"
    PROVIDER_KEY_UNSAFE = "provider_key_unsafe"


TEMPLATE_PARAMS: Final[Mapping[TemplateKind, frozenset[str]]] = {
    TemplateKind.GIFT_RECEIPT: frozenset({"gift_id"}),
    TemplateKind.GIFT_FAILED: frozenset({"gift_id", "attempt_id", "failure_code"}),
    TemplateKind.SCHEDULE_CONFIRMATION: frozenset({"schedule_id", "authorization_id"}),
    TemplateKind.SCHEDULE_CHANGED: frozenset({"schedule_id", "authorization_id"}),
    TemplateKind.SCHEDULE_CANCELLED: frozenset({"schedule_id"}),
    TemplateKind.PAYMENT_METHOD_BLOCKED: frozenset({"payment_method_id", "failure_code"}),
    TemplateKind.YEAR_END_STATEMENT: frozenset({"statement_id"}),
    TemplateKind.CORRECTED_STATEMENT: frozenset({"statement_id"}),
    TemplateKind.GIVER_SIGN_IN_LINK: frozenset({"login_token_id", "token"}),
    TemplateKind.USER_SIGN_IN_LINK: frozenset({"login_token_id", "token"}),
    TemplateKind.OFFICER_ALERT: frozenset({"alert", "subject_id", "day"}),
    TemplateKind.AUDIT_MONTHLY_SUMMARY: frozenset({"month", "head_seq", "head_hash"}),
    TemplateKind.OPERATOR_ACCESS_NOTICE: frozenset({"audit_seq"}),
}
"""The exact parameter keys of each kind. Parameters are **ids and codes** (``day`` and
``month`` as ``YYYY-MM-DD`` / ``YYYY-MM``); the template reads the current rows (amount,
fund name, date) when it renders. The only secret is ``token`` in the sign-in links: P11
overwrites ``params_sealed`` with a sealed empty object once the email is sent or given up.
``AUDIT_MONTHLY_SUMMARY`` carries the chain head so officers hold a copy of it outside the
database (review L7)."""

DEDUPE_PARTS: Final[Mapping[TemplateKind, tuple[str, ...]]] = {
    TemplateKind.GIFT_RECEIPT: ("gift_id",),
    TemplateKind.GIFT_FAILED: ("attempt_id",),
    TemplateKind.SCHEDULE_CONFIRMATION: ("schedule_id", "authorization_id"),
    TemplateKind.SCHEDULE_CHANGED: ("schedule_id", "authorization_id"),
    TemplateKind.SCHEDULE_CANCELLED: ("schedule_id",),
    TemplateKind.PAYMENT_METHOD_BLOCKED: ("payment_method_id",),
    TemplateKind.YEAR_END_STATEMENT: ("statement_id",),
    TemplateKind.CORRECTED_STATEMENT: ("statement_id",),
    TemplateKind.GIVER_SIGN_IN_LINK: ("login_token_id",),
    TemplateKind.USER_SIGN_IN_LINK: ("login_token_id",),
    TemplateKind.OFFICER_ALERT: ("alert", "subject_id", "day"),
    TemplateKind.AUDIT_MONTHLY_SUMMARY: ("month",),
    TemplateKind.OPERATOR_ACCESS_NOTICE: ("audit_seq",),
}
"""Which parameters, in order, make each kind's de-duplication key: one receipt per gift,
one failure notice per attempt, one alert per (code, subject, day)."""

_DEDUPE_PART = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


def dedupe_key_for(kind: TemplateKind, params: Mapping[str, object]) -> str:
    """``<kind>:<part>[:<part>...]`` from ``DEDUPE_PARTS[kind]`` (the database checks the
    same pattern, so no address or sentence can be a key). Officers' alerts get one email
    per officer: P11 appends ``:<user id>`` itself when it fans out."""
    parts = [str(params.get(name, "")) for name in DEDUPE_PARTS[kind]]
    if not all(_DEDUPE_PART.match(part) for part in parts):
        raise InvalidInput("de-duplication parts are ids and codes")
    return ":".join([kind.value, *parts])


def check_params(kind: TemplateKind, params: Mapping[str, object]) -> None:
    """Refuse parameters that are not exactly ``TEMPLATE_PARAMS[kind]``."""
    if set(params) != TEMPLATE_PARAMS[kind]:
        raise InvalidInput(f"{kind.value} takes exactly its own parameters")


class EnqueueEmail(Protocol):
    """``notify.enqueue_email`` (P11): queue one email in the caller's ``tenant_tx``.

    Checks ``params`` with ``check_params``, builds ``dedupe_key_for(kind, params)``,
    seals the recipient's address and the parameters, and inserts the outbox row with the
    kind's current template version. Returns the new row's id, or ``None`` if an email with
    that key already exists (a repeat is harmless). ``send_after`` defaults to ``at``.
    """

    def __call__(
        self,
        conn: Conn,
        *,
        kind: TemplateKind,
        recipient: Recipient,
        params: Mapping[str, JsonValue],
        vault: KeyVault,
        at: datetime,
        send_after: datetime | None = None,
    ) -> OutboxEmailId | None: ...
