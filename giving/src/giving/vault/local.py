# SPDX-License-Identifier: AGPL-3.0-or-later
"""``LocalKeyVault``: the ``KeyVault`` for development and tests (decision D13).

The master key (the key-encryption key) is given to the program at start-up, for example
from an environment variable read by the entry point (Phase 2 adds ``GIVING_MASTER_KEYS`` to
``core.config``; until then the vault takes its keys as an argument). A cloud key service
implementing the same ``KeyVault`` protocol replaces it before real money.

Master keys are versioned. New data keys are always wrapped under the newest version; older
versions are kept so the data keys they wrapped still open. To drop an old master version,
add the new one, run ``vault.rewrap_church_keys`` for every church (migration 0002 grants
re-wrapping and nothing else), then remove the old version from the setting. The
``service_mac`` key comes from the **lowest** version held (review F12), so dropping that
version resets the global rate-limit buckets (they last one window; nothing else is lost).

**One key, one purpose (hardening fix B item 4; R2 F11).** A master key is never used
directly. Three keys are derived from it with HKDF-SHA256, each under its own label: the
**wrapping** key (``giving-wrap-v2``), the **service MAC** key (``giving-service-mac-v1``)
and the **key check** (``giving-key-check-v1``, stored in ``master_key_checks`` so a wrong
master key is refused before anything is done: ``vault.keycheck``).

**The wrap format** (stored in ``tenant_keys``): ``blob = nonce(12) || AES-256-GCM(
wrap_key, nonce, data_key, aad)`` with ``aad = "giving-wrap-v1|<kek_id>|<kek_version>|
<tenant uuid>"`` and a fresh random nonce per wrap. New wraps have ``kek_id = "local-v2"``
and ``wrap_key`` the derived wrapping key. Keys wrapped before fix B have ``kek_id =
"local"`` and were wrapped under the master key itself; they still open, and
``rewrap-keys`` moves them to ``local-v2`` (``rewrap_church_keys`` re-wraps every key whose
``kek_id`` differs from what the vault would write now), after which the master key is no
longer used as a cipher key anywhere. Accepted limits (review
F8, F9): the wrap does not bind the data key's kind or version, and a sealed value's
associated data does not bind its row. Both need write access to the database to exploit
(copying a wrapped key or a sealed value within one church); migration 0002's
``tenant_keys_guard`` refuses inserting a key version out of order. Changing either would
change the stored format of every church's keys and values.

The vault never returns or prints a master key: ``repr`` hides them and the object cannot
be pickled or copied.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import re
import secrets
from collections.abc import Mapping
from typing import Final, NoReturn

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from giving.contracts.vault import NONCE_BYTES, TAG_BYTES, WrappedKey
from giving.core.errors import ConfigError, InvalidInput
from giving.core.ids import TenantId
from giving.vault.crypto import DATA_KEY_BYTES

LOCAL_KEK_ID: Final = "local-v2"
"""``tenant_keys.kek_id`` of every data key this vault wraps now (under the derived wrapping
key)."""
LEGACY_KEK_ID: Final = "local"
"""``tenant_keys.kek_id`` of a data key wrapped before fix B, under the master key itself.
Still opened; ``rewrap-keys`` moves it to ``LOCAL_KEK_ID``."""

_WRAPPED_BYTES: Final = NONCE_BYTES + DATA_KEY_BYTES + TAG_BYTES
_SERVICE_MAC_INFO: Final = b"giving-service-mac-v1"
_WRAP_INFO: Final = b"giving-wrap-v2"
_KEY_CHECK_INFO: Final = b"giving-key-check-v1"
_SPEC_ITEM = re.compile(r"^([1-9][0-9]{0,8}):([A-Za-z0-9+/=_-]+)$")


class WrappedKeyDoesNotOpen(InvalidInput):
    """The wrapped data key belongs to another church or another vault, names a master key
    version this vault does not hold, or was changed."""


def _wrap_aad(kek_id: str, kek_version: int, tenant_id: TenantId) -> bytes:
    return f"giving-wrap-v1|{kek_id}|{kek_version}|{tenant_id}".encode("ascii")


def _derive(master: bytes, info: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info).derive(master)


def _check_master_key(version: int, key: bytes) -> None:
    if not 1 <= version < 2**31:
        raise ConfigError("a master key version is from 1 to 2**31 - 1")
    if len(key) != DATA_KEY_BYTES:
        raise ConfigError("a master key is 32 bytes")
    if len(set(key)) < 8:
        raise ConfigError("a master key must be random bytes, not a pattern")


class LocalKeyVault:
    """A ``KeyVault`` whose master keys are held in this process.

    ``master_keys`` maps version to 32 random bytes; the highest version wraps new data keys.
    """

    __slots__ = ("_current", "_keys", "_service_mac_key", "_wrap_keys")

    def __init__(self, master_keys: Mapping[int, bytes]) -> None:
        if not master_keys:
            raise ConfigError("the key vault needs at least one master key")
        for version, key in master_keys.items():
            _check_master_key(version, key)
        self._keys: dict[int, bytes] = dict(master_keys)
        self._wrap_keys = {v: _derive(k, _WRAP_INFO) for v, k in self._keys.items()}
        self._current = max(self._keys)
        # From the lowest version, not the current one (review F12): adding a master key
        # version must not change every ``rate_buckets_global`` key, and two processes
        # holding different newest versions during a roll-out must agree.
        self._service_mac_key = _derive(self._keys[min(self._keys)], _SERVICE_MAC_INFO)

    @classmethod
    def from_spec(cls, spec: str) -> LocalKeyVault:
        """Build from text ``"<version>:<base64 key>[,<version>:<base64 key>...]"``, the
        format of the master-key setting. Error messages never repeat the text."""
        keys: dict[int, bytes] = {}
        for item in (part.strip() for part in spec.split(",")):
            match = _SPEC_ITEM.match(item)
            if match is None:
                raise ConfigError("the master key setting is not '<version>:<base64>' items")
            version = int(match.group(1))
            if version in keys:
                raise ConfigError("the master key setting repeats a version")
            try:
                keys[version] = base64.b64decode(
                    match.group(2).replace("-", "+").replace("_", "/"), validate=True
                )
            except (binascii.Error, ValueError):
                raise ConfigError("a master key is not valid base64") from None
        return cls(keys)

    @staticmethod
    def generate_spec(version: int = 1) -> str:
        """A new master key in ``from_spec`` format, for an operator setting up a copy."""
        return f"{version}:{base64.b64encode(secrets.token_bytes(DATA_KEY_BYTES)).decode()}"

    @property
    def current_version(self) -> int:
        """The master key version that wraps new data keys."""
        return self._current

    @property
    def versions(self) -> tuple[int, ...]:
        """Every master key version this vault holds, lowest first."""
        return tuple(sorted(self._keys))

    def key_check(self, version: int) -> bytes:
        """The check value of master key ``version`` (module docstring): equal for the same
        key, and useless for finding the key or any key derived from it."""
        if version not in self._keys:
            raise InvalidInput("this vault holds no master key of that version")
        return _derive(self._keys[version], _KEY_CHECK_INFO)

    def wrap(self, data_key: bytes, tenant_id: TenantId) -> WrappedKey:
        if len(data_key) != DATA_KEY_BYTES:
            raise InvalidInput("a data key is 32 bytes")
        nonce = secrets.token_bytes(NONCE_BYTES)
        aad = _wrap_aad(LOCAL_KEK_ID, self._current, tenant_id)
        blob = nonce + AESGCM(self._wrap_keys[self._current]).encrypt(nonce, data_key, aad)
        return WrappedKey(kek_id=LOCAL_KEK_ID, kek_version=self._current, blob=blob)

    def unwrap(self, wrapped: WrappedKey, tenant_id: TenantId) -> bytes:
        if wrapped.kek_id == LOCAL_KEK_ID:
            key = self._wrap_keys.get(wrapped.kek_version)
        elif wrapped.kek_id == LEGACY_KEK_ID:
            key = self._keys.get(wrapped.kek_version)
        else:
            key = None
        if key is None or len(wrapped.blob) != _WRAPPED_BYTES:
            raise WrappedKeyDoesNotOpen("this vault cannot open that data key")
        aad = _wrap_aad(wrapped.kek_id, wrapped.kek_version, tenant_id)
        try:
            return AESGCM(key).decrypt(wrapped.blob[:NONCE_BYTES], wrapped.blob[NONCE_BYTES:], aad)
        except InvalidTag:
            raise WrappedKeyDoesNotOpen("this vault cannot open that data key") from None

    def service_mac(self, message: bytes) -> bytes:
        return hmac.new(self._service_mac_key, message, hashlib.sha256).digest()

    def __repr__(self) -> str:
        return f"LocalKeyVault(versions={sorted(self._keys)}, keys=<hidden>)"

    def __reduce__(self) -> NoReturn:
        raise TypeError("a key vault cannot be pickled or copied")

    def __copy__(self) -> NoReturn:
        raise TypeError("a key vault cannot be pickled or copied")

    def __deepcopy__(self, memo: object) -> NoReturn:
        raise TypeError("a key vault cannot be pickled or copied")
