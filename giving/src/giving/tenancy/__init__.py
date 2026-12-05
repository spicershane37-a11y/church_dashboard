# SPDX-License-Identifier: AGPL-3.0-or-later
"""Churches, settings, policy, limits and the off switches (P01).

``Tenancy`` implements ``contracts.tenancy.TenancyApi``: every other package reads settings
and calls ``require_giving_enabled`` through it. ``ChurchAdmin`` is the settings screen's
caller of ``Tenancy``'s writers, behind ``authz.decide`` and the audit log. ``rules`` holds
the pure checks; ``repository`` holds every SQL statement.
"""

from giving.tenancy.admin import (
    SWITCH_OFF_WORDING,
    ChurchAdmin,
    ProcessorAdded,
    ProcessorConnected,
)
from giving.tenancy.rules import CHURCH_STATUS_MOVES, BlockReason
from giving.tenancy.service import Tenancy

__all__ = [
    "CHURCH_STATUS_MOVES",
    "SWITCH_OFF_WORDING",
    "BlockReason",
    "ChurchAdmin",
    "ProcessorAdded",
    "ProcessorConnected",
    "Tenancy",
]
