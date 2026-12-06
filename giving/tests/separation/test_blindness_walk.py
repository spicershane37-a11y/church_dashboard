# SPDX-License-Identifier: AGPL-3.0-or-later
"""The blindness walk (I2 item 5; PLAN blind giving; decisions 12, 13, 15, 19).

Each church is seeded so that every individual gift is a **unique sentinel amount**
(``$313.37``, ``$271.83`` ...). Then the officer, the bookkeeper and the leader each walk
every page and download the app's route table offers them (``blindness.Walk``), and:

* no response body, header, page title or address, no email to the church's people in the
  outbox, and no log line holds a sentinel;
* no sum or difference of up to three dollar figures they were shown, across every page, every
  deposit and every published totals snapshot of the walk, equals a sentinel (the oracle,
  ``blindness.isolating_combinations``), for one, two, three (the threshold) and more givers,
  in one payout or several, one fund or two;
* the steward's logged look-ups are the only way to an individual amount, and every one of
  them is in the church's record of who did what.

What the bank statement shows anyway is not counted as a leak: the amount of a deposit that
holds a single gift is that gift's amount less the processor's fee (join note item 5). The
oracle's targets are the gifts' own amounts (what the giver gave), which no figure may give.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

import pytest

from giving.contracts.authz import Action, Role
from giving.contracts.fake_provider import ChargeScript, EventOrder, Scenario
from giving.contracts.provider import MethodKind
from tests.e2e.support import World, make_world
from tests.fixtures.factories import agreed_policy
from tests.fixtures.real_stack import RealStack
from tests.separation.blindness import (
    Walk,
    classify_posts,
    contains_sentinel,
    isolating_combinations,
    money_figures,
    officer_emails,
)

pytestmark = pytest.mark.db

SENTINELS = (31337, 27183, 14142, 17321, 22361, 26458, 33166, 36056)
NOWHERE = "00000000-0000-4000-8000-00000000abcd"


@dataclass(frozen=True)
class Gift:
    giver: int
    cents: int
    fund: str = "General Fund"
    script: ChargeScript | None = None
    twice: bool = False


@dataclass
class Seeded:
    world: World
    gifts: list[Gift]
    walks: list[Walk]
    emails: list[str]
    logs: list[str]

    @property
    def targets(self) -> dict[int, str]:
        return {g.cents: f"giver {g.giver}'s gift" for g in self.gifts}


def seed(stack: RealStack, groups: list[list[Gift]], caplog: pytest.LogCaptureFixture) -> Seeded:
    """Each group is given on its own day and paid out on its own; the totals job runs every
    day, as the runner would."""
    caplog.set_level(logging.DEBUG)
    stack.clock.set(datetime(2026, 12, 1, 17, tzinfo=UTC))
    world = make_world(stack)
    funds = {"General Fund": str(world.site.fund_id)}
    for group in groups:
        for gift in group:
            if gift.fund not in funds:
                with world.site.tx() as conn:
                    funds[gift.fund] = str(
                        stack.ledger.create_fund(
                            conn, name=gift.fund, description=None, at=world.now()
                        )
                    )
            dollars = f"{gift.cents // 100}.{gift.cents % 100:02d}"
            ref = world.start(gift.giver, amount=dollars, fund=funds[gift.fund])
            world.fake().complete_checkout(
                ref, method_kind=MethodKind.CARD, script=gift.script, pay_twice=gift.twice
            )
            world.come_back(world.gift_of(ref), ref)
            world.deliver(EventOrder.EACH_TWICE)
        world.jobs("totals")
        world.later(timedelta(hours=2))
        world.fake().advance()
        world.deliver()
        world.site.payout()
        world.deliver()
        world.jobs("totals", "self_check", ok=False)
    world.daily()
    world.jobs("outbox")
    gifts = [g for group in groups for g in group]
    walks = walk_everyone(world)
    return Seeded(
        world=world,
        gifts=gifts,
        walks=walks,
        emails=officer_emails(stack.sent.getvalue()),
        logs=[r.getMessage() for r in caplog.records],
    )


def ids_of(world: World) -> dict[str, list[str]]:
    rows = world.rows
    return {
        "slug": [world.site.church.slug],
        "payout": [r[0] for r in rows("select id::text from payouts order by created_at")],
        "giver": [r[0] for r in rows("select id::text from givers order by created_at")],
        "reference": [r[0] for r in rows("select id::text from gifts order by created_at")],
        "statement": [NOWHERE],
        "schedule": [NOWHERE],
        "kind": ["giver"],
        "token": ["A" * 43],
        "person": [NOWHERE],  # hardening fix A: the operator's officer, cancelled by link
        "proof": ["0" * 64],
        "change": [NOWHERE],
        "claim": [NOWHERE],  # R3 F6: a gift given under an address (join of fixes A and B)
        "answer": ["confirm", "not-mine"],
        "mac": ["0" * 64],
    }


def walk_everyone(world: World) -> list[Walk]:
    site = world.site
    classify_posts(site)
    # The church lets the officer, the bookkeeper and the leader download its data (totals
    # level; as two officers would approve it), so the walk reads the export too.
    with site.tx() as conn:
        policy = site.stack.tenancy.get_policy(conn)
        widen = {
            role: policy.widen.get(role, frozenset()) | {Action.EXPORT_CHURCH_DATA}
            for role in (Role.OFFICER, Role.BOOKKEEPER, Role.LEADER)
        }
    agreed_policy(
        site.church.tenant_id,
        replace(policy, widen=widen),
        vault=site.stack.vault,
        at=site.stack.clock.now(),
    )
    site.sign_in_officer()
    site.step_up()
    ids = ids_of(world)
    walks = [Walk(site, "officer", ids).run()]
    for n, role in ((71, Role.BOOKKEEPER), (72, Role.LEADER)):
        person = site.person(n, role)
        person.fresh_code()
        walks.append(Walk(person, role.value, ids).run())
    return walks


def leaks(seeded: Seeded) -> list[str]:
    found = []
    for walk in seeded.walks:
        for seen in walk.seen:
            for gift in seeded.gifts:
                if contains_sentinel(seen.text(), gift.cents):
                    found.append(f"{walk.who} {seen.method} {seen.url}: {gift.cents}")
    for body in seeded.emails:
        found.extend(f"email: {g.cents}" for g in seeded.gifts if contains_sentinel(body, g.cents))
    for line in seeded.logs:
        found.extend(f"log: {g.cents}" for g in seeded.gifts if contains_sentinel(line, g.cents))
    return found


def published(world: World) -> list[str]:
    """Every figure of every totals snapshot ever published: each was on the totals screen
    for as long as it was the latest, so an officer who looked every day saw them all."""
    from giving.web.money import money

    rows = world.rows(
        "select c.net_cents from totals_snapshot_cells c where not c.hidden"
        " and c.net_cents is not null"
    )
    return [money(int(r[0])) for r in rows]


def oracle(seeded: Seeded) -> list[tuple[str, tuple[int, ...]]]:
    texts = [t for walk in seeded.walks for t in walk.texts()] + seeded.emails
    texts += published(seeded.world)
    figures = [f for f in money_figures(texts) if f != 0]
    return isolating_combinations(figures, seeded.targets)


def walked_enough(seeded: Seeded) -> None:
    """The walk saw real pages (not a walk of refusals)."""
    officer = seeded.walks[0]
    statuses = {s.url.split("/c/", 1)[-1]: s.status for s in officer.seen}
    assert any(s.status == 200 and "/church/deposits/" in s.url for s in officer.seen)
    assert any(s.status == 200 and s.url.endswith("/church/totals") for s in officer.seen)
    for walk in seeded.walks:  # each downloaded the church's data and it was read
        assert any(
            s.status == 200
            and s.method == "POST"
            and s.url.endswith("/church/export")
            and "--- totals.csv" in s.body
            for s in walk.seen
        ), walk.who
    assert len(statuses) > 20


# --- The cases ---------------------------------------------------------------------------


@pytest.mark.parametrize("givers", [1, 2, 3, 5])
def test_givers_in_one_payout_one_fund(
    real_stack: RealStack, caplog: pytest.LogCaptureFixture, givers: int
) -> None:
    gifts = [Gift(n + 1, SENTINELS[n]) for n in range(givers)]
    seeded = seed(real_stack, [gifts], caplog)
    walked_enough(seeded)
    found = leaks(seeded)
    assert found == [], "\n".join(found)
    assert oracle(seeded) == []


def test_three_givers_and_one_more_in_a_second_fund(
    real_stack: RealStack, caplog: pytest.LogCaptureFixture
) -> None:
    gifts = [Gift(1, SENTINELS[0]), Gift(2, SENTINELS[1]), Gift(3, SENTINELS[2]),
             Gift(4, SENTINELS[3], fund="Building Fund")]  # fmt: skip
    seeded = seed(real_stack, [gifts], caplog)
    walked_enough(seeded)
    found = leaks(seeded)
    assert found == [], "\n".join(found)
    assert oracle(seeded) == []


def test_three_givers_in_one_payout_and_a_fourth_in_the_next_day(
    real_stack: RealStack, caplog: pytest.LogCaptureFixture
) -> None:
    """Totals count the month (four givers); the first deposit shows its fund row (three);
    the second holds one gift (total only)."""
    first = [Gift(1, SENTINELS[0]), Gift(2, SENTINELS[1]), Gift(3, SENTINELS[2])]
    seeded = seed(real_stack, [first, [Gift(4, SENTINELS[3])]], caplog)
    walked_enough(seeded)
    found = leaks(seeded)
    assert found == [], "\n".join(found)
    assert oracle(seeded) == []


def test_a_lone_gift_between_two_groups_of_three_is_not_on_any_page(
    real_stack: RealStack, caplog: pytest.LogCaptureFixture
) -> None:
    """The page-by-page half of the I2-D1 case (``test_i2_d1_...`` below is the oracle's
    half): no single page shows giver 4's amount."""
    first = [Gift(1, SENTINELS[0]), Gift(2, SENTINELS[1]), Gift(3, SENTINELS[2])]
    third = [Gift(n, SENTINELS[n - 1]) for n in (5, 6, 7)]
    seeded = seed(real_stack, [first, [Gift(4, SENTINELS[3])], third], caplog)
    walked_enough(seeded)
    found = leaks(seeded)
    assert found == [], "\n".join(found)


# The three defects the end-to-end tester found here (I2-D1, D2, D3), were failing tests in
# tests/e2e/defects_found/defect_blind_giving.py; closed by the deposits hiding rule
# (follow-ups note item 1, 2a) and the totals aligned with deposits (fix-round-2 note, C1).


@pytest.mark.parametrize("third_fund", ["General Fund", "Building Fund"])
def test_i2_d1_a_lone_gift_between_two_groups_of_three_is_not_computable(
    real_stack: RealStack, caplog: pytest.LogCaptureFixture, third_fund: str
) -> None:
    """I2-D1: day 1 givers 1-3, day 2 giver 4 alone, day 3 givers 5-7 (same fund or
    another): no sum or difference of the figures shown on any page, deposit, download or
    published snapshot is giver 4's gift (it was: year total less the two shown fund rows)."""
    first = [Gift(1, SENTINELS[0]), Gift(2, SENTINELS[1]), Gift(3, SENTINELS[2])]
    third = [Gift(n, SENTINELS[n - 1], fund=third_fund) for n in (5, 6, 7)]
    seeded = seed(real_stack, [first, [Gift(4, SENTINELS[3])], third], caplog)
    walked_enough(seeded)
    assert leaks(seeded) == []
    assert oracle(seeded) == []


def test_i2_d2_a_duplicate_payment_amount_is_not_shown_to_officers(
    real_stack: RealStack, caplog: pytest.LogCaptureFixture
) -> None:
    """I2-D2: a giver who paid twice (two tabs) among three: the deposit page showed the
    second payment's amount as "not yet explained"; now only a flag."""
    gifts = [Gift(1, SENTINELS[0], twice=True), Gift(2, SENTINELS[1]), Gift(3, SENTINELS[2])]
    seeded = seed(real_stack, [gifts], caplog)
    found = leaks(seeded)
    assert found == [], "\n".join(found)
    assert oracle(seeded) == []
    officer = seeded.walks[0]
    deposit = [s for s in officer.seen if "/church/deposits/" in s.url and s.status == 200]
    assert any("not explained" in s.body for s in deposit)  # the flag is there


def test_i2_d3_a_refund_amount_is_not_shown_to_officers(
    real_stack: RealStack, caplog: pytest.LogCaptureFixture
) -> None:
    """I2-D3: a refunded gift in a deposit of three givers: "Refunds and corrections" was
    the refund (the giver's whole gift); the correction is now folded or hidden."""
    refunded = ChargeScript(scenario=Scenario.SUCCEEDS_THEN_REFUNDED, delay=timedelta(hours=1))
    gifts = [Gift(1, SENTINELS[0], script=refunded), Gift(2, SENTINELS[1]),
             Gift(3, SENTINELS[2])]  # fmt: skip
    seeded = seed(real_stack, [gifts], caplog)
    found = leaks(seeded)
    assert found == [], "\n".join(found)
    assert oracle(seeded) == []


# --- The steward: the one way to an individual line, and always written down --------------


def test_the_steward_sees_lines_only_with_a_reason_and_every_look_is_recorded(
    real_stack: RealStack, caplog: pytest.LogCaptureFixture
) -> None:
    gifts = [Gift(n + 1, SENTINELS[n]) for n in range(3)]
    seeded = seed(real_stack, [gifts], caplog)
    site = seeded.world.site
    steward = site.person(73, Role.STEWARD)
    steward.fresh_code()
    ids = ids_of(seeded.world)
    before = len([e for e in site.audited("view_deposit_lines") if e[0] == "done"])
    (payout,) = ids["payout"]
    page = steward.post(f"{site.base}/church/deposits/{payout}/lines",
                        {"reason": "fix_failed_gift", "note": ""})  # fmt: skip
    assert page.status_code == 200
    assert all(contains_sentinel(page.text, g.cents) for g in gifts)
    entries = [e for e in site.audited("view_deposit_lines") if e[0] == "done"]
    assert len(entries) == before + 1
    assert entries[-1][0] == "done"
    assert entries[-1][3] == "fix_failed_gift"
    # Without a reason, or without a fresh code, nothing is shown and the refusal is recorded.
    refused = steward.post(f"{site.base}/church/deposits/{payout}/lines", {"reason": ""})
    assert not any(contains_sentinel(refused.text, g.cents) for g in gifts)
    steward.later(timedelta(hours=2))
    stale = steward.post(f"{site.base}/church/deposits/{payout}/lines",
                         {"reason": "fix_failed_gift"})  # fmt: skip
    assert not any(contains_sentinel(stale.text, g.cents) for g in gifts)
    assert len([e for e in site.audited("view_deposit_lines") if e[0] == "done"]) == before + 1
