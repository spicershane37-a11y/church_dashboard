# SPDX-License-Identifier: AGPL-3.0-or-later
"""R3 finding F4 (HIGH): an unmatched payment (a giver paid twice) can never be decided.
``LedgerApi.resolve_unmatched_payment`` exists but no screen and no command calls it. The
deposit holding the payment stays ``mismatch`` for ever, even after the officer refunds it in
the processor's dashboard as the runbook says; the daily self-check fails every day (set
aside after five), and the month can never be signed off (T8's trigger).

Run by hand: ``pytest tests/hardening_r3/defect_unmatched_dead_end.py``."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from giving.contracts.provider import MethodKind
from giving.web.app import route_table
from tests.web.support import Site

pytestmark = pytest.mark.db

SRC = Path(__file__).resolve().parents[2] / "src" / "giving"


def test_some_screen_or_command_decides_an_unmatched_payment() -> None:
    callers = [
        p for p in (*SRC.glob("web/**/*.py"), *SRC.glob("ops/*.py"))
        if "resolve_unmatched_payment" in p.read_text(encoding="utf-8")
    ]  # fmt: skip
    assert callers, "nothing in the web layer or the command line resolves an unmatched payment"


def test_a_double_payment_leaves_a_way_to_close_it(site: Site) -> None:
    answer = site.give(n=3)
    ref = re.search(r"(cs_[A-Za-z0-9_]+)", answer.headers["location"]).group(1)  # type: ignore[union-attr]
    site.fake().complete_checkout(ref, method_kind=MethodKind.CARD, pay_twice=True)
    ((gift_id,),) = site.rows("select id::text from gifts where checkout_ref = %s", ref)
    site.client.get(f"{site.base}/give/return/{gift_id}?session_id={ref}")
    for event in site.fake().take_events():
        site.client.post(
            f"/hooks/{site.church.tenant_id}/{site.church.account_id}",
            content=event.body, headers=event.headers,
        )  # fmt: skip
    assert site.rows("select status from unmatched_payments") == [("open",)]
    paths = [path for _, path in route_table(site.app)]
    assert any("unmatched" in p or "double" in p for p in paths), (
        "an open unmatched payment has no screen to decide it",
        paths,
    )
