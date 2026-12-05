# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every action the audit log accepts, and the ``data`` keys each may carry.

Since the fix phase (decision 39) the one list is ``contracts.audit.AUDIT_ACTIONS``; this
module only reshapes it for the writer. A package that needs a new action or key adds it
there, in a shared change, never here.

Two kinds of action:

* every action ``authz.decide`` audits (``contracts.authz.AUDITED``), under its own value,
  written by ``authz.guard.require`` once ``decide`` has allowed it;
* events that are not a person asking ``decide`` for something (granting a role, opening a
  processor key, a church's settings screen, the operator's access, ...).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from giving.contracts.audit import AUDIT_ACTIONS
from giving.contracts.authz import AUDITED, Action

ACTION_DATA_KEYS: Final[Mapping[str, frozenset[str]]] = {
    name: spec.keys for name, spec in AUDIT_ACTIONS.items()
}
"""Action name -> the ``data`` keys it may carry. Nothing else is accepted."""

DECIDED_ACTION_KEYS: Final[Mapping[Action, frozenset[str]]] = {
    action: ACTION_DATA_KEYS[action.value] for action in AUDITED
}
"""The decided actions' keys (a test checks every action in ``AUDITED`` is registered)."""
