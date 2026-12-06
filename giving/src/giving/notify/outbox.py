# SPDX-License-Identifier: AGPL-3.0-or-later
"""Queueing an email: ``enqueue_email`` (``contracts.email.EnqueueEmail``).

Every package asks for an email by calling ``Outbox`` in the same ``tenant_tx`` as the
change the email is about, so the email exists exactly when the change commits. This
module:

1. refuses parameters that are not exactly the kind's (``check_params``) or not ids and
   codes of the right shape, and writes every id in its one spelling (review N8);
2. refuses a recipient of the wrong kind for the template, and **refuses to send a giver
   something about another giver's record** (a receipt for someone else's gift, a
   statement that is not theirs);
3. builds the de-duplication key; if an email with that key exists already, does nothing
   and returns ``None`` ("nothing is sent twice");
4. opens the recipient's address (with an allowing ``SEND_MESSAGE`` decision from
   ``authz.decide``), seals it and the parameters under the church's key, and inserts one
   ``queued`` outbox row (one per officer for ``officers``, the key ending ``:<user id>``).

**Officers' emails are never dropped** (decision 27, contract-gaps 75): a church with no
active officer has them sent to its profile's contact address, in a row whose key ends
``:contact`` (that row is the record). With no contact address either, nothing can be sent;
the failure is recorded in ``stuck_items`` (``no_recipient``), which the self-check counts.

**Queueing again** (``queue_again``): a giver's email that must go out again as a new row (a
statement given up after its tries, review N4; an email whose giver changed address after it
was queued, review N5) gets the original key plus ``:<tag>``, so each re-queue is one row.

Nothing is rendered here: the template reads the current rows when it is sent.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import Final, cast
from uuid import UUID

from giving.contracts.audit import JsonValue
from giving.contracts.authz import Resource, ResourceKind
from giving.contracts.email import (
    CHANGE_ALERTS,
    FORMER_OFFICERS_TOLD,
    AlertCode,
    Recipient,
    RecipientKind,
    TemplateKind,
    check_params,
    dedupe_key_for,
)
from giving.contracts.ledger import GiverStatus
from giving.contracts.provider import FailureCode
from giving.contracts.stuck import StuckKind
from giving.contracts.vault import KeyVault, Sealed, SealPurpose, place
from giving.core.clock import local_date
from giving.core.errors import GivingError, InvalidId, InvalidInput, PermissionDenied
from giving.core.ids import (
    GiftId,
    GiverId,
    OutboxEmailId,
    PaymentMethodId,
    TenantId,
    UserId,
    parse_id,
)
from giving.db.pool import Conn
from giving.db.stuck import stuck_items
from giving.integrity import events as integrity_events
from giving.integrity import manifest, recipients
from giving.integrity import rows as integrity_rows
from giving.integrity.changes import read_change
from giving.notify import repository as repo
from giving.notify.deps import NotifyDeps, require_send
from giving.notify.templates import TEMPLATE_VERSIONS

T = TemplateKind
_WEEK: Final = re.compile(r"^[0-9]{4}-W(0[1-9]|[1-4][0-9]|5[0-3])$")
_MANIFEST: Final = re.compile(r"^(none|[0-9]{1,18}:[0-9a-f]{16})$")

GIVER_KINDS: Final[frozenset[TemplateKind]] = frozenset(
    {
        T.GIFT_RECEIPT,
        T.GIFT_FAILED,
        T.SCHEDULE_CONFIRMATION,
        T.SCHEDULE_CHANGED,
        T.SCHEDULE_CANCELLED,
        T.PAYMENT_METHOD_BLOCKED,
        T.YEAR_END_STATEMENT,
        T.CORRECTED_STATEMENT,
        T.GIVER_SIGN_IN_LINK,
        T.GIFT_NOT_CONFIRMED,
        T.GIFT_SKIPPED,
        T.STATEMENT_RESEND,
        T.SCHEDULE_PAUSED,
    }
)
OFFICER_KINDS: Final[frozenset[TemplateKind]] = frozenset(
    {T.OFFICER_ALERT, T.AUDIT_MONTHLY_SUMMARY, T.OPERATOR_ACCESS_NOTICE, T.AUDIT_DIGEST}
)
RECIPIENT_FOR: Final[Mapping[TemplateKind, RecipientKind]] = {
    **dict.fromkeys(GIVER_KINDS, RecipientKind.GIVER),
    T.USER_SIGN_IN_LINK: RecipientKind.USER,
    **dict.fromkeys(OFFICER_KINDS, RecipientKind.OFFICERS),
}
"""Who each kind may go to. Giver emails go only to the giver whose record it is."""

SIGN_IN_KINDS: Final[frozenset[TemplateKind]] = frozenset(
    {T.GIVER_SIGN_IN_LINK, T.USER_SIGN_IN_LINK}
)
"""The kinds whose parameters hold a secret (the token): wiped once sent or given up."""

STATEMENT_KINDS: Final[frozenset[TemplateKind]] = frozenset(
    {T.YEAR_END_STATEMENT, T.CORRECTED_STATEMENT, T.STATEMENT_RESEND}
)
GIFT_KINDS: Final[frozenset[TemplateKind]] = frozenset(
    {T.GIFT_RECEIPT, T.GIFT_FAILED, T.GIFT_NOT_CONFIRMED}
)
SCHEDULE_KINDS: Final[frozenset[TemplateKind]] = frozenset(
    {
        T.SCHEDULE_CONFIRMATION,
        T.SCHEDULE_CHANGED,
        T.SCHEDULE_CANCELLED,
        T.GIFT_SKIPPED,
        T.SCHEDULE_PAUSED,
    }
)

ID_PARAMS: Final = frozenset(
    {
        "gift_id",
        "attempt_id",
        "schedule_id",
        "authorization_id",
        "payment_method_id",
        "statement_id",
        "login_token_id",
    }
)
CONTACT_SUFFIX: Final = "contact"
_CODE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")  # the de-duplication part's own shape (N11)
_TOKEN = re.compile(r"^[A-Za-z0-9_-]{20,200}$")
_HASH = re.compile(r"^[0-9a-f]{64}$")
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MONTH = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_TAG = re.compile(r"^[a-z][0-9]{1,4}$")


def _whole(value: JsonValue, name: str, minimum: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise InvalidInput(f"{name} must be a whole number of at least {minimum}")


def _text(value: JsonValue, name: str) -> str:
    if not isinstance(value, str):
        raise InvalidInput(f"{name} must be text")
    return value


def validate_params(kind: TemplateKind, params: Mapping[str, JsonValue]) -> None:
    """Exactly the kind's keys, each an id or code of the right shape. No sentence, name or
    address can be a parameter (decision D27)."""
    check_params(kind, params)
    for name, value in params.items():
        try:
            _check_one(name, value)
        except ValueError as exc:  # an unknown code, or a date that does not exist
            raise InvalidInput(f"{name} is not a known code or date") from exc


def canonical_params(params: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
    """The parameters with every id in its one spelling (lower case), so the key, the sealed
    copy and every comparison use the same text (review N8). Call after ``validate_params``."""
    return {
        name: str(parse_id(_text(value, name))) if name in ID_PARAMS else value
        for name, value in params.items()
    }


def _check_one(name: str, value: JsonValue) -> None:
    if name in ID_PARAMS:
        parse_id(_text(value, name))
    elif name == "failure_code":
        FailureCode(_text(value, name))
    elif name == "alert":
        AlertCode(_text(value, name))
    elif name == "subject_id":
        if not _CODE.match(_text(value, name)):
            raise InvalidInput("subject_id must be an id")
    elif name == "day":
        text = _text(value, name)
        if not _DAY.match(text):
            raise InvalidInput("day must be YYYY-MM-DD")
        date.fromisoformat(text)
    elif name == "month":
        if not _MONTH.match(_text(value, name)):
            raise InvalidInput("month must be YYYY-MM")
    elif name in {"head_seq", "sealed_count"}:
        _whole(value, name, 0)
    elif name == "head_hash":
        if not _HASH.match(_text(value, name)):
            raise InvalidInput("head_hash must be 64 lower-case hex digits")
    elif name == "audit_seq":
        _whole(value, name, 1)
    elif name == "week":
        if not _WEEK.match(_text(value, name)):
            raise InvalidInput("week must be YYYY-Www")
    elif name == "manifest":
        if not _MANIFEST.match(_text(value, name)):
            raise InvalidInput("manifest must be VERSION:FINGERPRINT or none")
    else:  # the only other parameter of any kind is the sign-in token
        if not _TOKEN.match(_text(value, name)):
            raise InvalidInput("a sign-in token is URL-safe base64")


def _param_id(params: Mapping[str, object], name: str) -> UUID:
    return parse_id(str(params[name]))


class Outbox:
    """``notify.enqueue_email``: an ``EnqueueEmail`` built from the other packages' APIs.

    The integrator makes one at start-up (``Outbox(deps)``) and hands it to every package
    that queues email. See the module docstring for what one call does.
    """

    def __init__(self, deps: NotifyDeps) -> None:
        self._deps = deps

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
    ) -> OutboxEmailId | None:
        return self._queue(conn, kind, recipient, params, vault, at, send_after, tag=None)

    def queue_again(
        self,
        conn: Conn,
        *,
        kind: TemplateKind,
        recipient: Recipient,
        params: Mapping[str, JsonValue],
        tag: str,
        vault: KeyVault,
        at: datetime,
        send_after: datetime | None = None,
    ) -> OutboxEmailId | None:
        """Queue a giver's email again as a new row keyed ``<key>:<tag>`` (a letter and a
        number, such as ``t2`` for a statement's second try). Every check of a first queueing
        applies; ``None`` if that tag was used already."""
        if not _TAG.match(tag) or recipient.kind is not RecipientKind.GIVER:
            raise InvalidInput("only a giver's email is queued again, with a short tag")
        return self._queue(conn, kind, recipient, params, vault, at, send_after, tag=tag)

    def _queue(
        self,
        conn: Conn,
        kind: TemplateKind,
        recipient: Recipient,
        params: Mapping[str, JsonValue],
        vault: KeyVault,
        at: datetime,
        send_after: datetime | None,
        *,
        tag: str | None,
    ) -> OutboxEmailId | None:
        validate_params(kind, params)
        if RECIPIENT_FOR[kind] is not recipient.kind and not (
            kind in OFFICER_KINDS and recipient.kind is RecipientKind.OFFICERS_AND_CONTACT
        ):
            raise InvalidInput(f"{kind.value} does not go to a {recipient.kind.value} recipient")
        canon = canonical_params(params)
        tenant_id = repo.current_church(conn)
        self._check_owner(conn, kind, recipient, canon)
        key = dedupe_key_for(kind, canon)
        if tag is not None:
            key = f"{key}:{tag}"
        params_json = json.dumps(canon, sort_keys=True, separators=(",", ":"))
        targets = self._targets(conn, tenant_id, recipient, key, vault, at, canon)
        first: OutboxEmailId | None = None
        for row_key, address in targets:
            made = self.insert_row(
                conn, tenant_id, kind=kind, dedupe_key=row_key, address=address,
                params_json=params_json, vault=vault, at=at, send_after=send_after or at,
            )  # fmt: skip
            first = first or made
        return first

    def insert_row(
        self,
        conn: Conn,
        tenant_id: TenantId,
        *,
        kind: TemplateKind,
        dedupe_key: str,
        address: str,
        params_json: str,
        vault: KeyVault,
        at: datetime,
        send_after: datetime,
        template_version: str | None = None,
    ) -> OutboxEmailId | None:
        """Write one queued row (under ``template_version``, the kind's own unless given): the
        address and parameters sealed to this row, and the row's MAC over its kind, wording
        version, key, exact address and parameters (``giving.integrity.rows.outbox``): the
        sender sends nothing else (CONFIRM-2 X2)."""
        outbox_id = OutboxEmailId(uuid.uuid4())
        version = template_version or TEMPLATE_VERSIONS[kind]
        bound = integrity_rows.outbox(
            outbox_id, kind=kind.value, template_version=version,
            dedupe_key=dedupe_key, address=address, params_json=params_json,
        )  # fmt: skip
        return repo.insert_outbox(
            conn,
            outbox_id=outbox_id,
            row_mac=integrity_rows.mac(conn, tenant_id, bound, vault=vault, at=at),
            tenant_id=tenant_id,
            kind=kind,
            template_version=version,
            recipient_sealed=self.seal(
                conn, tenant_id, outbox_id, address.encode(), SealPurpose.OUTBOX_RECIPIENT, vault
            ),
            params_sealed=self.seal(
                conn, tenant_id, outbox_id, params_json.encode(), SealPurpose.OUTBOX_PARAMS, vault
            ),
            dedupe_key=dedupe_key,
            at=at,
            send_after=send_after,
        )

    # --- Whose record is it -------------------------------------------------------------

    def _check_owner(
        self,
        conn: Conn,
        kind: TemplateKind,
        recipient: Recipient,
        params: Mapping[str, JsonValue],
    ) -> None:
        """A giver email is about the giver's own record, and a user's sign-in link is that
        user's. Anything else is refused before an address is opened."""
        if kind in OFFICER_KINDS:
            return
        if kind is T.USER_SIGN_IN_LINK:
            _, user = repo.login_token_owner(conn, _param_id(params, "login_token_id"))
            if user != recipient.user_id:
                raise PermissionDenied("this sign-in link is not this user's")
            return
        if self.owner_of(conn, kind, params) != recipient.giver_id:
            raise PermissionDenied("a giver is only ever sent their own records")

    def owner_of(
        self, conn: Conn, kind: TemplateKind, params: Mapping[str, object]
    ) -> GiverId | None:
        """The giver whose record a giver email is about (``None`` for a sign-in link that
        is a user's). A confirmation's authorization must be its schedule's own."""
        ledger, givers = self._deps.ledger, self._deps.givers
        if kind in GIFT_KINDS:
            return ledger.get_gift(conn, GiftId(_param_id(params, "gift_id"))).giver_id
        if kind in SCHEDULE_KINDS:
            schedule = repo.get_schedule(conn, _param_id(params, "schedule_id"))
            if (
                "authorization_id" in params
                and str(schedule.authorization_id) != params["authorization_id"]
            ):
                raise PermissionDenied("this authorization is not the schedule's own")
            return schedule.giver_id
        if kind is T.PAYMENT_METHOD_BLOCKED:
            method_id = PaymentMethodId(_param_id(params, "payment_method_id"))
            return givers.get_payment_method(conn, method_id).giver_id
        if kind in STATEMENT_KINDS:
            return repo.get_statement(conn, _param_id(params, "statement_id")).giver_id
        giver, _ = repo.login_token_owner(conn, _param_id(params, "login_token_id"))
        return giver

    # --- Addresses ----------------------------------------------------------------------

    def _targets(
        self,
        conn: Conn,
        tenant_id: TenantId,
        recipient: Recipient,
        key: str,
        vault: KeyVault,
        at: datetime,
        params: Mapping[str, JsonValue],
    ) -> list[tuple[str, str]]:
        """``(dedupe key, address)`` for each email to queue, leaving out any already
        queued. An erased giver, or a user who is not active or invited, gets nothing."""
        if recipient.kind is RecipientKind.OFFICERS:
            return self._officer_targets(conn, tenant_id, key, vault, at)
        if recipient.kind is RecipientKind.OFFICERS_AND_CONTACT and params.get("alert") in (
            CHANGE_ALERTS
        ):
            told = self._told_of_change(conn, tenant_id, str(params["subject_id"]), vault, at)
            if told is not None:
                return self._change_targets(conn, tenant_id, key, told, vault, at)
        if recipient.kind is RecipientKind.OFFICERS_AND_CONTACT:
            targets = self._officers_and_contact(conn, tenant_id, key, vault, at)
            if params.get("alert") in FORMER_OFFICERS_TOLD:
                targets += self._former_officers(conn, tenant_id, key, vault, at, targets)
            return targets
        if repo.outbox_key_exists(conn, key):
            return []
        if recipient.kind is RecipientKind.USER:
            user = repo.get_user(conn, cast(UserId, recipient.user_id))
            if user.status == "disabled":
                return []
            return [(key, self._user_address(conn, tenant_id, user, vault))]
        address = self.giver_address(conn, tenant_id, cast(GiverId, recipient.giver_id), vault)
        return [] if address is None else [(key, address)]

    # --- A change's alerts: re-derived recipients, proven delivery (fix-integrity item 3) ----

    def _told_of_change(
        self, conn: Conn, tenant_id: TenantId, subject_id: str, vault: KeyVault, at: datetime
    ) -> recipients.Told | None:
        """Who must be told of the change ``subject_id`` (``giving.integrity.recipients``).
        ``None`` when that cannot be known: no such change, or a row it depends on failed its
        check (recorded and alerted here); the alert then goes to the officers and contact
        address as the rows stand, so it still reaches someone."""
        try:
            change = read_change(conn, parse_id(subject_id))
        except InvalidId:  # an alert about something else under a change's code
            return None
        if change is None:
            return None
        try:
            return recipients.required(conn, tenant_id, change, vault=vault)
        except recipients.Hostile as found:
            self.report_hostile(conn, tenant_id, found.bound, vault=vault, at=at)
            return None

    def report_hostile(
        self,
        conn: Conn,
        tenant_id: TenantId,
        bound: integrity_rows.Bound,
        *,
        vault: KeyVault,
        at: datetime,
    ) -> None:
        """Record a row that failed its check and alert every officer and the contact
        address (once per row), through the officers and contact address as they stand (a
        path that does not depend on the failing row)."""

        def alert(conn: Conn, subject_id: str) -> None:
            self(
                conn,
                kind=T.OFFICER_ALERT,
                recipient=Recipient(RecipientKind.OFFICERS_AND_CONTACT),
                params={
                    "alert": AlertCode.INTEGRITY_FAILED.value,
                    "subject_id": subject_id,
                    "day": local_date(
                        at, self._deps.tenancy.get_settings(conn).time_zone
                    ).isoformat(),
                },
                vault=vault,
                at=at,
            )

        integrity_events.hostile(conn, tenant_id, bound, vault=vault, at=at, alert=alert)

    def _contact(
        self, conn: Conn, tenant_id: TenantId, vault: KeyVault, at: datetime
    ) -> str | None:
        """The church's contact address, only if its MAC checks (fix-integrity item 2): an
        address written into the database by anyone but the program is never sent to; it is
        recorded and alerted instead (to the officers)."""
        try:
            return recipients.contact_now(conn, tenant_id, vault=vault)
        except recipients.Hostile as found:
            self.report_hostile(conn, tenant_id, found.bound, vault=vault, at=at)
            # The address the church's last signed manifest names (CONFIRM-3 Y2).
            signed = manifest.last_known(conn, tenant_id, vault=vault)
            return None if signed is None else signed.contact()

    def _addresses(
        self,
        conn: Conn,
        tenant_id: TenantId,
        key: str,
        told: recipients.Told,
        vault: KeyVault,
        at: datetime,
    ) -> dict[str, str]:
        """Each recipient key and the address it must be told at now. An officer whose
        address will not open is recorded (``address_unreadable``, under ``<key>:<officer>``)
        and left out: nothing can then prove they were told, so the change waits."""
        found: dict[str, str] = {}
        for officer in sorted(told.officers, key=str):
            user = repo.get_user(conn, UserId(officer))
            address = self._readable_address(conn, tenant_id, user, vault, f"{key}:{officer}", at)
            if address is not None:
                found[str(officer)] = address
        found.update(told.contacts)
        return found

    def _change_targets(
        self,
        conn: Conn,
        tenant_id: TenantId,
        key: str,
        told: recipients.Told,
        vault: KeyVault,
        at: datetime,
    ) -> list[tuple[str, str]]:
        """One row per recipient who must be told of the change, keyed ``<key>:<recipient>``
        (``.r<n>`` added when a row of that key exists but is not this recipient's at this
        address, so the real alert is never skipped because some row is there)."""
        # A change is announced once to each recipient, whatever the day; a held change's
        # weekly alert once a week (its day is the week's Monday).
        weekly = key.split(":")[1] == AlertCode.CHANGE_OVERRIDING_STOPS.value
        prefix = key + ":" if weekly else ":".join(key.split(":")[:3]) + ":"
        copies = self._copies(conn, tenant_id, prefix, vault, at)
        targets: list[tuple[str, str]] = []
        for who, address in self._addresses(conn, tenant_id, key, told, vault, at).items():
            if any(c.recipient == who and c.address == address and c.live for c in copies):
                continue
            row_key, n = f"{key}:{who}", 1
            while repo.outbox_key_exists(conn, row_key):
                n += 1
                row_key = f"{key}:{who}.r{n}"
            targets.append((row_key, address))
        return targets

    def _copies(
        self, conn: Conn, tenant_id: TenantId, prefix: str, vault: KeyVault, at: datetime
    ) -> list[Copy]:
        """Every row whose key starts ``prefix`` and whose MAC checks, with its recipient,
        address, status and the time of its delivery if that delivery's MAC checks. A row
        that does not check (or will not open) is recorded and alerted, and counts for
        nothing."""
        found: list[Copy] = []
        for row in repo.rows_with_prefix(conn, prefix):
            try:
                address = self.open_raw(
                    conn, tenant_id, row.id, row.recipient_sealed, SealPurpose.OUTBOX_RECIPIENT,
                    vault,
                )  # fmt: skip
                raw = self.open_raw(
                    conn, tenant_id, row.id, row.params_sealed, SealPurpose.OUTBOX_PARAMS, vault
                )
            except GivingError:
                address = raw = ""
            bound = integrity_rows.outbox(
                row.id, kind=row.kind.value, template_version=row.template_version,
                dedupe_key=row.dedupe_key, address=address, params_json=raw,
            )  # fmt: skip
            if row.status == "cancelled" and row.error_code == "integrity_failed":
                continue  # refused by the sender, recorded then
            if not integrity_rows.checks(conn, tenant_id, bound, row.row_mac, vault=vault):
                self.report_hostile(conn, tenant_id, bound, vault=vault, at=at)
                continue
            sent_at = None
            if row.sent_at is not None:
                delivered = integrity_rows.delivery(
                    row.id, outbox_mac=row.row_mac or b"", sent_at=row.sent_at
                )
                if integrity_rows.checks(conn, tenant_id, delivered, row.delivery_mac, vault=vault):
                    sent_at = row.sent_at
                else:
                    self.report_hostile(conn, tenant_id, delivered, vault=vault, at=at)
            found.append(
                Copy(
                    recipient=row.dedupe_key.split(":")[4].split(".")[0],
                    address=address,
                    # Sent counts only with its proven delivery: one marked sent by writing
                    # the database told nobody, and the real one is queued again.
                    live=row.status == "queued" or sent_at is not None,
                    delivered_at=sent_at,
                )
            )
        return found

    def announced_at(
        self,
        conn: Conn,
        *,
        codes: list[AlertCode],
        change_id: UUID,
        told: recipients.Told,
        vault: KeyVault,
        at: datetime,
    ) -> datetime | None:
        """When everyone who must be told of the change was told of each of ``codes``: for
        each recipient and code, the first delivery (whose MAC checks) of a row (whose MAC
        checks) bound to that recipient, at their address now, and that change; the latest
        of those. ``None`` while anyone is missing. A row merely there proves nothing."""
        tenant_id = repo.current_church(conn)
        addresses = self._addresses(
            conn, tenant_id, f"officer_alert:{codes[0].value}:{change_id}", told, vault, at
        )
        if len(addresses) < len(told.officers) + len(told.contacts):
            return None
        latest: datetime | None = None
        for code in codes:
            copies = self._copies(
                conn, tenant_id, f"officer_alert:{code.value}:{change_id}:", vault, at
            )
            for who, address in addresses.items():
                times = [
                    c.delivered_at
                    for c in copies
                    if c.recipient == who and c.address == address and c.delivered_at is not None
                ]
                if not times:
                    return None
                latest = max(min(times), latest or min(times))
        return latest

    def _officer_targets(
        self, conn: Conn, tenant_id: TenantId, key: str, vault: KeyVault, at: datetime
    ) -> list[tuple[str, str]]:
        """One row per active officer; with none whose address opens, the church's contact
        address (decision 27). An officer whose sealed identity will not open is recorded
        (``address_unreadable``) and passed over, so one damaged row never stops an alert
        to the others or the caller's change (R2). With no contact address either, the
        failure is recorded, never silent. A ``PermissionDenied`` from ``decide`` is not
        passed over: that is a policy, not damage."""
        targets: list[tuple[str, str]] = []
        readable = 0
        for officer in self._officers(conn, tenant_id, vault):
            row_key = f"{key}:{officer.id}"
            if repo.outbox_key_exists(conn, row_key):
                readable += 1  # queued for this officer already
                continue
            address = self._readable_address(conn, tenant_id, officer, vault, row_key, at)
            if address is None:
                continue
            readable += 1
            targets.append((row_key, address))
        if readable:
            return targets
        contact_key = f"{key}:{CONTACT_SUFFIX}"
        if repo.outbox_key_exists(conn, contact_key):
            return []
        contact = self._contact(conn, tenant_id, vault, at)
        if contact is None:
            stuck_items.record_failure(
                conn, kind=StuckKind.OUTBOX_EMAIL, subject_id=key, error_code="no_recipient", at=at
            )
            return []
        return [(contact_key, contact)]

    def _officers(self, conn: Conn, tenant_id: TenantId, vault: KeyVault) -> list[repo.UserRow]:
        """Every active officer as the rows hold them, and every officer the church's last
        signed manifest names (CONFIRM-3 Y2: deleting someone's role row does not take them
        out of an alert; ``integrity.manifest.last_known``)."""
        found = {o.id: o for o in repo.active_officers(conn)}
        signed = manifest.last_known(conn, tenant_id, vault=vault)
        for officer in sorted(signed.officers(), key=str) if signed is not None else ():
            if officer not in found:
                user = repo.find_user(conn, UserId(officer))
                if user is not None and user.status != "disabled":
                    found[user.id] = user
        return [found[k] for k in sorted(found, key=str)]

    def _officers_and_contact(
        self, conn: Conn, tenant_id: TenantId, key: str, vault: KeyVault, at: datetime
    ) -> list[tuple[str, str]]:
        """Every active officer as ``_officer_targets`` finds them, **and** the church's
        contact address in a row of its own (``:contact``), so a change one person makes is
        also seen by someone outside the officers (hardening fix A). With no officer, the
        contact address is written once. With no contact address, the officers' rows stand
        and the missing address is recorded (``no_contact``), never silent."""
        targets = self._officer_targets(conn, tenant_id, key, vault, at)
        contact_key = f"{key}:{CONTACT_SUFFIX}"
        if any(row_key == contact_key for row_key, _ in targets):
            return targets
        if repo.outbox_key_exists(conn, contact_key):
            return targets
        contact = self._contact(conn, tenant_id, vault, at)
        if contact is None:
            stuck_items.record_failure(
                conn, kind=StuckKind.OUTBOX_EMAIL, subject_id=key, error_code="no_contact", at=at
            )
            return targets
        return [*targets, (contact_key, contact)]

    def _former_officers(
        self,
        conn: Conn,
        tenant_id: TenantId,
        key: str,
        vault: KeyVault,
        at: datetime,
        already: list[tuple[str, str]],
    ) -> list[tuple[str, str]]:
        """Officers removed, disabled or gone in the last 30 days (CONFIRM N2): they are still
        told of every step of a change to where the money goes or to the contact address,
        with its stop link. One whose address will not open is recorded, as for officers."""
        taken = {row_key for row_key, _ in already}
        targets: list[tuple[str, str]] = []
        for former in repo.recently_removed_officers(conn):
            row_key = f"{key}:{former.id}"
            if row_key in taken or repo.outbox_key_exists(conn, row_key):
                continue
            address = self._readable_address(conn, tenant_id, former, vault, row_key, at)
            if address is not None:
                targets.append((row_key, address))
        return targets

    def _readable_address(
        self,
        conn: Conn,
        tenant_id: TenantId,
        user: repo.UserRow,
        vault: KeyVault,
        row_key: str,
        at: datetime,
    ) -> str | None:
        """A church user's address, or ``None`` with the failure recorded
        (``address_unreadable``) when it will not open. A ``PermissionDenied`` from ``decide``
        is not passed over: that is a policy, not damage."""
        try:
            return self._user_address(conn, tenant_id, user, vault)
        except PermissionDenied:
            raise
        except (GivingError, ValueError):
            stuck_items.record_failure(
                conn,
                kind=StuckKind.OUTBOX_EMAIL,
                subject_id=row_key,
                error_code="address_unreadable",
                at=at,
            )
            return None

    def giver_address(
        self, conn: Conn, tenant_id: TenantId, giver_id: GiverId, vault: KeyVault
    ) -> str | None:
        """The giver's current address, opened with an allowing ``SEND_MESSAGE`` decision;
        ``None`` for an erased giver."""
        if self._deps.givers.get_giver(conn, giver_id).status is GiverStatus.ERASED:
            return None
        decision = require_send(
            self._deps,
            conn,
            Resource(
                kind=ResourceKind.GIVER_RECORD,
                tenant_id=tenant_id,
                owner_giver_id=giver_id,
                ref=str(giver_id),
            ),
        )
        identity = self._deps.givers.read_identity(conn, giver_id, decision=decision, vault=vault)
        return identity.email

    def _user_address(
        self, conn: Conn, tenant_id: TenantId, user: repo.UserRow, vault: KeyVault
    ) -> str:
        """A church user's address. No frozen contract opens a user's identity for sending
        (contract-gaps 79), so notify opens ``users.identity_sealed`` itself, only after
        ``authz.decide`` allows ``SEND_MESSAGE`` on that user."""
        require_send(
            self._deps,
            conn,
            Resource(kind=ResourceKind.USER, tenant_id=tenant_id, ref=str(user.id)),
        )
        raw = self._deps.open_sealed(
            Sealed.decode(user.identity_sealed),
            tenant_id=tenant_id,
            purpose=SealPurpose.USER_IDENTITY,
            vault=vault,
            conn=conn,
            bind=place(SealPurpose.USER_IDENTITY, user.id),
        )
        identity = json.loads(raw)
        email = identity.get("email") if isinstance(identity, dict) else None
        if not isinstance(email, str):
            raise InvalidInput("a user's sealed identity has no address")
        return email

    def seal(
        self,
        conn: Conn,
        tenant_id: TenantId,
        outbox_id: OutboxEmailId,
        data: bytes,
        purpose: SealPurpose,
        vault: KeyVault,
    ) -> bytes:
        """``data`` sealed to one outbox row's column of ``purpose``."""
        return self._deps.seal(
            data, tenant_id=tenant_id, purpose=purpose, vault=vault, conn=conn,
            bind=place(purpose, outbox_id),
        ).encode()  # fmt: skip

    def open_raw(
        self,
        conn: Conn,
        tenant_id: TenantId,
        outbox_id: OutboxEmailId,
        sealed: bytes,
        purpose: SealPurpose,
        vault: KeyVault,
    ) -> str:
        """One sealed column of one outbox row, as text."""
        return self._deps.open_sealed(
            Sealed.decode(sealed), tenant_id=tenant_id, purpose=purpose, vault=vault, conn=conn,
            bind=place(purpose, outbox_id),
        ).decode()  # fmt: skip

    def open_params(
        self, conn: Conn, tenant_id: TenantId, outbox_id: OutboxEmailId, sealed: bytes,
        vault: KeyVault,
    ) -> dict[str, object]:  # fmt: skip
        return parse_params(
            self.open_raw(conn, tenant_id, outbox_id, sealed, SealPurpose.OUTBOX_PARAMS, vault)
        )

    # --- An erased giver ------------------------------------------------------------------

    def forget_giver(self, conn: Conn, giver_id: GiverId, *, vault: KeyVault) -> int:
        """Cancel every queued email about this giver's records and wipe its parameters
        (review N6). I1 calls it in the same transaction as ``GiversApi.erase``; delivery
        also cancels any it meets later. Returns how many were cancelled. The sealed address
        of each is wiped too (replaced by a sealed empty value; migration 0003 allows exactly
        this for a cancelled email)."""
        tenant_id = repo.current_church(conn)
        cancelled = 0
        for row in repo.queued_of_kinds(conn, GIVER_KINDS):
            try:
                params = self.open_params(conn, tenant_id, row.id, row.params_sealed, vault)
                owner = self.owner_of(conn, row.kind, params)
            except (GivingError, ValueError):
                continue  # a row about nothing this giver owns, or one delivery gives up
            if owner == giver_id:
                repo.cancel_with_params(
                    conn,
                    row.id,
                    error_code="giver_erased",
                    params_sealed=self.seal(
                        conn, tenant_id, row.id, b"{}", SealPurpose.OUTBOX_PARAMS, vault
                    ),
                    recipient_sealed=self.seal(
                        conn, tenant_id, row.id, b"", SealPurpose.OUTBOX_RECIPIENT, vault
                    ),
                )
                cancelled += 1
        return cancelled


@dataclass(frozen=True, slots=True)
class Copy:
    """One checked row of a change's alert: to whom (``contact``, ``contactp`` or a user
    id), at which address, whether it is queued or sent, and its proven delivery time."""

    recipient: str
    address: str
    live: bool
    delivered_at: datetime | None


def parse_params(raw: str) -> dict[str, object]:
    """An outbox row's parameters, opened: a JSON object."""
    params = json.loads(raw)
    if not isinstance(params, dict):
        raise InvalidInput("an outbox row's parameters are an object")
    return params
