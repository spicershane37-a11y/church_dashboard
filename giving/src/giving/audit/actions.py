# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every action the audit log accepts, and the ``data`` keys each may carry
(``contracts.audit.AuditFunction``: "P10 also keeps a list of the keys each action may use
and refuses others").

The log is append-only and hashed: whatever goes in stays for ever. A fixed list keeps it
to ids, codes, cents, dates and booleans that were thought about, rather than whatever a
caller happened to have to hand. A package that needs a new action, or a new key, adds it
here in the same change (P10 reviews it).

Two kinds of action:

* every action ``authz.decide`` audits (``contracts.authz.AUDITED``), under its own value,
  written by ``authz.guard.require`` once ``decide`` has allowed it;
* events that are not a person asking ``decide`` for something: granting and removing a
  role (P10), opening a processor key (P04, named in ``contracts.provider``), and the
  operator's emergency access (S15, decision D22).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from giving.contracts.authz import Action

_PERIOD = frozenset({"period_start", "period_end", "year", "month"})

DECIDED_ACTION_KEYS: Final[Mapping[Action, frozenset[str]]] = {
    Action.VIEW_TOTALS: _PERIOD | {"fund_id", "shown", "hidden"},
    Action.VIEW_DEPOSITS: _PERIOD | {"payout_id", "provider_account_id"},
    Action.SIGN_OFF_MONTH: frozenset({"month", "signoff_id", "signoffs_so_far"}),
    Action.VIEW_RATE_STATE: frozenset(),
    Action.RECORD_RATE_DECISION: frozenset({"state", "expected_card_pct_bp", "on"}),
    Action.LOOK_UP_GIVER: frozenset({"shown_fields"}),
    Action.RESEND_STATEMENT: frozenset({"statement_id", "year", "version", "delivery"}),
    Action.VIEW_AUDIT_LOG: frozenset({"after_seq", "limit"}),
    Action.EXPORT_AUDIT_LOG: frozenset({"head_seq", "head_hash"}),
    Action.MANAGE_SETTINGS: frozenset({"changed"}),
    Action.MANAGE_FUNDS: frozenset({"fund_id", "change"}),
    Action.MANAGE_USERS: frozenset({"user_id", "change"}),
    Action.MANAGE_PROCESSOR: frozenset({"provider_account_id", "change", "key_version"}),
    Action.OPERATE_SWITCHES: frozenset({"switch", "is_off"}),
    Action.EXPORT_CHURCH_DATA: frozenset({"year", "tables"}),
}

EVENT_KEYS: Final[Mapping[str, frozenset[str]]] = {
    "role.granted": frozenset({"role"}),
    "role.removed": frozenset({"role"}),
    "provider.key_opened": frozenset({"provider_account_id", "key_version", "purpose"}),
    "operator.access": frozenset({"command", "tables"}),
}

ACTION_DATA_KEYS: Final[Mapping[str, frozenset[str]]] = {
    **{action.value: keys for action, keys in DECIDED_ACTION_KEYS.items()},
    **EVENT_KEYS,
}
"""Action name -> the ``data`` keys it may carry. Nothing else is accepted. A test checks
that every action in ``AUDITED`` is listed."""
