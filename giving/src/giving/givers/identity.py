# SPDX-License-Identifier: AGPL-3.0-or-later
"""Checking and encoding a giver's identity and the processor references we keep. Pure: no
database, no keys.

Error messages never repeat the value that failed: it may be a name or an email.
"""

from __future__ import annotations

import contextlib
import json
import re
import unicodedata
from typing import Final

from giving.contracts.givers import GiverIdentity
from giving.core.errors import InvalidInput

MAX_EMAIL: Final = 254
MAX_EMAIL_LOCAL: Final = 64
MAX_NAME: Final = 200
_REF = re.compile(r"[A-Za-z0-9_.-]{1,200}")
_LAST4 = re.compile(r"[0-9]{4}")

ERASED_IDENTITY: Final = b"{}"
"""What an erased giver's identity is sealed as."""

_NOT_JSON: Final = object()


def _has_hidden_or_control(text: str) -> bool:
    return any(unicodedata.category(ch).startswith("C") for ch in text)


def clean_email(email: str) -> str:
    """The address to store: Unicode NFC, surrounding whitespace removed, case kept.

    Deliberately loose (one ``@``, a dotted domain, no spaces or control characters): the
    processor and the sign-in link are the real test of an address."""
    value = unicodedata.normalize("NFC", email).strip()
    local, at, domain = value.rpartition("@")
    if (
        not 3 <= len(value) <= MAX_EMAIL
        or not at
        or "@" in local
        or not 1 <= len(local) <= MAX_EMAIL_LOCAL
        or "." not in domain.strip(".")
        or domain.startswith(".")
        or domain.endswith(".")
        or any(ch.isspace() for ch in value)
        or _has_hidden_or_control(value)
    ):
        raise InvalidInput("that is not an email address we can use")
    return value


def clean_name(name: str) -> str:
    """The name to store: Unicode NFC, surrounding whitespace removed, 1 to 200 characters,
    no control or invisible formatting characters."""
    value = unicodedata.normalize("NFC", name).strip()
    if not 1 <= len(value) <= MAX_NAME or _has_hidden_or_control(value):
        raise InvalidInput("a name is 1 to 200 visible characters")
    return value


def identity_bytes(name: str, email: str) -> bytes:
    """The plaintext of ``givers.identity_sealed``: JSON ``{"email": ..., "name": ...}``."""
    return json.dumps(
        {"email": email, "name": name}, ensure_ascii=False, separators=(",", ":"), sort_keys=True
    ).encode()


def parse_identity(plaintext: bytes) -> GiverIdentity | None:
    """Read ``identity_bytes`` back. ``None`` for an erased giver (``{}``).

    The refusal is raised outside the ``except`` (review F13): raised inside it, even
    ``from None``, its ``__context__`` would keep the decoding error, whose ``doc`` or
    ``object`` is the opened plaintext, for any error reporter that walks the chain."""
    data: object = _NOT_JSON
    with contextlib.suppress(UnicodeDecodeError, ValueError):
        data = json.loads(plaintext)
    if data is _NOT_JSON:
        raise InvalidInput("a sealed identity is not valid JSON")
    if data == {}:
        return None
    if (
        not isinstance(data, dict)
        or set(data) != {"name", "email"}
        or not all(isinstance(v, str) for v in data.values())
    ):
        raise InvalidInput("a sealed identity is not a name and an email")
    return GiverIdentity(name=data["name"], email=data["email"])


def check_ref(value: str, what: str) -> str:
    """A processor reference (customer, payment method, mandate): 1 to 200 of
    ``A-Z a-z 0-9 _ . -``. ``what`` names the field in the error, never the value."""
    if not _REF.fullmatch(value):
        raise InvalidInput(f"{what} is not a processor reference")
    return value


def check_last4(value: str) -> str:
    if not _LAST4.fullmatch(value):
        raise InvalidInput("last four must be four digits")
    return value
