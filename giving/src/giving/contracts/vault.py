# SPDX-License-Identifier: AGPL-3.0-or-later
"""The key vault and sealing contracts (BUILD.md 4.3, decisions D13, D14,
ENGINEERING-STANDARDS S6 to S8). Implemented by P02.

Layers:

1. A **master key** (key-encryption key) lives only in the ``KeyVault`` (this build:
   ``LocalKeyVault``, master key from the environment; later a cloud key service).
2. Each church has **data keys** in ``tenant_keys``: a ``seal`` family and an ``index``
   family, each versioned, stored only as ``WrappedKey`` blobs the vault can open.
3. Values are **sealed** with AES-256-GCM under the church's current ``seal`` key. The
   associated data binds the church, the purpose and the key version (``aad_for``), so a
   sealed value copied to another church, or used for another purpose, will not open.
4. Lookups by email use a **blind index**: HMAC-SHA256 under the church's ``index`` key of
   ``purpose|normalized value``.

``Sealed.encode`` is the storage format of every ``*_sealed`` column.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Final, Protocol

from giving.core.errors import InvalidInput
from giving.core.ids import TenantId

if TYPE_CHECKING:
    from giving.db.pool import Conn

SEALED_FORMAT_VERSION: Final = 1
NONCE_BYTES: Final = 12
TAG_BYTES: Final = 16


class SealPurpose(StrEnum):
    """What a sealed value is. Part of the associated data: a value sealed for one purpose
    will not open as another."""

    GIVER_IDENTITY = "giver.identity"  # JSON {"name": ..., "email": ...}
    USER_IDENTITY = "user.identity"
    USER_TOTP_SEED = "user.totp_seed"
    PROVIDER_API_KEY = "provider.api_key"
    PROVIDER_WEBHOOK_SIGNING_KEY = "provider.webhook_signing_key"
    OUTBOX_RECIPIENT = "outbox.recipient"
    OUTBOX_PARAMS = "outbox.params"
    STATEMENT_CONTENT = "statement.content"
    AUTHORIZATION_TEXT = "authorization.text"  # the exact wording the giver accepted
    BANK_NAME = "payment_method.bank_name"
    AUDIT_REASON_NOTE = "audit.reason_note"  # a person's own words about why they looked


class IndexPurpose(StrEnum):
    GIVER_EMAIL = "giver.email"
    USER_EMAIL = "user.email"
    RATE_LIMIT = "ratelimit"  # a church's rate-limit bucket keys (contracts.ratelimit)


@dataclass(frozen=True, slots=True)
class WrappedKey:
    """A data key encrypted by the vault's master key. ``blob`` is opaque to everyone but the
    vault that made it. Stored in ``tenant_keys`` (``kek_id``, ``kek_version``,
    ``wrapped_key``)."""

    kek_id: str
    kek_version: int
    blob: bytes

    def __repr__(self) -> str:
        return f"WrappedKey(kek_id={self.kek_id!r}, kek_version={self.kek_version}, blob=<hidden>)"


class KeyVault(Protocol):
    """Holds the master key. Never returns it. Binds the church into every wrap."""

    def wrap(self, data_key: bytes, tenant_id: TenantId) -> WrappedKey:
        """Encrypt a 32-byte data key for church ``tenant_id``."""
        ...

    def unwrap(self, wrapped: WrappedKey, tenant_id: TenantId) -> bytes:
        """Decrypt a data key. Raises if it was wrapped for another church or tampered with."""
        ...

    def service_mac(self, message: bytes) -> bytes:
        """HMAC-SHA256 (32 bytes) under a service-wide key the vault derives from its master
        key and never returns. Used **only** for ``rate_buckets_global`` keys, which belong
        to no church (``contracts.ratelimit``). ``LocalKeyVault`` derives it with HKDF;
        a cloud key service uses its own MAC key."""
        ...


@dataclass(frozen=True, slots=True)
class Sealed:
    """A value sealed with AES-256-GCM under one of a church's ``seal`` data keys.

    ``ciphertext`` includes the 16-byte GCM tag at the end. Storage format (``encode``):
    one byte format version (1), four bytes big-endian ``key_version``, 12 bytes nonce, then
    the ciphertext.
    """

    key_version: int
    nonce: bytes
    ciphertext: bytes

    def __post_init__(self) -> None:
        if not 1 <= self.key_version < 2**31:
            raise InvalidInput("key_version must be from 1 to 2**31 - 1")
        if len(self.nonce) != NONCE_BYTES:
            raise InvalidInput("the nonce must be 12 bytes")
        if len(self.ciphertext) < TAG_BYTES:
            raise InvalidInput("the ciphertext is shorter than its tag")

    def encode(self) -> bytes:
        return (
            bytes([SEALED_FORMAT_VERSION])
            + self.key_version.to_bytes(4, "big")
            + self.nonce
            + self.ciphertext
        )

    @classmethod
    def decode(cls, data: bytes) -> Sealed:
        if len(data) < 1 + 4 + NONCE_BYTES + TAG_BYTES or data[0] != SEALED_FORMAT_VERSION:
            raise InvalidInput("not a sealed value")
        return cls(
            key_version=int.from_bytes(data[1:5], "big"),
            nonce=data[5 : 5 + NONCE_BYTES],
            ciphertext=data[5 + NONCE_BYTES :],
        )

    def __repr__(self) -> str:
        return f"Sealed(key_version={self.key_version}, <{len(self.ciphertext)} bytes>)"


def aad_for(tenant_id: TenantId, purpose: SealPurpose, key_version: int) -> bytes:
    """The AES-GCM associated data: ``giving-seal-v1|<tenant uuid>|<purpose>|<key version>``."""
    return f"giving-seal-v1|{tenant_id}|{purpose.value}|{key_version}".encode("ascii")


def normalize_for_index(value: str) -> str:
    """How a value is normalized before its blind index is computed: Unicode NFC, surrounding
    whitespace removed, lower case. ``Giver001@Example.TEST `` and ``giver001@example.test``
    give the same index."""
    return unicodedata.normalize("NFC", value).strip().lower()


def index_message(purpose: IndexPurpose, value: str) -> bytes:
    """The exact bytes HMAC-SHA256 is computed over: ``<purpose>|<normalized value>`` in UTF-8."""
    return f"{purpose.value}|{normalize_for_index(value)}".encode()


class SealFunction(Protocol):
    """``vault.seal``: seal under the church's current seal key (looked up through ``conn``,
    which must be a ``tenant_tx`` for ``tenant_id``)."""

    def __call__(
        self,
        plaintext: bytes,
        *,
        tenant_id: TenantId,
        purpose: SealPurpose,
        vault: KeyVault,
        conn: Conn,
    ) -> Sealed: ...


class OpenFunction(Protocol):
    """``vault.open_sealed``: raises on the wrong church, the wrong purpose or tampering."""

    def __call__(
        self,
        sealed: Sealed,
        *,
        tenant_id: TenantId,
        purpose: SealPurpose,
        vault: KeyVault,
        conn: Conn,
    ) -> bytes: ...


class BlindIndexFunction(Protocol):
    """``vault.blind_index``: HMAC-SHA256(index key, ``index_message(purpose, value)``),
    32 bytes, under the church's current index key."""

    def __call__(
        self,
        value: str,
        *,
        tenant_id: TenantId,
        purpose: IndexPurpose,
        vault: KeyVault,
        conn: Conn,
    ) -> bytes: ...
