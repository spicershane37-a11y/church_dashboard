# SPDX-License-Identifier: AGPL-3.0-or-later
"""The cryptography itself, with no database: AES-256-GCM sealing and HMAC-SHA256 blind
indexes under a key the caller already holds (decision D13, ``contracts.vault``).

Kept apart from the database code so every property (round trip, wrong church, wrong
purpose, tampering) can be tested over thousands of generated inputs.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from typing import Final

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from giving.contracts.vault import (
    NONCE_BYTES,
    IndexPurpose,
    Sealed,
    SealPurpose,
    aad_for,
    index_message,
)
from giving.core.errors import InvalidInput
from giving.core.ids import TenantId

DATA_KEY_BYTES: Final = 32
"""Every data key, and the master key, is 256 bits."""


class SealedValueDoesNotOpen(InvalidInput):
    """The sealed value was made for another church, another purpose or another key, or it
    was changed after sealing. The message never says which."""


def new_data_key() -> bytes:
    """A fresh 256-bit key from the operating system's secure random source."""
    return secrets.token_bytes(DATA_KEY_BYTES)


def _check_key(key: bytes) -> None:
    if len(key) != DATA_KEY_BYTES:
        raise InvalidInput("a data key is 32 bytes")


def seal_with_key(
    key: bytes, key_version: int, plaintext: bytes, *, tenant_id: TenantId, purpose: SealPurpose
) -> Sealed:
    """Seal ``plaintext`` under ``key`` (version ``key_version``) with a fresh random nonce.
    The associated data binds the church, the purpose and the key version (``aad_for``)."""
    _check_key(key)
    nonce = secrets.token_bytes(NONCE_BYTES)
    aad = aad_for(tenant_id, purpose, key_version)
    return Sealed(
        key_version=key_version,
        nonce=nonce,
        ciphertext=AESGCM(key).encrypt(nonce, plaintext, aad),
    )


def open_with_key(
    key: bytes, sealed: Sealed, *, tenant_id: TenantId, purpose: SealPurpose
) -> bytes:
    """Open ``sealed`` with ``key``. Raises ``SealedValueDoesNotOpen`` for the wrong church,
    purpose, key or version, or any change to nonce, ciphertext or tag."""
    _check_key(key)
    aad = aad_for(tenant_id, purpose, sealed.key_version)
    try:
        return AESGCM(key).decrypt(sealed.nonce, sealed.ciphertext, aad)
    except InvalidTag:
        raise SealedValueDoesNotOpen("the sealed value does not open") from None


def index_with_key(key: bytes, value: str, *, purpose: IndexPurpose) -> bytes:
    """HMAC-SHA256 of ``index_message(purpose, value)`` under ``key``: 32 bytes."""
    _check_key(key)
    return hmac.new(key, index_message(purpose, value), hashlib.sha256).digest()
