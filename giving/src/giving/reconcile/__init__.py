# SPDX-License-Identifier: AGPL-3.0-or-later
"""Deposits and checks (P08): payouts matched to the cent, month sign-off, the continuous
self-check and the nonprofit rate check (BUILD.md P08; PLAN parts 3 and 6.5;
ENGINEERING-STANDARDS M7).

``Reconciler`` implements ``contracts.reconcile.ReconcileApi``. The rules live in pure
modules (``matching``, ``rate``) so they can be tested over all inputs; ``repository`` holds
every SQL statement; ``selfcheck`` the ledger's checks of itself.

P08 is the only writer of ``payouts``, ``payout_lines``, ``month_signoffs`` and
``rate_check``.
"""

from giving.reconcile.service import MonthSignoffStatus, Reconciler

__all__ = ["MonthSignoffStatus", "Reconciler"]
