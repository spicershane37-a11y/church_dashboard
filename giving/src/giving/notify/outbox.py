# SPDX-License-Identifier: AGPL-3.0-or-later
"""Queueing an email: ``enqueue_email`` (``contracts.email.EnqueueEmail``).

Every package asks for an email by calling ``Outbox`` in the same ``tenant_tx`` as the
change the email is about, so the email exists exactly when the change commits. This
module:

1. refuses parameters that are not exactly the kind's (``check_params``) or not ids and
   codes of the right shape;
2. refuses a recipient of the wrong kind for the template, and **refuses to send a giver
   something about another giver's record** (a receipt for someone else's gift, a
   statement that is not theirs);
3. builds the de-duplication key; if an email with that key exists already, does nothing
   and returns ``None`` ("nothing is sent twice");
4. opens the recipient's address (with an allowing ``SEND_MESSAGE`` decision from
   ``authz.decide``), seals it and the parameters under the church's key, and inserts one
   ``queued`` outbox row (one per officer for ``officers``, the key ending ``:<user id>``).

Nothing is rendered here: the template reads the current rows when it is sent.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import date, datetime
from typing import Final, cast
from uuid import UUID

from giving.contracts.audit import JsonValue
from giving.contracts.authz import Resource, ResourceKind
from giving.contracts.email import (
    AlertCode,
    Recipient,
    RecipientKind,
    TemplateKind,
    check_params,
    dedupe_key_for,
)
from giving.contracts.ledger import GiverStatus
from giving.contracts.provider import FailureCode
from giving.contracts.vault import KeyVault, Sealed, SealPurpose
from giving.core.errors import InvalidInput, PermissionDenied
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
from giving.notify import repository as repo
from giving.notify.deps import NotifyDeps, require_send
from giving.notify.templates import TEMPLATE_VERSIONS

T = TemplateKind
_WEEK: Final = re.compile(r"^[0-9]{4}-W(0[1-9]|[1-4][0-9]|5[0-3])$")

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
        # FIX-PHASE(notify): templates and delivery for the kinds added after review.
        T.GIFT_NOT_CONFIRMED,
        T.GIFT_SKIPPED,
        T.STATEMENT_RESEND,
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
_CODE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
_TOKEN = re.compile(r"^[A-Za-z0-9_-]{20,200}$")
_HASH = re.compile(r"^[0-9a-f]{64}$")
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MONTH = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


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
    elif name == "head_seq":
        _whole(value, name, 0)
    elif name == "head_hash":
        if not _HASH.match(_text(value, name)):
            raise InvalidInput("head_hash must be 64 lower-case hex digits")
    elif name == "audit_seq":
        _whole(value, name, 1)
    elif name == "week":
        if not _WEEK.match(_text(value, name)):
            raise InvalidInput("week must be YYYY-Www")
    else:  # the only other parameter of any kind is the sign-in token
        if not _TOKEN.match(_text(value, name)):
            raise InvalidInput("a sign-in token is URL-safe base64")


def _param_id(params: Mapping[str, JsonValue], name: str) -> UUID:
    return parse_id(_text(params[name], name))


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
        validate_params(kind, params)
        if RECIPIENT_FOR[kind] is not recipient.kind:
            raise InvalidInput(f"{kind.value} does not go to a {recipient.kind.value} recipient")
        tenant_id = repo.current_church(conn)
        self._check_owner(conn, kind, recipient, params)
        key = dedupe_key_for(kind, params)
        params_json = json.dumps(dict(params), sort_keys=True, separators=(",", ":"))
        targets = self._targets(conn, tenant_id, recipient, key, vault)
        first: OutboxEmailId | None = None
        for row_key, address in targets:
            made = repo.insert_outbox(
                conn,
                tenant_id=tenant_id,
                kind=kind,
                template_version=TEMPLATE_VERSIONS[kind],
                recipient_sealed=self._seal(
                    conn, tenant_id, address.encode(), SealPurpose.OUTBOX_RECIPIENT, vault
                ),
                params_sealed=self._seal(
                    conn, tenant_id, params_json.encode(), SealPurpose.OUTBOX_PARAMS, vault
                ),
                dedupe_key=row_key,
                at=at,
                send_after=send_after or at,
            )
            first = first or made
        return first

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
        owner = self._giver_owner(conn, kind, params)
        if owner != recipient.giver_id:
            raise PermissionDenied("a giver is only ever sent their own records")

    def _giver_owner(
        self, conn: Conn, kind: TemplateKind, params: Mapping[str, JsonValue]
    ) -> GiverId | None:
        ledger, givers = self._deps.ledger, self._deps.givers
        if kind in {T.GIFT_RECEIPT, T.GIFT_FAILED}:
            return ledger.get_gift(conn, GiftId(_param_id(params, "gift_id"))).giver_id
        if kind in {T.SCHEDULE_CONFIRMATION, T.SCHEDULE_CHANGED, T.SCHEDULE_CANCELLED}:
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
        if kind in {T.YEAR_END_STATEMENT, T.CORRECTED_STATEMENT}:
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
    ) -> list[tuple[str, str]]:
        """``(dedupe key, address)`` for each email to queue, leaving out any already
        queued. An erased giver, or a user who is not active or invited, gets nothing."""
        if recipient.kind is RecipientKind.OFFICERS:
            return [
                (f"{key}:{officer.id}", self._user_address(conn, tenant_id, officer, vault))
                for officer in repo.active_officers(conn)
                if not repo.outbox_key_exists(conn, f"{key}:{officer.id}")
            ]
        if repo.outbox_key_exists(conn, key):
            return []
        if recipient.kind is RecipientKind.USER:
            user = repo.get_user(conn, cast(UserId, recipient.user_id))
            if user.status == "disabled":
                return []
            return [(key, self._user_address(conn, tenant_id, user, vault))]
        giver_id = cast(GiverId, recipient.giver_id)
        if self._deps.givers.get_giver(conn, giver_id).status is GiverStatus.ERASED:
            return []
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
        return [(key, identity.email)]

    def _user_address(
        self, conn: Conn, tenant_id: TenantId, user: repo.UserRow, vault: KeyVault
    ) -> str:
        """A church user's address. No frozen contract opens a user's identity for sending
        (hand-back "Contract problems"), so notify opens ``users.identity_sealed`` itself,
        only after ``authz.decide`` allows ``SEND_MESSAGE`` on that user."""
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
        )
        identity = json.loads(raw)
        email = identity.get("email") if isinstance(identity, dict) else None
        if not isinstance(email, str):
            raise InvalidInput("a user's sealed identity has no address")
        return email

    def _seal(
        self, conn: Conn, tenant_id: TenantId, data: bytes, purpose: SealPurpose, vault: KeyVault
    ) -> bytes:
        return self._deps.seal(
            data, tenant_id=tenant_id, purpose=purpose, vault=vault, conn=conn
        ).encode()
