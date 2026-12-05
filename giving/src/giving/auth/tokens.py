# SPDX-License-Identifier: AGPL-3.0-or-later
"""Random tokens for sign-in links and session cookies, and the only form we store.

A token is ``TOKEN_BYTES`` (32) random bytes from the operating system, URL-safe base64
without padding: exactly 43 characters. The database keeps only ``sha256(token)``
(``login_tokens.token_hash``, ``sessions.token_hash``), so a copy of the database cannot be
used to sign in. Anything that is not the shape of one of our tokens is refused before it
reaches a query.
"""

from __future__ import annotations

import hashlib
import re
import secrets
from typing import Final

from giving.contracts.auth import TOKEN_BYTES

TOKEN_LENGTH: Final = 43  # base64 of 32 bytes, unpadded
_TOKEN_SHAPE: Final = re.compile(r"^[A-Za-z0-9_-]{43}$")


def new_token() -> str:
    """A fresh random token (32 bytes from ``secrets``)."""
    return secrets.token_urlsafe(TOKEN_BYTES)


def is_token_shaped(token: str) -> bool:
    """True if ``token`` could be one of ours (43 URL-safe base64 characters)."""
    return bool(_TOKEN_SHAPE.fullmatch(token))


def token_hash(token: str) -> bytes:
    """The SHA-256 of the token: the only form ever stored."""
    return hashlib.sha256(token.encode("ascii")).digest()
