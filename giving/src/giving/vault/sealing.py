# SPDX-License-Identifier: AGPL-3.0-or-later
"""``seal``, ``open_sealed`` and ``blind_index`` (BUILD.md 4.3), to the signatures in
``contracts.vault``.

``conn`` must be the church's own ``tenant_tx``: the keys are read through it, so in another
church's transaction the key is simply not there (``NoDataKey``).
"""

from __future__ import annotations

from giving.contracts.states import DataKeyKind
from giving.contracts.vault import (
    BlindIndexFunction,
    BlindIndexVersionedFunction,
    IndexPurpose,
    KeyVault,
    OpenFunction,
    Sealed,
    SealFunction,
    SealPurpose,
)
from giving.core.ids import TenantId
from giving.db.pool import Conn
from giving.vault.crypto import (
    SealedValueDoesNotOpen,
    index_with_key,
    open_with_key,
    seal_with_key,
)
from giving.vault.keys import NoDataKey, current_key, load_key, share_church_keys


def seal(
    plaintext: bytes,
    *,
    tenant_id: TenantId,
    purpose: SealPurpose,
    vault: KeyVault,
    conn: Conn,
) -> Sealed:
    """Seal under the church's current seal key. Store ``.encode()``."""
    version, key = current_key(conn, tenant_id, DataKeyKind.SEAL, vault=vault)
    return seal_with_key(key, version, plaintext, tenant_id=tenant_id, purpose=purpose)


def open_sealed(
    sealed: Sealed,
    *,
    tenant_id: TenantId,
    purpose: SealPurpose,
    vault: KeyVault,
    conn: Conn,
) -> bytes:
    """Open with the seal key of the version the value names (retired keys still open).
    Raises ``SealedValueDoesNotOpen`` on the wrong church, purpose or any tampering,
    including a version this church has no key for (a changed version byte, or a
    ``tenant_id`` other than this transaction's church)."""
    try:
        key = load_key(conn, tenant_id, DataKeyKind.SEAL, sealed.key_version, vault=vault)
    except NoDataKey:
        raise SealedValueDoesNotOpen("the sealed value does not open") from None
    return open_with_key(key, sealed, tenant_id=tenant_id, purpose=purpose)


def blind_index_versioned(
    value: str, *, tenant_id: TenantId, purpose: IndexPurpose, vault: KeyVault, conn: Conn
) -> tuple[bytes, int]:
    """``contracts.vault.BlindIndexVersionedFunction``: the blind index under the church's
    current index key, and that key's version, read in the same statement as the key
    (stored beside the index, for example ``givers.email_bidx_key_version``). The caller
    holds ``share_church_keys`` for its transaction."""
    version, key = current_key(conn, tenant_id, DataKeyKind.INDEX, vault=vault)
    return index_with_key(key, value, purpose=purpose), version


def blind_index(
    value: str, *, tenant_id: TenantId, purpose: IndexPurpose, vault: KeyVault, conn: Conn
) -> bytes:
    """HMAC-SHA256 under the church's current index key of ``index_message(purpose, value)``."""
    return blind_index_versioned(
        value, tenant_id=tenant_id, purpose=purpose, vault=vault, conn=conn
    )[0]


def payer_key_for(
    fingerprint: str | None, *, tenant_id: TenantId, vault: KeyVault, conn: Conn
) -> tuple[bytes, int] | tuple[None, None]:
    """The payer's processor fingerprint as ``gifts.payer_key`` holds it (R3 F5): the blind
    index under the church's current index key (purpose ``payer.fingerprint``) and that key's
    version; ``(None, None)`` when the processor reported no fingerprint. The fingerprint
    itself is never stored. Takes the shared key lock for ``conn``'s transaction."""
    if not fingerprint:
        return None, None
    share_church_keys(conn, tenant_id)
    return blind_index_versioned(
        fingerprint, tenant_id=tenant_id, purpose=IndexPurpose.PAYER_FINGERPRINT, vault=vault,
        conn=conn,
    )  # fmt: skip


# mypy checks that each function is the contract's (contract-gaps 39).
_SEAL: SealFunction = seal
_OPEN: OpenFunction = open_sealed
_INDEX: BlindIndexFunction = blind_index
_INDEX_VERSIONED: BlindIndexVersionedFunction = blind_index_versioned
