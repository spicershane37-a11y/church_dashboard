# SPDX-License-Identifier: AGPL-3.0-or-later
"""CONFIRM-3 Y7 (MEDIUM): the program's database login (``giving_app``), no master keys, silences
the integrity alert of a row before it damages it.

``integrity.events.hostile`` alerts only when its insert of ``(church, ref)`` into
``integrity_events`` is new (``on conflict do nothing``); it never looks at the row already
there. ``giving_app`` may insert into ``integrity_events`` and the ref is predictable
(``<table>.<row id>``). Here the contact row: giving_app records it first, then damages its MAC
(it may update ``contact_mac``). The program then rightly stops writing to the contact address
and refuses every proposed change (403 on the screen), but no officer and no contact address
is ever told why; the only sign is the operator's failing ``integrity`` job (and, after five
days, ``item_set_aside``). The reviewer's ``defect_db_login.py``, collected now that it is
fixed (``integrity.events``: an earlier row silences nothing unless the program wrote it)."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from giving.ops.jobs import StepFailed, check_integrity
from tests.hardening_integrity.conftest import integrity_alerts
from tests.web.support import Site, services_of

pytestmark = pytest.mark.db


def test_y7_a_row_recorded_beforehand_is_still_alerted(site: Site) -> None:
    tenant = site.church.tenant_id
    with site.tx() as conn:  # giving_app, this church
        conn.execute(
            "insert into integrity_events (tenant_id, id, ref, purpose, seen_at, row_mac)"
            " values (%s, %s, %s, 'contact', db_now(), null)",
            (tenant, uuid.uuid4(), f"tenant_settings.{tenant}"),
        )
        conn.execute(
            "update tenant_settings set contact_mac = %s where tenant_id = %s",
            (b"\x02" + b"\x00" * 36, tenant),
        )
    failed: Any = None
    try:
        check_integrity(services_of(site.stack), tenant, site.now())
    except StepFailed as exc:
        failed = exc
    assert failed is not None  # the sweep finds it ...
    assert integrity_alerts(site) > 0, "... but nobody at the church is told"
