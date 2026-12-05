# SPDX-License-Identifier: AGPL-3.0-or-later
"""The single decision point for who may see what (P10; decision D17, S4, PLAN part 5).

``decide``          the decision itself (``contracts.authz.DecideFunction``), pure
``require``         decide, raise on a denial, write the audit entry it asks for
``with_reason``     attach the reason a steward gives; ``look_up_giver`` is the steward's flow
``protect_totals``  small-group hiding that subtraction cannot undo; ``view_totals`` guards it
``Roles``           ``contracts.authz.RolesApi``: the only writer of ``user_roles``
``view_audit_log``, ``export_audit_log``  the log screen and the church's download
"""

# FIX-PHASE(authz-audit): build contracts.authz.TotalsApi (published snapshots, decision 12)
#   and DepositsApi (decision 13); write look-up entries in their own committed transaction
#   before returning a name (decision 15).
from giving.authz.decide import (
    REDACTED_FOR_OTHERS,
    SHOWN_BY_ACTION,
    decide,
    effective_roles,
    roles_holding,
)
from giving.authz.guard import (
    export_audit_log,
    look_up_giver,
    raise_for,
    require,
    view_audit_log,
    view_totals,
    with_reason,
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
    "export_audit_log",
    "look_up_giver",
    "protect_totals",
    "raise_for",
    "require",
    "roles_holding",
    "view_audit_log",
    "view_totals",
    "with_reason",
]
