# SPDX-License-Identifier: AGPL-3.0-or-later
"""Key vault, sealing, blind indexes and key rotation (P02).

* ``LocalKeyVault`` (``vault.local``): the ``KeyVault`` for development and tests.
* ``seal``, ``open_sealed``, ``blind_index``, ``blind_index_versioned`` (``vault.sealing``):
  the contract functions.
* ``first_church_keys`` (``vault.keys``): the ``FirstChurchKeys`` that ``Tenancy`` is built
  with, for a new church's first data keys (decision 26); ``ensure_church_keys`` for a
  church made without them.
* ``rotate_seal_key``, ``reseal_all``, ``rotate_index_key``, ``rotation_status``
  (``vault.rotation``): data-key rotation, resumable; ``rewrap_church_keys`` (``vault.keys``)
  for a new master key.

The only writer of ``tenant_keys``. Calls nothing outside ``contracts``, ``core`` and ``db``.
"""

from giving.contracts.vault import Reindexer, Resealer
from giving.vault.crypto import SealedValueDoesNotOpen
from giving.vault.keys import (
    NoDataKey,
    audit_key,
    ensure_church_keys,
    first_church_keys,
    rewrap_church_keys,
)
from giving.vault.local import LocalKeyVault, WrappedKeyDoesNotOpen
from giving.vault.rotation import (
    reseal_all,
    reseal_step,
    rotate_index_key,
    rotate_seal_key,
    rotation_status,
)
from giving.vault.sealing import (
    blind_index,
    blind_index_versioned,
    open_sealed,
    payer_key_for,
    seal,
)

__all__ = [
    "LocalKeyVault",
    "NoDataKey",
    "Reindexer",
    "Resealer",
    "SealedValueDoesNotOpen",
    "WrappedKeyDoesNotOpen",
    "audit_key",
    "blind_index",
    "blind_index_versioned",
    "ensure_church_keys",
    "first_church_keys",
    "open_sealed",
    "payer_key_for",
    "reseal_all",
    "reseal_step",
    "rewrap_church_keys",
    "rotate_index_key",
    "rotate_seal_key",
    "rotation_status",
    "seal",
]
