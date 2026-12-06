# SPDX-License-Identifier: AGPL-3.0-or-later
"""R1 mutation review, audit (docs/build-notes/hardening/R1-mutation.md).

The audit writer refuses a time without a zone before the database reads it in the
server's zone. No test gave it one, so deleting the check went unnoticed."""

from __future__ import annotations

from datetime import datetime

import pytest

from giving.audit.writer import _check
from giving.contracts.audit import SubjectRef
from giving.core.errors import InvalidInput
from giving.core.ids import TenantId, new_uuid
from tests.integration.test_tenancy_admin import officer


def test_an_audit_entry_with_a_naive_time_is_refused() -> None:
    # mutant audit/writer.py:82 (format_instant deleted)
    tenant = TenantId(new_uuid())
    subject = SubjectRef("settings", str(tenant))
    naive = datetime(2026, 12, 1, 12, 0)  # noqa: DTZ001 - no zone on purpose
    with pytest.raises(InvalidInput):
        _check(officer(tenant), "settings.update", subject, {"changed": []}, naive)
