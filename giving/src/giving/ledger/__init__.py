# SPDX-License-Identifier: AGPL-3.0-or-later
"""Funds, gifts, attempts, the status machine, events and adjustments (P03).

``Ledger`` implements ``contracts.ledger.LedgerApi``; ``machine`` writes out every gift
move, allowed and refused. Build it once with P02's sealing functions::

    ledger = Ledger(seal=vault.seal, open_sealed=vault.open_sealed)
"""

from giving.ledger.api import Ledger

__all__ = ["Ledger"]
