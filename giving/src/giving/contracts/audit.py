# SPDX-License-Identifier: AGPL-3.0-or-later
"""The audit log contract: the writer's signature and the exact hash chain
(BUILD.md 4.5, ENGINEERING-STANDARDS S14, S15). The writer and verifier are built by P10.

Each church has its own chain in ``audit_log``. Row ``seq`` (1, 2, 3 ... per church, no gaps)
stores ``prev_hash`` (the previous row's ``hash``; 32 zero bytes for ``seq`` 1) and

    hash = SHA-256( b"giving-audit-v1" || prev_hash || payload )

where ``payload`` is ``audit_payload(...)`` below: each field in this order, each written
as a 4-byte big-endian length followed by its UTF-8 bytes (a NULL field is the four bytes
``FF FF FF FF`` and nothing else), except ``seq``, which is 8 bytes big-endian:

    tenant_id     the church's UUID in lower-case canonical text
    seq           8 bytes, big-endian
    occurred_at   UTC, exactly ``YYYY-MM-DDTHH:MM:SS.ffffffZ`` (microseconds, always 6 digits)
    actor_kind    ``Principal.kind`` value
    actor_id      ``Principal.actor_id``: a uuid or a lower-case label, never a name
    action        lower-case words and dots, for example ``look_up_giver`` or ``switch.off``
    subject_kind
    subject_id    our id or the processor's id: letters, digits, ``_ . : -`` only
    reason_code   ``contracts.reasons.AccessReason`` value, NULL when none was needed
    reason_sealed lower-case hex of the sealed note (``Sealed.encode()``), NULL if none
    data          ``canonical_json(data)``: keys sorted, no spaces, ASCII only

**No free text** (decision D27; review B4). A person's own words (the steward's
explanation) are sealed under the church's key with ``SealPurpose.AUDIT_REASON_NOTE`` and
stored as ``reason_sealed``; the chain hashes the sealed bytes, so the note is protected
against tampering but unreadable in a copy of the database. ``data`` holds ids, codes, cents,
dates and booleans only: ``canonical_json`` refuses any string with a space or an ``@``,
and the database refuses the same.

**The database computes ``seq``, ``prev_hash`` and ``hash`` itself** in a trigger on insert,
using the same definition, under a per-church lock. The writer inserts the other columns
(leaving those three NULL, or supplying them, in which case they must match) and reads the
result back with ``RETURNING``. ``tests/integration/test_audit_chain.py`` proves the trigger
and ``audit_hash`` agree. The verifier walks a church's rows in ``seq`` order and recomputes.

``giving_app`` may only INSERT and SELECT; triggers refuse UPDATE, DELETE and TRUNCATE.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final, Protocol

from giving.contracts.authz import Principal
from giving.core.errors import InvalidInput
from giving.core.ids import TenantId

if TYPE_CHECKING:
    from giving.contracts.vault import KeyVault
    from giving.db.pool import Conn

HASH_DOMAIN: Final = b"giving-audit-v1"
ZERO_HASH: Final = bytes(32)
_NULL: Final = b"\xff\xff\xff\xff"
_NAME = re.compile(r"^[a-z][a-z0-9_.]{0,63}$")
_SUBJECT_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,200}$")
_DATA_TEXT = re.compile(r"^[^\s@]*$")

type JsonValue = bool | int | str | list[JsonValue] | dict[str, JsonValue] | None


@dataclass(frozen=True, slots=True)
class SubjectRef:
    """What an audit entry is about: ``kind`` (for example ``giver``, ``gift``, ``settings``,
    ``switch``) and our id of it (never a name or email)."""

    kind: str
    id: str

    def __post_init__(self) -> None:
        if not _NAME.match(self.kind):
            raise InvalidInput("subject kind must be lower-case words")
        if not _SUBJECT_ID.match(self.id):
            raise InvalidInput("subject id must be an id: letters, digits and _ . : - only")


def _check_json(value: object, depth: int = 0) -> None:
    if depth > 20:
        raise InvalidInput("audit data is nested too deeply")
    if value is None or isinstance(value, bool | int):
        return
    if isinstance(value, str):
        if not _DATA_TEXT.match(value):
            raise InvalidInput("audit data holds ids, codes, cents and booleans: no free text")
        return
    if isinstance(value, list):
        for item in value:
            _check_json(item, depth + 1)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str) or not _NAME.match(key):
                raise InvalidInput("audit data keys must be lower-case words")
            _check_json(item, depth + 1)
        return
    raise InvalidInput(f"audit data cannot hold {type(value).__name__} values")


def canonical_json(data: Mapping[str, JsonValue]) -> str:
    """The one text form of audit ``data``: sorted keys, ``,`` and ``:`` separators, ASCII.

    Only strings, whole numbers, booleans, null, lists and objects are allowed (no floats).
    Keys are lower-case words; strings may not contain a space or an ``@`` (no names, no
    emails, no sentences).
    """
    as_dict = dict(data)
    _check_json(as_dict)
    return json.dumps(as_dict, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def format_instant(instant: datetime) -> str:
    """``occurred_at`` as it enters the hash: UTC, microseconds, ``Z``."""
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise InvalidInput("occurred_at must be timezone-aware")
    return instant.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _field(text: str | None) -> bytes:
    if text is None:
        return _NULL
    raw = text.encode("utf-8")
    return len(raw).to_bytes(4, "big") + raw


def audit_payload(
    *,
    tenant_id: TenantId,
    seq: int,
    occurred_at: datetime,
    actor_kind: str,
    actor_id: str,
    action: str,
    subject_kind: str,
    subject_id: str,
    reason_code: str | None,
    reason_sealed: bytes | None,
    data_json: str,
) -> bytes:
    """The bytes hashed for one row (see the module docstring)."""
    return b"".join(
        [
            _field(str(tenant_id)),
            seq.to_bytes(8, "big", signed=True),
            _field(format_instant(occurred_at)),
            _field(actor_kind),
            _field(actor_id),
            _field(action),
            _field(subject_kind),
            _field(subject_id),
            _field(reason_code),
            _field(None if reason_sealed is None else reason_sealed.hex()),
            _field(data_json),
        ]
    )


def audit_hash(prev_hash: bytes, payload: bytes) -> bytes:
    """SHA-256 of the domain tag, the previous hash and the payload."""
    if len(prev_hash) != 32:
        raise InvalidInput("prev_hash must be 32 bytes")
    return hashlib.sha256(HASH_DOMAIN + prev_hash + payload).digest()


MAC_DOMAIN: Final = b"giving-audit-mac-v1"


def audit_mac(key: bytes, *, tenant_id: TenantId, seq: int, entry_hash: bytes) -> bytes:
    """HMAC-SHA256, under the church's ``audit`` data key, of one entry's place and hash
    (hardening fix A item 7). The hash chains back to the first entry, so a right MAC on an
    entry vouches for every entry up to it; someone with the database but not the key vault
    cannot rebuild the chain with MACs that check."""
    if len(entry_hash) != 32:
        raise InvalidInput("an entry hash is 32 bytes")
    message = b"|".join((MAC_DOMAIN, str(tenant_id).encode(), str(seq).encode(), entry_hash))
    return hmac.new(key, message, hashlib.sha256).digest()


class AuditFunction(Protocol):
    """The signature of ``audit.audit`` (BUILD.md 4.5). Built by P10; every package calls it.

    Appends one entry to the church's chain inside the caller's transaction (``conn`` is a
    ``tenant_tx`` for the actor's church), so the entry and the change it records commit or
    roll back together. ``occurred_at`` comes from the injected clock. ``action`` matches
    ``^[a-z][a-z0-9_.]{0,63}$``; ``data`` passes ``canonical_json``; P10 also keeps a list of
    the keys each action may use and refuses others.

    The reason is taken from the principal: ``actor.reason_code`` becomes ``reason_code``,
    and ``actor.reason_note``, if any, is sealed with ``vault`` under
    ``SealPurpose.AUDIT_REASON_NOTE`` and stored as ``reason_sealed``. The note never
    appears in plain text anywhere. Returns the entry's ``seq``.

    The church's audit transaction is READ COMMITTED (``tenant_tx``), which the chain's
    per-church lock relies on (review L7); under REPEATABLE READ two writers would fail
    with a unique violation rather than fork the chain.
    """

    def __call__(
        self,
        conn: Conn,
        *,
        actor: Principal,
        action: str,
        subject: SubjectRef,
        data: Mapping[str, JsonValue],
        occurred_at: datetime,
        vault: KeyVault,
    ) -> int: ...


# --- The one registry of audit actions (decision 39) -------------------------------------


@dataclass(frozen=True, slots=True)
class AuditActionSpec:
    """One action the audit log accepts: the ``data`` keys it may carry and the package that
    writes it (``writer``: a package name from ``docs/dev/package-contracts.md``, or ``db``
    for entries a database function writes itself)."""

    keys: frozenset[str]
    writer: str


def _spec(writer: str, *keys: str) -> AuditActionSpec:
    return AuditActionSpec(keys=frozenset(keys), writer=writer)


_PERIOD_KEYS: Final = ("period_start", "period_end", "year", "month")

AUDIT_ACTIONS: Final[Mapping[str, AuditActionSpec]] = {
    # Actions ``authz.decide`` audits (``contracts.authz.AUDITED``), written under the
    # action's own value by ``authz.guard.require`` once ``decide`` allowed it.
    "view_totals": _spec("authz", *_PERIOD_KEYS, "fund_id", "shown", "hidden", "snapshot_id"),
    "view_deposits": _spec("authz", *_PERIOD_KEYS, "payout_id", "provider_account_id"),
    "view_deposit_lines": _spec("authz", "payout_id", "shown_fields"),
    "explain_unmatched_payment": _spec("authz", "payout_id", "line_id", "resolution"),
    "sign_off_month": _spec("web", "month", "signoff_id", "signoffs_so_far"),
    "view_rate_state": _spec("authz"),
    "record_rate_decision": _spec("web", "state", "expected_card_pct_bp", "on", "applied_on"),
    "look_up_giver": _spec("authz", "shown_fields"),
    "resend_statement": _spec("web", "statement_id", "year", "version", "delivery"),
    "view_audit_log": _spec("authz", "after_seq", "limit"),
    "export_audit_log": _spec("authz", "head_seq", "head_hash"),
    "manage_settings": _spec("tenancy", "changed", "from_status", "to_status"),
    "manage_funds": _spec("web", "fund_id", "change"),
    "manage_users": _spec("web", "user_id", "change", "role", "grant_id"),
    "manage_processor": _spec("tenancy", "provider_account_id", "change", "key_version", "usable"),
    "operate_switches": _spec("tenancy", "switch", "is_off"),
    "export_church_data": _spec("web", "year", "tables", "names_included"),
    "settle_unknown": _spec("web", "gift_id", "attempt_id", "outcome"),
    "acknowledge_deposit_line": _spec("reconcile", "payout_id", "line_id", "ack_code"),
    "view_alerts": _spec("authz", "limit"),
    # Events that are not a person asking ``decide`` for something.
    "settings.update": _spec("tenancy", "changed"),
    # The two-officer step for a sensitive policy change (build-notes/screens.md item 1).
    "policy.proposed": _spec("tenancy", "policy", "base_hash", "expires_at", "changed"),
    "policy.approved": _spec("tenancy", "proposal_seq"),
    "policy.withdrawn": _spec("tenancy", "proposal_seq"),
    # Hardening fix A (migration 0009), written by the database functions themselves: a
    # privacy change left to wait taking effect; a change to where the money goes or to the
    # contact address, proposed, approved, cancelled (``reason`` when the program dropped
    # it) and taking effect.
    "policy.applied": _spec("db", "proposal_seq"),
    "change.proposed": _spec("db", "change_id", "kind", "mode"),
    "change.approved": _spec("db", "change_id", "kind"),
    "change.cancelled": _spec("db", "change_id", "kind", "reason"),
    "change.applied": _spec("db", "change_id", "kind", "mode"),
    # Migration 0012 (CONFIRM N1, N2): a change stopped with the link in its alert, by the
    # contact address or an (also former) officer, without signing in.
    "change.stopped": _spec("db", "change_id", "kind", "by", "held"),
    # Written by ``tenancy`` for an officer, and by ``ops`` for the operator's command.
    "switch.church": _spec("tenancy", "giving_enabled", "recurring_paused", "mail_paused"),
    "church.status": _spec("tenancy", "from_status", "to_status"),
    "processor.connect": _spec("tenancy", "usable", "provider_account_id"),
    "switch.global": _spec("ops", "switch", "is_off", "reason"),
    "provider.key_opened": _spec(
        "providers", "processor", "mode", "provider_account_id", "key_version", "purpose"
    ),
    "role.granted": _spec("db", "role", "effective_at"),
    "role.removed": _spec("db", "role"),
    "role.grant_cancelled": _spec("db", "role"),
    "operator.access": _spec("ops", "command", "tables"),
    "sign_in.code_refused": _spec("auth", "failures"),
    "sign_in.locked": _spec("auth", "until", "failures"),
    "sign_in.code_confirmed": _spec("auth"),
    "user.authenticator_reset": _spec("auth", "by_operator"),
    "schedule.changed": _spec("web", "schedule_id", "change"),
    # R3 F6 (migration 0011): the owner of an address answered for a gift given under it.
    "gift.claim_confirmed": _spec("givers", "claim_id", "subject", "by"),
    "gift.claim_not_mine": _spec("givers", "claim_id", "subject", "by", "stopped"),
    "payout.reopened": _spec("reconcile", "payout_id", "month", "from_status", "to_status"),
    "payout.status_change_acknowledged": _spec("reconcile", "payout_id", "change_id", "ack_code"),
    "audit.head_sent": _spec("notify", "head_seq"),
    # Hardening fix A item 4: an unmatched payment the processor's own refund line in a
    # deposit shows refunded in full, resolved by the program (the subject is the payment).
    "unmatched.refund_seen": _spec("reconcile", "payout_id"),
    # A refusal of an audited action (review F14; integration-seams 7, P10 shared problem 3):
    # the subject is the thing asked for, ``action`` the refused action's value and
    # ``deny_reason`` the ``DenyReason``. Before migration 0004 a refusal was written under
    # the refused action's own name with subject kind ``denied`` (``audit.log.DENIED_SUBJECT``).
    "access.denied": _spec("authz", "action", "deny_reason"),
}
"""Every action any package writes to the audit log, and the ``data`` keys each may carry
(decision 39). **This is the only list**: P10's writer refuses an action not named here or a
key the action does not list, the strict test fake (``tests/fixtures/strict.py``) does the
same, and ``tests/unit/test_audit_registry.py`` reads every ``audit(`` call in ``src/`` and
fails on an unregistered action or key. A package that needs a new action or key adds it
here in a shared change (it is a contract change), never in its own code.

Every action in ``contracts.authz.AUDITED`` is listed under its own value (a test checks).
``db`` entries are written by the database functions ``role_grant`` and ``role_remove``
(migration 0002) in the same statement as the role change, never by Python."""
