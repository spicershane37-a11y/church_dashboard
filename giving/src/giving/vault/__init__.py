# SPDX-License-Identifier: AGPL-3.0-or-later
"""Key vault, sealing, blind indexes and key rotation (P02).

* ``LocalKeyVault`` (``vault.local``): the ``KeyVault`` for development and tests.
* ``seal``, ``open_sealed``, ``blind_index`` (``vault.sealing``): the contract functions.
* ``ensure_church_keys`` (``vault.keys``): a new church's first data keys.
* ``rotate_seal_key``, ``reseal_all``, ``rotate_index_key``, ``rotation_status``
  (``vault.rotation``): key rotation, resumable.

The only writer of ``tenant_keys``. Calls nothing outside ``contracts``, ``core`` and ``db``.
"""

from giving.vault.crypto import SealedValueDoesNotOpen
from giving.vault.keys import NoDataKey, ensure_church_keys
from giving.vault.local import LocalKeyVault, WrappedKeyDoesNotOpen
from giving.vault.rotation import (
    Reindexer,
    Resealer,
    reseal_all,
    reseal_step,
    rotate_index_key,
    rotate_seal_key,
    rotation_status,
)
from giving.vault.sealing import blind_index, blind_index_versioned, open_sealed, seal

__all__ = [
    "LocalKeyVault",
    "NoDataKey",
    "Reindexer",
    "Resealer",
    "SealedValueDoesNotOpen",
    "WrappedKeyDoesNotOpen",
    "blind_index",
    "blind_index_versioned",
    "ensure_church_keys",
    "open_sealed",
    "reseal_all",
    "reseal_step",
    "rotate_index_key",
    "rotate_seal_key",
    "rotation_status",
    "seal",
]
