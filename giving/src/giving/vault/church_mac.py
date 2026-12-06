# SPDX-License-Identifier: AGPL-3.0-or-later
"""Keyed MACs under a church's own ``audit`` data key, for evidence the database alone must
not be able to forge (CONFIRM N3, N4, N12; migration 0012).

The audit key (``vault.keys.audit_key``) is a church data key wrapped by the master key: it
lives in ``tenant_keys`` only wrapped, so someone with the database but not the master keys
cannot use it. It survives a master-key change (``rewrap-keys`` re-wraps it), unlike the
vault's service key, which is derived from the lowest master-key version held.

Each use names its own purpose (``MacPurpose``); the message is the purpose's label and the
values, joined with ``|``, under a key derived for church MACs (so no message here can equal
an audit entry's MAC, ``contracts.audit.audit_mac``):

* ``DELIVERY``: an email handed to the mail sender (``notify.delivery``): church, outbox row,
  its key, the database's time;
* ``ACTIVATION``: an account made active by a change (``providers.activation``): church,
  account, processor account id, change, activation time;
* ``ANCHOR``: the record's newest entry (``audit.macs``): church, number, hash, MAC count.
"""

from __future__ import annotations

import hashlib
import hmac
from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Final

from giving.contracts.states import DataKeyKind
from giving.core.ids import TenantId
from giving.vault.keys import KeyRing, NoDataKey, audit_key

if TYPE_CHECKING:
    from giving.contracts.vault import KeyVault
    from giving.db.pool import Conn

_DOMAIN: Final = b"giving-church-mac-v1"


class MacPurpose(StrEnum):
    DELIVERY = "delivery"
    ACTIVATION = "activation"
    ANCHOR = "anchor"


def _message(purpose: MacPurpose, values: tuple[object, ...]) -> bytes:
    parts = [purpose.value.encode()]
    for value in values:
        if isinstance(value, bytes):
            parts.append(value.hex().encode())
        elif isinstance(value, datetime):
            parts.append(value.astimezone(UTC).isoformat(timespec="microseconds").encode())
        else:
            parts.append(str(value).encode())
    return b"|".join(parts)


def _mac(key: bytes, purpose: MacPurpose, values: tuple[object, ...]) -> bytes:
    derived = hmac.new(key, _DOMAIN, hashlib.sha256).digest()
    return hmac.new(derived, _message(purpose, values), hashlib.sha256).digest()


def church_mac(
    conn: Conn,
    tenant_id: TenantId,
    purpose: MacPurpose,
    *values: object,
    vault: KeyVault,
    at: datetime,
) -> tuple[int, bytes]:
    """The MAC of ``values`` for ``purpose`` under the church's current audit key, and that
    key's version (made the first time it is needed)."""
    version, key = audit_key(conn, tenant_id, vault=vault, at=at)
    return version, _mac(key, purpose, (tenant_id, *values))


def church_mac_checks(
    conn: Conn,
    tenant_id: TenantId,
    purpose: MacPurpose,
    *values: object,
    version: int,
    mac: bytes,
    vault: KeyVault,
) -> bool:
    """Whether ``mac`` is the MAC of ``values`` under the church's audit key ``version``.
    A version the church never had does not check."""
    try:
        key = KeyRing(conn, tenant_id, vault=vault).key(DataKeyKind.AUDIT, version)
    except NoDataKey:
        return False
    return hmac.compare_digest(_mac(key, purpose, (tenant_id, *values)), bytes(mac))
