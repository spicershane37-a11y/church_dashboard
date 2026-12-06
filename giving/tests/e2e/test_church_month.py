# SPDX-License-Identifier: AGPL-3.0-or-later
"""A church's month, end to end (I2 item 3): gifts through the month by card and by bank, a
repeating gift, the processor holding money back, payouts pulled by the job, the deposits
screen, a line the books cannot explain and its acknowledgement, the totals published, the
month signed off, the audit chain verified, and **the church's seal key and index key rotated
in the middle of the month** with everything still readable afterwards: givers and officers
sign in, the steward's look-up opens a name, statements and emails open, the processor key
and webhook secret still work, and the acknowledgement's sealed note was resealed.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

import pytest

from giving.contracts.authz import Role
from giving.contracts.provider import MethodKind
from giving.ops.jobs import JOBS
from tests.e2e.support import World, make_world
from tests.e2e.test_log_leak import cli_run
from tests.fixtures.factories import giver_email, giver_name
from tests.fixtures.real_stack import RealStack

pytestmark = pytest.mark.db

APPEND_ONLY = frozenset(
    {
        "authorizations.text_sealed",
        "audit_log.reason_sealed",
        "statements.content_sealed",
        "outbox_emails.recipient_sealed",
    }
)


def day(world: World) -> None:
    """One day of the runner for this church: every job once, every event delivered."""
    world.fake().advance()
    world.deliver()
    for job in JOBS:
        world.runner.run(job.name, only=world.tenant_id)
    world.deliver()


def give(
    world: World, n: int, amount: str, kind: MethodKind = MethodKind.CARD, **more: str
) -> None:
    ref = world.start(n, amount=amount, method=kind.value, **more)
    world.pay(ref, kind)
    world.come_back(world.gift_of(ref), ref)


@pytest.mark.long
def test_a_churchs_month_from_gifts_to_sign_off_with_keys_rotated_midway(
    real_stack: RealStack,
) -> None:
    real_stack.clock.set(datetime(2027, 3, 1, 17, tzinfo=UTC))
    world = make_world(real_stack)
    site = world.site
    slug = site.church.slug
    # Week 1: five givers, card and bank, one repeating.
    give(world, 1, "25.00")
    give(world, 2, "40.00", MethodKind.BANK)
    give(world, 3, "15.50", cover_fee="yes")
    give(world, 4, "60.00", frequency="monthly")
    give(world, 5, "33.00")
    for _ in range(7):
        day(world)
        world.later(timedelta(days=1))
    world.fake().add_payout()
    # Mid-month: the keys are rotated by the operator's commands.
    out = cli_run(world, "rotate-key", slug)
    # Only the append-only columns no resealer may rewrite keep old keys (vault-givers.md 3.2:
    # the old key stays to open them); everything else is resealed.
    left = set(re.findall(r"left under an older key: (\S+):", out))
    assert left <= APPEND_ONLY, out
    assert "seal key version: 2" in out, out
    out = cli_run(world, "rotate-index-key", slug)
    assert "index key version: 2" in out, out
    # Week 2 to the end of the month: more gifts, the processor holds money back.
    give(world, 6, "12.00")
    give(world, 1, "25.00")  # a giver from before the rotation, found by the new index
    world.fake().add_reserve(-1000)
    for _ in range(10):
        day(world)
        world.later(timedelta(days=1))
    world.fake().add_payout()
    for _ in range(16):
        day(world)
        world.later(timedelta(days=1))
    world.fake().add_payout()
    for _ in range(4):  # into April: the month has ended and settled; payouts pulled again
        day(world)
        world.later(timedelta(days=1))
    givers = world.rows("select count(distinct giver_id) from gifts where status = 'succeeded'")
    assert givers == [(6,)]
    world.assert_money_agrees()

    # The officer: deposits, the reserve line explained, totals, the sign-off.
    site.sign_in_officer()
    site.step_up()
    deposits = site.client.get(f"{site.base}/church/deposits")
    assert deposits.status_code == 200
    payouts = re.findall(r"/church/deposits/([0-9a-f-]{36})", deposits.text)
    assert len(payouts) == 3
    for payout in payouts:
        assert site.client.get(f"{site.base}/church/deposits/{payout}").status_code == 200
    explain = site.client.get(f"{site.base}/church/explain")
    lines = re.findall(r"/church/explain/line/([0-9a-f-]{36})", explain.text)
    assert len(lines) == 1, explain.text
    assert "-$10.00" in explain.text
    early = site.post(f"{site.base}/church/sign-off", {"month": "2027-03"})
    assert early.status_code == 409  # the line is not explained yet
    site.step_up()
    answer = {"code": "processor_reserve", "note": "Held back by the processor"}
    done = site.post(f"{site.base}/church/explain/line/{lines[0]}", answer)
    assert done.status_code == 303, done.text
    assert "Nothing to explain" in site.client.get(f"{site.base}/church/explain").text
    signed = site.post(f"{site.base}/church/sign-off", {"month": "2027-03"})
    assert signed.status_code == 303, signed.text
    assert site.audited("sign_off_month")[-1][0] == "done"
    totals = site.client.get(f"{site.base}/church/totals")
    assert "March 2027" in totals.text
    assert re.search(r"\$[0-9,]+\.[0-9]{2}", totals.text)

    # Everything sealed before the rotation still opens.
    world.site.sign_in_giver(1)  # by the new blind index of an address sealed before
    manage = world.site.client.get(f"{site.base}/manage")
    assert "$25.00" in manage.text
    steward = site.person(91, Role.STEWARD)
    steward.fresh_code()
    ((giver,),) = world.rows("select giver_id::text from gifts where amount_cents = 1550 limit 1")
    looked = steward.post(f"{site.base}/church/look-up", {"giver": giver, "reason": "giver_asked"})
    assert giver_name(3) in looked.text
    assert giver_email(3) in looked.text
    assert site.audited("look_up_giver")[-1][0] == "done"
    site.sign_in_officer()  # the officer's authenticator seed, resealed, still gives codes
    give(world, 7, "19.00")  # the processor key, resealed, still takes a gift
    assert set(world.deliver()) <= {200}  # the webhook secret, resealed, still verifies
    world.jobs("outbox")
    sent = world.stack.sent.getvalue()
    assert sent.count("----- outbox email") > 10
    assert world.rows("select count(*) from outbox_emails where status = 'failed'") == [(0,)]
    # The record of who did what is whole, by the job and by the command line.
    world.jobs("audit_chain")
    out = cli_run(world, "verify-audit", slug)
    assert "broken" not in out.lower(), out
    world.assert_money_agrees()
