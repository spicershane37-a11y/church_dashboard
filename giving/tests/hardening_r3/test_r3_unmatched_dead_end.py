# SPDX-License-Identifier: AGPL-3.0-or-later
"""R3 finding F4 (HIGH), fixed by fix round 3 (the steward explains) and hardening fix A
item 4. Was ``defect_unmatched_dead_end.py``.

An unmatched payment (a giver paid twice) could never be decided: the deposit holding it
stayed ``mismatch``, the daily self-check failed every day and the month could never be
signed off. Now, end to end on the real stack, with the processor's own events:

* a screen lists the payments waiting (``/church/unmatched``), and the operator's command
  ``unmatched`` names them, so the action is reached;
* the officer refunds the second payment in the processor's site, as ``give-money-back.md``
  says: when the deposit holding the refund arrives, the program sees the processor's refund
  line of the whole amount and resolves the payment itself (``refund_seen``); the charge and
  the refund line explain each other; the deposit matches, the self-check passes, and the
  month can be signed off. One giver can never block a church's sign-off for good;
* or the steward explains it ("not a gift") and the same follows."""

from __future__ import annotations

import io
import re
from datetime import timedelta
from pathlib import Path

import pytest

from giving.contracts.authz import Role
from giving.contracts.provider import MethodKind
from giving.ops import cli
from giving.vault import LocalKeyVault
from giving.web.app import route_table
from tests.fixtures.real_stack import BASE_URL
from tests.web.support import Site, services_of

pytestmark = pytest.mark.db

SRC = Path(__file__).resolve().parents[2] / "src" / "giving"


def test_some_screen_or_command_decides_an_unmatched_payment() -> None:
    callers = [
        p for p in (*SRC.glob("web/**/*.py"), *SRC.glob("ops/*.py"))
        if "resolve_unmatched_payment" in p.read_text(encoding="utf-8")
    ]  # fmt: skip
    assert callers, "nothing in the web layer or the command line resolves an unmatched payment"


def _paid_twice(site: Site) -> tuple[str, str]:
    """Giver 3 pays one gift in two tabs; every processor event is delivered. Returns the
    gift's payment and the second payment."""
    answer = site.give(n=3)
    ref = re.search(r"(cs_[A-Za-z0-9_]+)", answer.headers["location"]).group(1)  # type: ignore[union-attr]
    site.fake().complete_checkout(ref, method_kind=MethodKind.CARD, pay_twice=True)
    ((gift_id, first),) = site.rows(
        "select id::text, payment_ref from gifts where checkout_ref = %s", ref
    )
    site.client.get(f"{site.base}/give/return/{gift_id}?session_id={ref}")
    _deliver(site)
    assert site.rows("select status from unmatched_payments") == [("open",)]
    ((second,),) = site.rows("select payment_ref from unmatched_payments")
    assert second != first
    return str(first), str(second)


def _deliver(site: Site) -> None:
    for event in site.fake().take_events():
        site.client.post(
            f"/hooks/{site.church.tenant_id}/{site.church.account_id}",
            content=event.body, headers=event.headers,
        )  # fmt: skip


def _month_can_be_signed(site: Site, payout: str) -> None:
    assert site.rows("select reconcile_status from payouts where id = %s", payout) == [("matched",)]
    report = site.stack.reconciler.run_self_check(site.church.tenant_id)
    assert report.ok, report.findings
    ((arrival,),) = site.rows("select arrival_date from payouts where id = %s", payout)
    site.later(timedelta(days=40))
    site.stack.reconciler.pull_payouts(site.church.tenant_id, since=arrival - timedelta(days=5))
    with site.tx() as conn:
        month = arrival.replace(day=1)
        signed = site.stack.reconciler.sign_off_month(
            conn, month, by=site.church.officer, at=site.now()
        )
    assert signed >= 1


def test_a_double_payment_refunded_at_the_processor_settles_by_itself(site: Site) -> None:
    _, second = _paid_twice(site)
    officer = site
    officer.sign_in_officer()
    page = officer.client.get(f"{site.base}/church/unmatched")
    assert page.status_code == 200
    assert "Seen on" in page.text
    paths = [path for _, path in route_table(site.app)]
    assert any("unmatched" in p for p in paths)
    # The operator's command names it too (no amount, no giver), recorded in the church's log.
    out = io.StringIO()
    env = {
        "GIVING_ENVIRONMENT": "test",
        "GIVING_DATABASE_URL": "postgresql://giving_app@127.0.0.1/unused",
        "GIVING_MASTER_KEYS": LocalKeyVault.generate_spec(),
        "GIVING_PUBLIC_BASE_URL": BASE_URL,
    }
    code = cli.main(
        ["unmatched", site.church.slug], env=env, out=out,
        connector=lambda *_: services_of(site.stack),
    )  # fmt: skip
    assert code == cli.EXIT_PROBLEMS
    assert "1 payments waiting for the steward" in out.getvalue()
    assert "@" not in out.getvalue()
    assert [e[0] for e in site.audited("operator.access")][-1] == "done"
    # The officer refunds it in the processor's site; the deposit then holds both lines.
    site.fake()._refund(site.fake()._payments[second])
    _deliver(site)
    payout = site.payout()
    assert site.rows("select status, resolution_code from unmatched_payments") == [
        ("resolved", "refund_seen")
    ]
    assert site.rows("select subject_id from audit_log where action = 'unmatched.refund_seen'") == [
        (second,)
    ]
    _month_can_be_signed(site, payout)


def test_a_double_payment_the_steward_explains_settles_too(site: Site) -> None:
    _paid_twice(site)
    payout = site.payout()
    ((line,),) = site.rows(
        "select l.id::text from payout_lines l join unmatched_payments u"
        " on u.payment_ref = l.payment_ref where l.payout_id = %s and l.category = 'charge'",
        payout,
    )
    assert site.rows("select reconcile_status from payouts where id = %s", payout) == [
        ("mismatch",)
    ]
    steward = site.person(6, Role.STEWARD)
    steward.fresh_code()
    done = steward.post(
        f"{site.base}/church/deposits/{payout}/lines/{line}/explain",
        {"reason": "board_review", "note": "", "resolution": "not_a_gift"},
    )
    assert done.status_code == 303
    _month_can_be_signed(site, payout)
    # A person can never record the program's own resolution.
    assert site.rows("select resolution_code from unmatched_payments") == [("not_a_gift",)]
