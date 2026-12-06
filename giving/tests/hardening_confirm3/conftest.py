# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fixtures for the third confirming review (``docs/build-notes/hardening/CONFIRM-3.md``).

The same fixtures as the first two confirming reviews (``tests/hardening_confirm/conftest.py``).
Files named ``defect_*.py`` show a real defect and are **not collected** (run one by hand:
``pytest tests/hardening_confirm3/defect_x.py``); each fails while its defect stands.
``rerun_c2_*.py`` are CONFIRM-2's original ``defect_*`` files, byte for byte, run again by hand
(they are not collected either: the builder's ``test_fixed_*`` copies are). ``test_*.py`` hold
attacks of this review that were tried and held."""

from __future__ import annotations

from tests.hardening_confirm.conftest import officer, ops, site, superuser
from tests.hardening_confirm2.conftest import queued_for, sent_to

__all__ = ["officer", "ops", "queued_for", "sent_to", "site", "superuser"]
