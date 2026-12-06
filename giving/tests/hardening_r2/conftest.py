# SPDX-License-Identifier: AGPL-3.0-or-later
"""Hardening review R2: reuse the operations fixtures (a database of their own)."""

from tests.ops.conftest import ops
from tests.web.conftest import site

__all__ = ["ops", "site"]
