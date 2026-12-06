# SPDX-License-Identifier: AGPL-3.0-or-later
"""``row_mac``: the one integrity helper for every row a security decision depends on
(fix-integrity item 1; ``docs/build-notes/hardening/fix-integrity.md``).

**Why.** Someone with the program's database login (``giving_app``), or the database's
owner or superuser, can insert, change and copy rows, but has no master key. Every fact
security depends on (a session, a sign-in or stop link, an officer's role, the contact
address, a proposed change and each of its steps, an alert and the proof it was sent, an
account's activation, the record's anchor) therefore carries a MAC that only the key vault
can make, bound to everything the row means, and the program checks it every time it uses
the row for a security decision.

**The key.** Per church and per purpose: ``HMAC-SHA256(audit key, "giving-row-mac-key-v2|"
|| purpose)``, where the audit key is the church's ``audit`` data key (wrapped by the master
key in ``tenant_keys``; ``vault.keys.audit_key``). A MAC made for one purpose, or one church,
never checks for another.

**The message.** A canonical, length-prefixed encoding (``contracts.vault.encode_fields``)
of: the format version, the purpose, the church, the table, the row's primary key, then
every bound field in a fixed order. Each field is a one-byte type tag, a four-byte
big-endian length and the bytes, so no two different lists of fields encode alike (no
separator can be smuggled into a value). ``None``, text, bytes, whole numbers, booleans,
UUIDs and times (UTC, microseconds) each have their own tag.

**The stored form** (``row_mac`` columns, 37 bytes): one byte format version (2), four bytes
big-endian audit key version, then the 32-byte MAC. A MAC under a key version the church
never had does not check.
"""

from __future__ import annotations

import hashlib
import hmac
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Final
from uuid import UUID

from giving.contracts.states import DataKeyKind
from giving.contracts.vault import encode_fields
from giving.vault.keys import KeyRing, NoDataKey, audit_key
from giving.vault.local import WrappedKeyDoesNotOpen

if TYPE_CHECKING:
    from giving.contracts.vault import KeyVault
    from giving.core.ids import TenantId
    from giving.db.pool import Conn

ROW_MAC_FORMAT: Final = 2
ROW_MAC_BYTES: Final = 1 + 4 + 32
_KEY_LABEL: Final = b"giving-row-mac-key-v2|"
_DOMAIN: Final = b"giving-row-mac-v2"


class RowPurpose(StrEnum):
    """What a row MAC vouches for. Each has its own key."""

    SESSION = "session"
    LOGIN_TOKEN = "login_token"  # noqa: S105  # nosec B105 - a purpose name, not a secret
    STOP_TOKEN = "stop_token"  # noqa: S105  # nosec B105 - a purpose name, not a secret
    USER = "user"
    USER_ROLE = "user_role"
    CONTACT = "contact"
    CHANGE_PROPOSED = "change.proposed"
    CHANGE_APPROVED = "change.approved"
    CHANGE_APPLIED = "change.applied"
    OUTBOX = "outbox"
    DELIVERY = "delivery"
    ACTIVATION = "activation"
    ANCHOR = "anchor"
    SET_ASIDE = "set_aside"
    # Migration 0015 (fix-integrity-2 item 2).
    POLICY = "policy"
    POLICY_PROPOSED = "policy.proposed"
    POLICY_DECIDED = "policy.decided"
    POLICY_APPLIED = "policy.applied"
    LISTED_ACCOUNT = "listed.account"
    LISTED_SEALED = "listed.sealed"
    RECORD_RULES = "record.rules"
    # Migration 0016 (fix-integrity-2 item 5; CONFIRM-3 Y1 to Y4).
    MANIFEST = "manifest"
    RECOVERY = "recovery"


Field = str | bytes | int | bool | UUID | datetime | None
"""What a row MAC may bind (``contracts.vault.encode_fields``)."""


def _message(
    purpose: RowPurpose, tenant_id: TenantId, table: str, row_id: Field, fields: tuple[Field, ...]
) -> bytes:
    return _DOMAIN + encode_fields(
        ROW_MAC_FORMAT, purpose.value, UUID(str(tenant_id)), table, row_id, *fields
    )


def _mac(key: bytes, purpose: RowPurpose, message: bytes) -> bytes:
    derived = hmac.new(key, _KEY_LABEL + purpose.value.encode("ascii"), hashlib.sha256).digest()
    return hmac.new(derived, message, hashlib.sha256).digest()


def row_mac(
    conn: Conn,
    tenant_id: TenantId,
    purpose: RowPurpose,
    table: str,
    row_id: Field,
    *fields: Field,
    vault: KeyVault,
    at: datetime,
) -> bytes:
    """The stored form (37 bytes) of the MAC of one row: ``purpose``, the church, ``table``,
    the row's primary key ``row_id`` and its bound ``fields``, under the church's current
    audit key (made the first time it is needed)."""
    version, key = audit_key(conn, tenant_id, vault=vault, at=at)
    mac = _mac(key, purpose, _message(purpose, tenant_id, table, row_id, fields))
    return bytes([ROW_MAC_FORMAT]) + version.to_bytes(4, "big") + mac


def row_mac_checks(
    conn: Conn,
    tenant_id: TenantId,
    purpose: RowPurpose,
    table: str,
    row_id: Field,
    *fields: Field,
    stored: bytes | memoryview | None,
    vault: KeyVault,
    ring: KeyRing | None = None,
) -> bool:
    """Whether ``stored`` is the row MAC of exactly these values. ``None``, a wrong length or
    format, a key version the church never had, or any other value: ``False``. Compared in
    constant time."""
    if stored is None:
        return False
    raw = bytes(stored)
    if len(raw) != ROW_MAC_BYTES or raw[0] != ROW_MAC_FORMAT:
        return False
    version = int.from_bytes(raw[1:5], "big")
    try:
        key = (ring or KeyRing(conn, tenant_id, vault=vault)).key(DataKeyKind.AUDIT, version)
    except (NoDataKey, WrappedKeyDoesNotOpen):
        return False
    right = _mac(key, purpose, _message(purpose, tenant_id, table, row_id, fields))
    return hmac.compare_digest(right, raw[5:])


def listed_sealed_place(
    table: str, column: str, row_ref: str, digest: bytes
) -> tuple[str, tuple[Field, ...]]:
    """The row id and bound fields of a ``sealed_before_0013`` listing (migration 0015): the
        one definition ``vault.sealing`` checks and ``integrity.rows.listed_sealed`` writes. The row
    id is a short hash of the place (an integrity event names a row in a few characters); the
    place itself is bound in full."""
    place = hashlib.sha256(f"{table}|{column}|{row_ref}".encode()).hexdigest()[:32]
    return place, (table, column, row_ref, bytes(digest))
