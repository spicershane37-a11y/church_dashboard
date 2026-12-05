# SPDX-License-Identifier: AGPL-3.0-or-later
"""Giver records, identity and the email blind index (P02).

* ``Givers`` (``givers.api``): ``contracts.givers.GiversApi``.
* ``GIVER_RESEALERS``, ``GIVER_REINDEXERS`` (``givers.rotation``): this package's part of
  key rotation, for ``giving.vault.rotation``.

The only writer of ``givers`` and ``payment_methods``.
"""

from giving.givers.api import Givers
from giving.givers.rotation import GIVER_REINDEXERS, GIVER_RESEALERS

__all__ = ["GIVER_REINDEXERS", "GIVER_RESEALERS", "Givers"]
