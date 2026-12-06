# SPDX-License-Identifier: AGPL-3.0-or-later
"""The single decision point for who may see what (P10; decision D17, S4, PLAN part 5).

``decide``          the decision itself (``contracts.authz.DecideFunction``), pure; the only
                    caller of ``mint_decision`` (decision 14)
``Guard``           decide, log, act: ``require`` for changes (entry in the caller's
                    transaction), and the reads that show something, whose entry is committed
                    first (decision 15): ``look_up_giver``, ``view_audit_log``,
                    ``export_audit_log``; every refusal is logged too
``with_reason``     attach the reason a steward gives
``Totals``          ``contracts.authz.TotalsApi``: published snapshots of one breakdown
``Deposits``        ``contracts.authz.DepositsApi``: deposits by fund; lines for the steward
``Roles``           ``contracts.authz.RolesApi``: roles through the database functions
``check_policy_change``  a second officer for widening who sees names or grants roles

Wiring (I1)::

    guard = Guard(pool=pool, audit=audit, vault=vault, givers=givers)
    totals = Totals(pool=pool, ledger=ledger, audit=audit, vault=vault)
    deposits = Deposits(pool=pool, reconcile=reconciler, audit=audit, vault=vault)
    roles = Roles(audit=audit, vault=vault, enqueue_email=enqueue_email)
"""

from giving.authz.decide import (
    IDENTITY_ACTIONS,
    KINDS_BY_ACTION,
    REDACTED_FOR_OTHERS,
    SHOWN_BY_ACTION,
    decide,
    effective_roles,
    roles_holding,
)
from giving.authz.deposits import Deposits
from giving.authz.guard import Guard, raise_for, with_reason
from giving.authz.policy import (
    SENSITIVE_ACTIONS,
    PolicyChange,
    check_policy_change,
    describe_policy_change,
)
from giving.authz.roles import Roles
from giving.authz.totals import Totals

__all__ = [
    "IDENTITY_ACTIONS",
    "KINDS_BY_ACTION",
    "REDACTED_FOR_OTHERS",
    "SENSITIVE_ACTIONS",
    "SHOWN_BY_ACTION",
    "Deposits",
    "Guard",
    "PolicyChange",
    "Roles",
    "Totals",
    "check_policy_change",
    "decide",
    "describe_policy_change",
    "effective_roles",
    "raise_for",
    "roles_holding",
    "with_reason",
]
