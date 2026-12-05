# SPDX-License-Identifier: AGPL-3.0-or-later
"""The email contract (BUILD.md 4.6, decision D21). Built by P11.

Every email is first a row in ``outbox_emails`` (de-duplicated by ``dedupe_key``), then
rendered from a versioned template and handed to an ``EmailSender``. This build's sender
writes to the outbox and the console only: nothing leaves the machine. Every template is
marked DRAFT until the church approves its wording.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from giving.core.errors import InvalidInput
from giving.core.ids import OutboxEmailId, TenantId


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
