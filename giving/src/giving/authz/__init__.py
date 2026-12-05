# SPDX-License-Identifier: AGPL-3.0-or-later
"""The single decision point for who may see what (P10; decision D17, S4, PLAN part 5).

``decide``          the decision itself (``contracts.authz.DecideFunction``), pure
``protect_totals``  small-group hiding that subtraction cannot undo
``Roles``           ``contracts.authz.RolesApi``: the only writer of ``user_roles``
"""

from giving.authz.decide import (
    REDACTED_FOR_OTHERS,
    SHOWN_BY_ACTION,
    decide,
    effective_roles,
    roles_holding,
)
from giving.authz.roles import Roles
from giving.authz.totals import Hidden, ProtectedTotals, TotalsNode, protect_totals

__all__ = [
    "REDACTED_FOR_OTHERS",
    "SHOWN_BY_ACTION",
    "Hidden",
    "ProtectedTotals",
    "Roles",
    "TotalsNode",
    "decide",
    "effective_roles",
    "protect_totals",
    "roles_holding",
]
