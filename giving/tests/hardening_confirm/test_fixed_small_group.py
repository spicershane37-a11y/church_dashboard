# SPDX-License-Identifier: AGPL-3.0-or-later
"""CONFIRM N8 (LOW): leaders (and reviewers) see the totals by default
(``contracts.authz``: ``Role.LEADER: {VIEW_TOTALS}``), but the people-counting of the join
(``authz.people``) treats only officers, stewards and bookkeepers as "the church's own".
A leader who gives once under their own address counts as a person in every cell they then
read: with k = 3, a leader and two real givers publish, and the leader, who knows their own
gift, learns the sum of the other two. ``threat-model.md`` T23's residuals name officers only.

Fixed (fix-confirm item 9): every church user's own gifts count as nobody. Was
``defect_small_group.py``."""

from __future__ import annotations

import re

import pytest

from giving.contracts.authz import Role
from giving.contracts.fake_provider import ChargeScript
from giving.contracts.provider import MethodKind
from tests.fixtures.factories import giver_email, giver_name, user_email
from tests.web.support import Site

pytestmark = pytest.mark.db


def _give(site: Site, email: str, card: str, amount: str = "5.00") -> None:
    answer = site.give(1, email=email, name=giver_name(1), amount=amount)
    ref = re.search(r"(cs_[A-Za-z0-9_]+)", answer.headers["location"])
    assert ref is not None, answer.text
    site.fake().complete_checkout(
        ref.group(1), method_kind=MethodKind.CARD, script=ChargeScript(fingerprint=card)
    )
    ((gift_id,),) = site.rows("select id::text from gifts where checkout_ref = %s", ref.group(1))
    assert "Thank you" in site.client.get(f"{site.base}/give/return/{gift_id}").text


def _published(site: Site) -> int:
    ((count,),) = site.rows("select count(*) from totals_snapshots")
    return int(count)


def test_the_control_an_officers_own_gift_with_two_real_givers_is_not_published(
    site: Site,
) -> None:
    """The join's rule for an officer, as a control for the leader below."""
    _give(site, user_email(int(site.church.slug.rsplit("-", 1)[1])), "fp_FAKEofficer")
    _give(site, giver_email(1), "fp_FAKEgrace", amount="77.77")
    _give(site, giver_email(2), "fp_FAKEhank", amount="12.34")
    site.payout()
    site.publish_totals()
    assert _published(site) == 0


def test_a_leaders_own_gift_does_not_count_toward_the_totals_they_read(site: Site) -> None:
    site.person(74, Role.LEADER)
    _give(site, user_email(74), "fp_FAKEleader")  # the leader, under their own address
    _give(site, giver_email(1), "fp_FAKEgrace", amount="77.77")
    _give(site, giver_email(2), "fp_FAKEhank", amount="12.34")
    site.payout()
    site.publish_totals()
    assert _published(site) == 0, (
        "a snapshot was published from the leader and two real givers: the leader, who may read"
        " the totals, subtracts their own gift and learns the other two's sum"
    )
