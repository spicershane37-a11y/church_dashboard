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
    actor_id      ``Principal.actor_id``
    action        lower-case words and dots, for example ``look_up_giver`` or ``switch.off``
    subject_kind
    subject_id
    reason        NULL when none was given
    data          ``canonical_json(data)``: keys sorted, no spaces, ASCII only

**The database computes ``seq``, ``prev_hash`` and ``hash`` itself** in a trigger on insert,
using the same definition, under a per-church lock. The writer inserts the other columns
(leaving those three NULL, or supplying them, in which case they must match) and reads the
result back with ``RETURNING``. ``tests/integration/test_audit_chain.py`` proves the trigger
and ``audit_hash`` agree. The verifier walks a church's rows in ``seq`` order and recomputes.

``giving_app`` may only INSERT and SELECT; triggers refuse UPDATE, DELETE and TRUNCATE.
"""

from __future__ import annotations

import hashlib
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
    from giving.db.pool import Conn

HASH_DOMAIN: Final = b"giving-audit-v1"
ZERO_HASH: Final = bytes(32)
_NULL: Final = b"\xff\xff\xff\xff"
_NAME = re.compile(r"^[a-z][a-z0-9_.]{0,63}$")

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
        if not self.id or len(self.id) > 200:
            raise InvalidInput("subject id must be 1 to 200 characters")


def _check_json(value: object, depth: int = 0) -> None:
    if depth > 20:
        raise InvalidInput("audit data is nested too deeply")
    if value is None or isinstance(value, bool | int | str):
        return
    if isinstance(value, list):
        for item in value:
            _check_json(item, depth + 1)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise InvalidInput("audit data keys must be strings")
            _check_json(item, depth + 1)
        return
    raise InvalidInput(f"audit data cannot hold {type(value).__name__} values")


def canonical_json(data: Mapping[str, JsonValue]) -> str:
    """The one text form of audit ``data``: sorted keys, ``,`` and ``:`` separators, ASCII.

    Only strings, whole numbers, booleans, null, lists and objects are allowed (no floats).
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
    reason: str | None,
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
            _field(reason),
            _field(data_json),
        ]
    )


def audit_hash(prev_hash: bytes, payload: bytes) -> bytes:
    """SHA-256 of the domain tag, the previous hash and the payload."""
    if len(prev_hash) != 32:
        raise InvalidInput("prev_hash must be 32 bytes")
    return hashlib.sha256(HASH_DOMAIN + prev_hash + payload).digest()


class AuditFunction(Protocol):
    """The signature of ``audit.audit`` (BUILD.md 4.5).

    Appends one entry to the church's chain inside the caller's transaction (``conn`` is a
    ``tenant_tx`` for the actor's church), so the entry and the change it records commit or
    roll back together. ``occurred_at`` comes from the injected clock. ``action`` matches
    ``^[a-z][a-z0-9_.]{0,63}$``; ``data`` holds no names, emails or keys.
    """

    def __call__(
        self,
        conn: Conn,
        *,
        actor: Principal,
        action: str,
        subject: SubjectRef,
        reason: str | None,
        data: Mapping[str, JsonValue],
        occurred_at: datetime,
    ) -> None: ...
