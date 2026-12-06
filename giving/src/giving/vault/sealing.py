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
    RowBinding,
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
from giving.vault.integrity import RowPurpose, listed_sealed_place, row_mac_checks
from giving.vault.keys import KeyRing, NoDataKey, current_key, load_key, share_church_keys

_BEFORE_0013 = (
    "select digest, row_mac from sealed_before_0013 where tenant_id = %s and tbl = %s"
    " and col = %s and row_ref = %s and digest = sha256(%s)"
)


def check_place(
    conn: Conn,
    tenant_id: TenantId,
    sealed: Sealed,
    bind: RowBinding,
    *,
    vault: KeyVault,
    ring: KeyRing | None = None,
) -> None:
    """Refuse (``SealedValueDoesNotOpen``) a format-1 value that is not exactly the value the
    migration found in this row and column (``open_sealed``), or whose listing carries no MAC
    that checks (migration 0015: ``upgrade-integrity`` writes it; a listing the owner added
    is none). A format-2 value carries its place in its associated data, checked when it is
    opened."""
    if sealed.bound:
        return
    found = conn.execute(
        _BEFORE_0013, (tenant_id, bind.table, bind.column, bind.row, sealed.encode())
    ).fetchone()
    if found is None:
        raise SealedValueDoesNotOpen("the sealed value does not open")
    row_id, fields = listed_sealed_place(bind.table, bind.column, bind.row, bytes(found[0]))
    if not row_mac_checks(
        conn, tenant_id, RowPurpose.LISTED_SEALED, "sealed_before_0013", row_id, *fields,
        stored=found[1], vault=vault, ring=ring,
    ):  # fmt: skip
        raise SealedValueDoesNotOpen("the sealed value does not open")


def seal(
    plaintext: bytes,
    *,
    tenant_id: TenantId,
    purpose: SealPurpose,
    vault: KeyVault,
    conn: Conn,
    bind: RowBinding,
) -> Sealed:
    """Seal under the church's current seal key, bound to the row and column it will be
    stored in (``bind``). Store ``.encode()``."""
    version, key = current_key(conn, tenant_id, DataKeyKind.SEAL, vault=vault)
    return seal_with_key(key, version, plaintext, tenant_id=tenant_id, purpose=purpose,
                         bind=bind)  # fmt: skip


def open_sealed(
    sealed: Sealed,
    *,
    tenant_id: TenantId,
    purpose: SealPurpose,
    vault: KeyVault,
    conn: Conn,
    bind: RowBinding,
) -> bytes:
    """Open with the seal key of the version the value names (retired keys still open).
    Raises ``SealedValueDoesNotOpen`` on the wrong church, purpose, table, column or row, or
    any tampering, including a version this church has no key for (a changed version byte,
    or a ``tenant_id`` other than this transaction's church). A value sealed before
    migration 0013 (format 1, not bound to its row) opens only if the migration found exactly
    these bytes in exactly this row and column (``sealed_before_0013``, written only by the
    migration): a copy of it anywhere else does not open."""
    check_place(conn, tenant_id, sealed, bind, vault=vault)
    try:
        key = load_key(conn, tenant_id, DataKeyKind.SEAL, sealed.key_version, vault=vault)
    except NoDataKey:
        raise SealedValueDoesNotOpen("the sealed value does not open") from None
    return open_with_key(key, sealed, tenant_id=tenant_id, purpose=purpose, bind=bind)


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
