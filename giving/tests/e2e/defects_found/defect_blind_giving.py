# SPDX-License-Identifier: AGPL-3.0-or-later
"""DEFECTS (blind giving): an officer or bookkeeper can learn one giver's gift amount.

Not collected (``defect_*.py``). Run: ``.venv/bin/pytest -q
tests/e2e/defects_found/defect_blind_giving.py``. Each test FAILS on the current code.

* **I2-D1 (HIGH)**: a lone gift isolated by sums and differences of figures shown on two
  different screens. Day 1: givers 1-3 give (one payout; the deposit's fund row is shown:
  three givers). Day 2: giver 4 gives alone (that deposit is total only). Day 3: givers 5-7
  give (a fund row shown) and the daily job publishes a totals snapshot (three new givers).
  Then ``year total - day 1 deposit's fund row - day 3 deposit's fund row`` is exactly giver
  4's gift. Each screen passes its own rule; together they do not (the totals proof and the
  deposits proof each cover their own family only: ``authz/totals.py`` "What this does not
  cover", ``authz/deposits.py``, join note item 5 point 4, which said the difference would be
  blurred "but not reliably"; here it is exact). Owner: ``authz`` (P10) with the lead.
* **I2-D2 (MEDIUM)**: a giver who pays twice (two tabs) among three: the deposit page shows
  "Not yet explained $313.37", the duplicate payment's amount, to the officer and the
  bookkeeper (decision 13: individual lines are for the steward only). Owner: ``authz``
  (``Deposits.view_deposit``) with ``reconcile``.
* **I2-D3 (MEDIUM, already flagged by the join note item 5 "Also not covered")**: a refunded
  gift in a deposit of three givers: "Refunds and corrections -$313.37" is the refund's
  amount, which is the giver's whole gift. Owner: ``authz`` (``Deposits.view_deposit``),
  for the lead to decide.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from giving.contracts.fake_provider import ChargeScript, Scenario
from tests.fixtures.real_stack import RealStack
from tests.separation.test_blindness_walk import SENTINELS, Gift, leaks, oracle, seed

pytestmark = pytest.mark.db


@pytest.mark.parametrize("third_fund", ["General Fund", "Building Fund"])
def test_i2_d1_a_lone_gift_between_two_groups_of_three_is_not_computable(
    real_stack: RealStack, caplog: pytest.LogCaptureFixture, third_fund: str
) -> None:
    first = [Gift(1, SENTINELS[0]), Gift(2, SENTINELS[1]), Gift(3, SENTINELS[2])]
    third = [Gift(n, SENTINELS[n - 1], fund=third_fund) for n in (5, 6, 7)]
    seeded = seed(real_stack, [first, [Gift(4, SENTINELS[3])], third], caplog)
    # Fails with: [("giver 4's gift", (-72662, -81985, 171968))]
    assert oracle(seeded) == []


def test_i2_d2_a_duplicate_payment_amount_is_not_shown_to_officers(
    real_stack: RealStack, caplog: pytest.LogCaptureFixture
) -> None:
    gifts = [Gift(1, SENTINELS[0], twice=True), Gift(2, SENTINELS[1]), Gift(3, SENTINELS[2])]
    seeded = seed(real_stack, [gifts], caplog)
    found = leaks(seeded)
    # Fails with: officer GET /c/<slug>/church/deposits/<id>: 31337 (and the bookkeeper)
    assert found == [], "\n".join(found)
    assert oracle(seeded) == []


def test_i2_d3_a_refund_amount_is_not_shown_to_officers(
    real_stack: RealStack, caplog: pytest.LogCaptureFixture
) -> None:
    refunded = ChargeScript(scenario=Scenario.SUCCEEDS_THEN_REFUNDED, delay=timedelta(hours=1))
    gifts = [Gift(1, SENTINELS[0], script=refunded), Gift(2, SENTINELS[1]),
             Gift(3, SENTINELS[2])]  # fmt: skip
    seeded = seed(real_stack, [gifts], caplog)
    found = leaks(seeded)
    # Fails with: officer GET /c/<slug>/church/deposits/<id>: 31337 (and the bookkeeper)
    assert found == [], "\n".join(found)
