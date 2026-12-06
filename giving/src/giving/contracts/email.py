# SPDX-License-Identifier: AGPL-3.0-or-later
"""The email contract (BUILD.md 4.6, decision D21). Built by P11.

Every email is first a row in ``outbox_emails`` (de-duplicated by ``dedupe_key``), then
rendered from a versioned template and handed to an ``EmailSender``. This build's sender
writes to the outbox and the console only: nothing leaves the machine. Every template is
marked DRAFT until the church approves its wording.

**How other packages ask for an email (review B1):** they call an ``EnqueueEmail``
**in the same transaction** as the change the email is about, so the email exists exactly
when the change commits. They never write ``outbox_emails`` themselves and never render
anything. The scheduler, checkout, webhooks, reconcile and sign-in all use it the same way.

**``EnqueueEmail`` is an object, not a module function (contract-gaps 4).** P11 builds one
``notify.Outbox(NotifyDeps(...))`` at start-up and that one instance is passed as
``enqueue_email=`` to every package; there is no ``notify.enqueue_email`` to import.

**Every email to officers carries the audit chain head** (``head_seq`` and the first 16 hex
characters of its hash, read when the email is rendered), and ``AUDIT_DIGEST`` sends it to
every officer weekly, so a cut chain is noticed within a week (decision 17).
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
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
    # Added after the Phase 1 reviews.
    GIFT_NOT_CONFIRMED = "gift_not_confirmed"  # to the giver: we could not confirm a charge
    #                                            and will not retry it (decision 2)
    GIFT_SKIPPED = "gift_skipped"  # to the giver: a recurring gift was skipped (decision 3, 35)
    STATEMENT_RESEND = "statement_resend"  # the steward re-sends a statement (contract-gaps 77)
    AUDIT_DIGEST = "audit_digest"  # weekly, to every officer: the chain head (decision 17)
    # Added in hardening fix A (item 1).
    SCHEDULE_PAUSED = "schedule_paused"  # to the giver: the church changed the account that
    #                                      receives gifts, so the repeating gift is paused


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
    OFFICERS = "officers"  # every active user holding the officer role, one email each; if
    #                        the church has none, its profile's contact address instead, and
    #                        that is recorded (decision 27). An alert is never dropped.
    OFFICERS_AND_CONTACT = "officers_and_contact"  # every active officer **and** the
    #                        church's contact address (outside the officers), for changes
    #                        one person must not make quietly (hardening fix A)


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
    # Added after the Phase 1 reviews (R1: nothing fails silently).
    EVENT_FAILED = "event_failed"  # a processor event could not be applied (webhooks F3)
    ITEM_SET_ASIDE = "item_set_aside"  # a stuck item set aside after its tries (R2)
    GIFT_FAILED_FINAL = "gift_failed_final"  # a gift that will not be tried again
    OUTCOME_NEVER_CONFIRMED = "outcome_never_confirmed"  # decision 2
    GIFT_SKIPPED = "gift_skipped"  # a recurring gift skipped (missed, switched off; decision 3)
    SIGN_IN_LOCKED = "sign_in_locked"  # five wrong codes locked a user (decision 21)
    STEWARD_GRANTED = "steward_granted"  # a steward grant made; cancellable for 24 h (16)
    AUTHENTICATOR_RESET = "authenticator_reset"  # a user's authenticator was reset (23)
    PAYOUT_REOPENED = "payout_reopened"  # a signed month's payout changed status (8)
    STATEMENT_UNSENT = "statement_unsent"  # a statement email given up after its tries (11)
    # Added at the integration.
    SCHEDULE_NOT_STARTED = "schedule_not_started"  # first gift paid, schedule not set up (R4)
    POLICY_CHANGED = "policy_changed"  # who may see what changed (review authz F11)
    # Added by the remaining screens (build-notes/screens.md item 1).
    POLICY_PROPOSED = "policy_proposed"  # an officer proposed a change a second must approve
    POLICY_APPROVED = "policy_approved"  # a second officer approved it: it is in force
    # Added in fix round 2 (C2).
    LATE_MONEY_RECORDED = "late_money_recorded"  # a gift never confirmed was paid after all
    # Added in fix round 3 (item 1).
    MONEY_HELD = "money_held"  # money for a gift still open arrived: the gift is stopped
    # Added in hardening fix A (sent to every officer and the church's contact address).
    ACCOUNT_CONNECTED = "account_connected"  # the church's first processor account is in use
    ACCOUNT_KEY_REPLACED = "account_key_replaced"  # a new key for the same processor account
    ACCOUNT_CHANGE_PROPOSED = "account_change_proposed"  # where gifts go is about to change
    ACCOUNT_CHANGE_APPROVED = "account_change_approved"  # a second officer agreed; 72 h left
    ACCOUNT_CHANGED = "account_changed"  # the new account now receives the church's gifts
    CHANGE_CANCELLED = "change_cancelled"  # a proposed change was cancelled or dropped
    OFFICER_GRANTED = "officer_granted"  # someone is being made an officer (24 h, cancellable)
    OFFICER_ADDED_BY_OPERATOR = "officer_added_by_operator"  # recovery: 72 h, cancel link
    CONTACT_CHANGE_PROPOSED = "contact_change_proposed"  # the contact address may change
    CONTACT_CHANGED = "contact_changed"  # the contact address changed
    POLICY_WAITING = "policy_waiting"  # a privacy change with no second officer: 7 days
    # Added at the join of fixes A and B (R3 F6): the owner of an address said a gift given
    # under it was not theirs. No amount, no name: the claim's id only.
    GIFT_NOT_MINE = "gift_not_mine"
    # Added after the confirming review (CONFIRM N1, N2, N3, N14; migration 0012).
    CONTACT_CHANGE_APPROVED = "contact_change_approved"  # approved: 7 days after delivery
    OFFICER_REMOVAL_PROPOSED = "officer_removal_proposed"  # 24 h after delivery, cancellable
    OFFICER_REMOVED = "officer_removed"  # an officer was removed, disabled or left
    CHANGE_STOPPED = "change_stopped"  # someone used a "Stop this change" link
    ACCOUNT_CHANGE_COMPLETE = "account_change_complete"  # 7 days on: givers asked now
    ACCOUNT_NOT_CONFIRMED = "account_not_confirmed"  # an active account without its MAC
    DELIVERY_NOT_PROVEN = "delivery_not_proven"  # an alert marked sent without its MAC
    # Added in the integrity round (CONFIRM-2; migration 0013).
    INTEGRITY_FAILED = "integrity_failed"  # a protected row failed its MAC: refused
    OFFICER_RESET_PROPOSED = "officer_reset_proposed"  # another officer's reset: 24 h, stop
    CHANGE_PAUSED = "change_paused"  # the contact address stopped it: it can be proposed again
    CHANGE_OVERRIDING_STOPS = "change_overriding_stops"  # stopped 3 times: 30 days, weekly
    # Added in the integrity leftovers (CONFIRM-3 Y9; migration 0016).
    INTEGRITY_RECOVERY_REQUESTED = "integrity_recovery_requested"  # 72 h, then rows accepted
    INTEGRITY_RECOVERED = "integrity_recovered"  # rows accepted; open changes cancelled
    STOP_LINKS_ENDED = "stop_links_ended"  # a master key retired: earlier links no longer work


STOP_LINK_ALERTS: Final = frozenset(
    {
        AlertCode.ACCOUNT_CHANGE_PROPOSED,
        AlertCode.ACCOUNT_CHANGE_APPROVED,
        AlertCode.CONTACT_CHANGE_PROPOSED,
        AlertCode.CONTACT_CHANGE_APPROVED,
        AlertCode.OFFICER_REMOVAL_PROPOSED,
        AlertCode.OFFICER_RESET_PROPOSED,
        AlertCode.CHANGE_OVERRIDING_STOPS,
    }
)
"""The alerts that announce a change and carry a "Stop this change" link for each recipient
(migration 0012 ``stop_tokens``). Their ``subject_id`` is the change's id."""

CHANGE_ALERTS: Final = frozenset(
    {
        *STOP_LINK_ALERTS,
        AlertCode.ACCOUNT_CHANGED,
        AlertCode.ACCOUNT_CHANGE_COMPLETE,
        AlertCode.CONTACT_CHANGED,
        AlertCode.OFFICER_REMOVED,
        AlertCode.CHANGE_CANCELLED,
        AlertCode.CHANGE_STOPPED,
        AlertCode.CHANGE_PAUSED,
    }
)
"""The alerts whose ``subject_id`` is a change (``church_changes.id``). They go to everyone
the program re-derives must be told of that change (``giving.integrity.recipients``): every
officer and the contact address when it was proposed and now, and officers removed, disabled
or reset in the last 30 days (fix-integrity item 3)."""

FORMER_OFFICERS_TOLD: Final = frozenset(
    {
        AlertCode.ACCOUNT_CHANGE_PROPOSED,
        AlertCode.ACCOUNT_CHANGE_APPROVED,
        AlertCode.ACCOUNT_CHANGED,
        AlertCode.ACCOUNT_CHANGE_COMPLETE,
        AlertCode.CONTACT_CHANGE_PROPOSED,
        AlertCode.CONTACT_CHANGE_APPROVED,
        AlertCode.CONTACT_CHANGED,
        AlertCode.CHANGE_CANCELLED,
        AlertCode.CHANGE_STOPPED,
        AlertCode.CHANGE_PAUSED,
        AlertCode.CHANGE_OVERRIDING_STOPS,
        AlertCode.OFFICER_RESET_PROPOSED,
    }
)
"""The alerts an officer removed or disabled in the last 30 days still receives (CONFIRM
N2): every step of a change to where the money goes or to the contact address."""


class AlertState(StrEnum):
    """How an officer alert stands, over every officer it went to (``PastAlert``)."""

    SENT = "sent"  # every copy was sent
    WAITING = "waiting"  # at least one copy is still queued
    NOT_SENT = "not_sent"  # a copy was given up (failed) and none is waiting
    CANCELLED = "cancelled"  # every copy was cancelled (for example mail switched off)


@dataclass(frozen=True, slots=True)
class PastAlert:
    """One officer alert as the alerts screen lists it (``notify.alerts``): what it was
    about (its code), the day it is about, when it was first queued, and how it stands.
    No subject id, no address and no parameter: nothing that names or singles out a giver."""

    code: AlertCode
    day: date
    queued_at: datetime
    state: AlertState
    copies: int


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
    TemplateKind.GIFT_NOT_CONFIRMED: frozenset({"gift_id", "attempt_id"}),
    TemplateKind.GIFT_SKIPPED: frozenset({"schedule_id", "day"}),
    TemplateKind.STATEMENT_RESEND: frozenset({"statement_id", "audit_seq"}),
    TemplateKind.AUDIT_DIGEST: frozenset(
        {"week", "head_seq", "head_hash", "sealed_count", "manifest"}
    ),
    TemplateKind.SCHEDULE_PAUSED: frozenset({"schedule_id", "day"}),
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
    TemplateKind.GIFT_NOT_CONFIRMED: ("attempt_id",),
    TemplateKind.GIFT_SKIPPED: ("schedule_id", "day"),
    TemplateKind.STATEMENT_RESEND: ("statement_id", "audit_seq"),
    TemplateKind.AUDIT_DIGEST: ("week",),
    TemplateKind.SCHEDULE_PAUSED: ("schedule_id", "day"),
}
"""Which parameters, in order, make each kind's de-duplication key: one receipt per gift,
one failure notice per attempt, one alert per (code, subject, day)."""

_DEDUPE_PART = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


def _canonical(value: object) -> str:
    """An id in its one spelling (lower-case canonical UUID text), so the same gift written
    two ways makes one key (review notify N8); any other value as it is."""
    text = str(value)
    try:
        return str(uuid.UUID(text))
    except ValueError:
        return text


def dedupe_key_for(kind: TemplateKind, params: Mapping[str, object]) -> str:
    """``<kind>:<part>[:<part>...]`` from ``DEDUPE_PARTS[kind]`` (the database checks the
    same pattern, so no address or sentence can be a key). Officers' alerts get one email
    per officer: P11 appends ``:<user id>`` itself when it fans out."""
    parts = [_canonical(params.get(name, "")) for name in DEDUPE_PARTS[kind]]
    if not all(_DEDUPE_PART.match(part) for part in parts):
        raise InvalidInput("de-duplication parts are ids and codes")
    return ":".join([kind.value, *parts])


def invite_cancel_mac(vault: KeyVault, tenant_id: TenantId, user_id: str) -> str:
    """The proof in the link that cancels an officer the operator added to a church with no
    active officer (hardening fix A item 3). The link goes only to the church's contact
    address, in ``AlertCode.OFFICER_ADDED_BY_OPERATOR``; it names the church user and carries
    this keyed MAC (the service key, so only the program can make one), so the address's
    owner can cancel without signing in. It cancels only a grant that has not yet taken
    effect, and does nothing else."""
    message = f"giving-cancel-officer-invite-v1|{tenant_id}|{_canonical(user_id)}".encode()
    return vault.service_mac(message).hex()


class ClaimLink(StrEnum):
    """What the link in a receipt for an unconfirmed gift does (R3 F6)."""

    CONFIRM = "confirm"
    NOT_MINE = "not-mine"


def claim_mac(vault: KeyVault, tenant_id: TenantId, claim_id: str, what: ClaimLink) -> str:
    """The proof in the receipt's links for a gift given under an address its owner has not
    confirmed (R3 F6): "this is mine" and "this was not me". The receipt goes only to that
    address, so whoever reads it may answer for the address without signing in. The MAC is
    the service key's (only the program can make one) over the church, the claim and the
    answer, so a link answers only its own claim, and only in its own way."""
    message = (
        f"giving-gift-claim-v1|{tenant_id}|{_canonical(claim_id)}|{ClaimLink(what).value}"
    ).encode()
    return vault.service_mac(message).hex()


def check_params(kind: TemplateKind, params: Mapping[str, object]) -> None:
    """Refuse parameters that are not exactly ``TEMPLATE_PARAMS[kind]``."""
    if set(params) != TEMPLATE_PARAMS[kind]:
        raise InvalidInput(f"{kind.value} takes exactly its own parameters")


class SlugLookup(Protocol):
    """A church's address slug from its id, for links in emails (contract-gaps 6). Built by
    I1 from ``TenancyApi.tenant_by_id`` in a ``service_tx``."""

    def slug_for(self, tenant_id: TenantId) -> str: ...


class StatementsApi(Protocol):
    """Year-end statements (P11 ``notify.Statements``; decision 11).

    * ``issue_year`` refuses (``Conflict``) while ``LedgerApi.unsettled_gifts_in_year`` is not
      zero, and before the year has ended in the church's zone.
    * ``reissue_for_giver`` re-makes the statement of every year in which the giver has a
      statement (queued **or** sent) whose content no longer matches the ledger; a queued
      version that is superseded is cancelled, never sent stale (review N1). Called after
      every correction and every gift that succeeds into a year that already has statements.
    * A statement email that fails is retried by delivery and, once given up, alerted
      (``AlertCode.STATEMENT_UNSENT``) and re-queued by the next ``issue_year`` or
      ``reissue_for_giver`` with a new try number in its key; never abandoned (review N4).
    * Sending and re-making a giver's year take one lock per (giver, year), so a re-make and a
      delivery never race (``LockName.STATEMENT``, review N3).
    """

    def issue_year(self, conn: Conn, year: int, *, vault: KeyVault, at: datetime) -> int: ...

    def reissue_for_giver(
        self, conn: Conn, giver_id: GiverId, *, vault: KeyVault, at: datetime
    ) -> list[int]: ...

    def resend_statement(
        self, conn: Conn, statement_id: str, *, audit_seq: int, vault: KeyVault, at: datetime
    ) -> OutboxEmailId | None:
        """Queue ``STATEMENT_RESEND`` for the latest version, keyed by the steward's audited
        ``resend_statement`` entry, so each deliberate re-send is one email."""
        ...


class EnqueueEmail(Protocol):
    """``notify.Outbox`` (P11): queue one email in the caller's ``tenant_tx``.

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
