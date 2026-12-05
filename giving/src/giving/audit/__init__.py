# SPDX-License-Identifier: AGPL-3.0-or-later
"""The hash-chained, append-only record of who did what, per church (P10; S14, S15).

``audit``         the writer every package calls (``contracts.audit.AuditFunction``)
``AuditWriter``   the same, with the sealing function given explicitly
``verify_chain``  recompute a church's chain (``verify_rows`` for rows in hand)
``chain_head``    the latest entry, for the officers' monthly summary
``export_lines``  the church's download; ``verify_export`` checks one
``read_rows``     entries for the log screen; ``entry_for`` redacts one for its viewer

Who may read or download the log is decided by ``authz.decide``; the guarded flows are in
``authz.guard`` (this package depends only on the contracts).
"""

from giving.audit.actions import ACTION_DATA_KEYS
from giving.audit.export import export_lines, verify_export
from giving.audit.log import AuditEntry, AuditRow, entry_for, iter_rows, read_rows
from giving.audit.verify import (
    ChainHead,
    Problem,
    Verification,
    chain_head,
    verify_chain,
    verify_rows,
)
from giving.audit.writer import AuditChainError, AuditWriter, audit

__all__ = [
    "ACTION_DATA_KEYS",
    "AuditChainError",
    "AuditEntry",
    "AuditRow",
    "AuditWriter",
    "ChainHead",
    "Problem",
    "Verification",
    "audit",
    "chain_head",
    "entry_for",
    "export_lines",
    "iter_rows",
    "read_rows",
    "verify_chain",
    "verify_export",
    "verify_rows",
]
