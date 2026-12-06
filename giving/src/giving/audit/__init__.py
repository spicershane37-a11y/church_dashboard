# SPDX-License-Identifier: AGPL-3.0-or-later
"""The hash-chained, append-only record of who did what, per church (P10; S14, S15).

``audit``         the writer every package calls (``contracts.audit.AuditFunction``), built
                  with ``giving.vault.seal``
``AuditWriter``   the same class, with the sealing function given (``AuditWriter(seal=...)``)
``verify_chain``  recompute a church's chain (``verify_rows`` for rows in hand); also lists
                  entries dated away from when the database recorded them
``chain_head``    the latest entry, for every officer email and the weekly digest (P11)
``seal_entry``    the keyed MAC of one entry (fix A item 7); ``verify_chain(vault=...)`` checks them
``export_lines``  the church's download; ``verify_export`` checks one
``read_rows``     entries for the log screen; ``entry_for`` redacts one for its viewer

Who may read or download the log is decided by ``authz.decide``; the guarded flows are in
``authz.guard`` (this package depends only on the contracts).
"""

from giving.audit.actions import ACTION_DATA_KEYS
from giving.audit.export import export_lines, verify_export
from giving.audit.log import DENIED_SUBJECT, AuditEntry, AuditRow, entry_for, iter_rows, read_rows
from giving.audit.macs import EntrySealer, MacChecker, seal_entry, sealing_database_entries
from giving.audit.verify import (
    TIME_ALLOWANCE,
    ChainHead,
    Problem,
    Verification,
    chain_head,
    last_digest_head,
    verify_chain,
    verify_rows,
)
from giving.audit.writer import AuditChainError, AuditWriter, audit

__all__ = [
    "ACTION_DATA_KEYS",
    "DENIED_SUBJECT",
    "TIME_ALLOWANCE",
    "AuditChainError",
    "AuditEntry",
    "AuditRow",
    "AuditWriter",
    "ChainHead",
    "EntrySealer",
    "MacChecker",
    "Problem",
    "Verification",
    "audit",
    "chain_head",
    "entry_for",
    "export_lines",
    "iter_rows",
    "last_digest_head",
    "read_rows",
    "seal_entry",
    "sealing_database_entries",
    "verify_chain",
    "verify_export",
    "verify_rows",
]
