# SPDX-License-Identifier: AGPL-3.0-or-later
"""Random tokens for sign-in links and session cookies, and the only form we store.

A token is ``TOKEN_BYTES`` (32) random bytes from the operating system, URL-safe base64
without padding: exactly 43 characters. The database keeps only ``token_mac(vault, token)``
(``login_tokens.token_hash``, ``sessions.token_hash``, ``stop_tokens.token_mac``): an
HMAC-SHA256 under the key vault's service key, which never leaves the vault. So a copy of the
database cannot be used to sign in, and (CONFIRM N3) a row written into the database by
someone who has the program's database login but not the master keys is no session and no
link: they cannot compute the stored form of a token of their choosing. Anything that is not
the shape of one of our tokens is refused before it reaches a query.
"""

from __future__ import annotations

import hashlib
import re
import secrets
from typing import Final

from giving.contracts.auth import TOKEN_BYTES
from giving.contracts.vault import KeyVault

TOKEN_LENGTH: Final = 43  # base64 of 32 bytes, unpadded
_TOKEN_SHAPE: Final = re.compile(r"^[A-Za-z0-9_-]{43}$")


def new_token() -> str:
    """A fresh random token (32 bytes from ``secrets``)."""
    return secrets.token_urlsafe(TOKEN_BYTES)


def is_token_shaped(token: str) -> bool:
    """True if ``token`` could be one of ours (43 URL-safe base64 characters)."""
    return bool(_TOKEN_SHAPE.fullmatch(token))


def token_hash(token: str) -> bytes:
    """The unkeyed SHA-256 of a token. Stored before migration 0012; no longer used for any
    stored token (``token_mac``), kept for the tests that prove a row of this form is
    refused."""
    return hashlib.sha256(token.encode("ascii")).digest()


TOKEN_MAC_PREFIX: Final = b"giving-bearer-token-v1|"


def token_mac(vault: KeyVault, token: str) -> bytes:
    """The only form of a bearer token ever stored (module docstring): HMAC-SHA256 under
    the vault's service key of ``giving-bearer-token-v1|<token>``. 32 bytes."""
    return vault.service_mac(TOKEN_MAC_PREFIX + token.encode("ascii"))
