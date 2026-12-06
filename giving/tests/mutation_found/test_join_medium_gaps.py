# SPDX-License-Identifier: AGPL-3.0-or-later
"""The R1 mutation review's MEDIUM gaps left open, closed at the join of fixes A and B
(``R1-mutation.md``, ``join-A-B.md``). Each test passes on the real code and failed on its
mutant in a scratch copy; the mutant is named beside it (R1's ids; line numbers are R1's,
the code has moved since)."""

from __future__ import annotations

import re
from datetime import timedelta

import pytest

from giving.authz.deposits import read_entries, read_payouts
from giving.contracts.fake_provider import ChargeScript, Scenario
from giving.contracts.provider import CardBrand, Funding
from tests.fixtures.factories import church_profile
from tests.web.support import Site
from tests.web.test_manage_pages import monthly_gift
from tests.web.test_screens_settle import _ask, _due, _officer, _payment, _state

pytestmark = pytest.mark.db


def test_a_payment_a_person_settles_is_dated_by_the_processors_time_of_taking_it(
    site: Site,
) -> None:
    # mutants scheduler/settle.py:404 "succeeded_at or created_at" -> "and" (1537, MEDIUM),
    # :399 / :407 the card's funding and brand on a settled gift (1535, 1539)
    attempt = _due(
        site,
        ChargeScript(Scenario.TIMEOUT_AFTER_CHARGE, funding=Funding.CREDIT,
                     card_brand=CardBrand.AMEX),
    )  # fmt: skip
    payment = _payment(site, attempt)
    payment.created_at = payment.succeeded_at - timedelta(hours=3)  # made, then taken later
    _officer(site)
    _ask(site, attempt)
    assert _state(site, attempt) == ("succeeded", "succeeded")
    ((succeeded_at, funding, brand),) = site.rows(
        "select g.succeeded_at, g.funding, g.card_brand from gifts g"
        " join gift_attempts a on a.gift_id = g.id where a.id = %s",
        attempt,
    )
    assert succeeded_at == payment.succeeded_at
    assert succeeded_at != payment.created_at
    assert (funding, brand) == ("credit", "amex")


def test_a_changed_permission_names_the_churchs_phone(site: Site) -> None:
    # mutant checkout/service.py:1350 "profile.phone or 'the church office'" -> "and"
    # (2182, MEDIUM): the permission is the legal text (D27) and must give the real number.
    schedule_id = monthly_gift(site)
    site.sign_in_giver()
    form = site.client.get(f"{site.base}/manage/schedules/{schedule_id}/change")
    method = re.search(r'<option value="([0-9a-f-]+)"', form.text)
    assert method is not None
    values = {"amount": "60.00", "method": method.group(1), "cover_fee": "", "day": ""}
    review = site.post(f"{site.base}/manage/schedules/{schedule_id}/change/review", values)
    phone = church_profile(int(site.church.slug.rsplit("-", 1)[1])).phone
    assert phone
    assert phone in review.text
    assert "the church office" not in review.text


def test_the_planner_reads_only_deposits_not_yet_decided(site: Site) -> None:
    # SQL mutant authz/deposits.py:375 drop the "not yet decided" filter of the lines (100067,
    # MEDIUM). The plan itself comes out the same (a decided deposit is never ready again), so
    # the function's own promise is what is tested: decided deposits are read apart.
    for n in (1, 2, 3):
        site.paid_gift(n)
    payout = site.payout()
    site.publish_totals()
    assert site.rows("select split from deposit_splits where payout_id = %s", payout) == [
        ("shown",)
    ]
    with site.tx() as conn:
        entries, owners = read_entries(conn, "America/New_York")
        assert [str(p.payout_id) for p in read_payouts(conn, entries, owners)] == []
