# SPDX-License-Identifier: AGPL-3.0-or-later
"""The small-group rule counts people, not addresses (R3 F5; ``authz.people``), on the real
stack: the give page, the processor's page (``FakeProvider``, which reports the card's
fingerprint as Stripe does), payouts, the totals job and the deposit decisions.

R3's case: an officer gives small gifts under invented addresses with their own card; any
cell or deposit then reached k = 3 "givers", and the officer subtracted their own gifts.
Now one card is one person, and the officer's own address (a church user's) counts as
nobody, with everything paid by the same card.

Removal proofs (``join-A-B.md``): the token mapping in ``Totals.publish_snapshot`` and in
``deposits.read_entries``, the card join, and the staff exclusion were each removed in a
scratch copy and these tests failed."""

from __future__ import annotations

import re

import pytest

from giving.contracts.fake_provider import ChargeScript
from giving.contracts.provider import MethodKind
from tests.fixtures.factories import giver_email, giver_name, owner_tx, user_email
from tests.web.support import Site

pytestmark = pytest.mark.db

OFFICERS_CARD = "fp_FAKEofficer0001"


def _give(site: Site, email: str, card: str, amount: str = "5.00") -> str:
    """A one-time card gift under ``email``, paid with the card ``card`` (its fingerprint)."""
    answer = site.give(1, email=email, name=giver_name(1), amount=amount)
    ref = re.search(r"(cs_[A-Za-z0-9_]+)", answer.headers["location"])
    assert ref is not None, answer.text
    site.fake().complete_checkout(
        ref.group(1), method_kind=MethodKind.CARD, script=ChargeScript(fingerprint=card)
    )
    ((gift_id,),) = site.rows("select id::text from gifts where checkout_ref = %s", ref.group(1))
    assert "Thank you" in site.client.get(f"{site.base}/give/return/{gift_id}").text
    return str(gift_id)


def _officers_address(site: Site) -> str:
    return user_email(int(site.church.slug.rsplit("-", 1)[1]))


def _snapshots(site: Site) -> int:
    ((count,),) = site.rows("select count(*) from totals_snapshots")
    return int(count)


def test_an_officers_invented_addresses_on_their_card_do_not_reach_the_threshold(
    site: Site,
) -> None:
    officer = _officers_address(site)
    _give(site, officer, OFFICERS_CARD)  # under their own address
    for n in (70, 71):  # and two invented ones, with the same card
        _give(site, giver_email(n), OFFICERS_CARD)
    _give(site, giver_email(1), "fp_FAKEgiver0001", amount="77.77")  # one real giver
    first = site.payout()
    site.publish_totals()
    # Four addresses, but one real person besides the church's own: nothing published, and
    # the deposit is shown total only (its window was never published).
    assert _snapshots(site) == 0
    assert site.rows("select count(*) from deposit_splits where payout_id = %s", first) == [(0,)]

    # Two more real people: the next window holds three, so it is published, the first
    # deposit with it (a window of whole deposits), and now the totals may be shown.
    _give(site, giver_email(2), "fp_FAKEgiver0002")
    _give(site, giver_email(3), "fp_FAKEgiver0003")
    site.payout()
    site.publish_totals()
    assert _snapshots(site) == 1


def test_the_same_deposit_counted_by_address_would_have_been_published(site: Site) -> None:
    """The control: the same four gifts on four different cards are four people."""
    _give(site, giver_email(70), "fp_FAKEa")
    _give(site, giver_email(71), "fp_FAKEb")
    _give(site, giver_email(72), "fp_FAKEc")
    _give(site, giver_email(1), "fp_FAKEd")
    site.payout()
    site.publish_totals()
    assert _snapshots(site) == 1


def test_one_card_under_three_addresses_is_one_person(site: Site) -> None:
    for n in (70, 71, 72):
        _give(site, giver_email(n), "fp_FAKEsame")
    _give(site, giver_email(1), "fp_FAKEother1")
    site.payout()
    site.publish_totals()
    assert _snapshots(site) == 0  # four addresses, two people
    _give(site, giver_email(2), "fp_FAKEother2")
    site.payout()
    site.publish_totals()
    assert _snapshots(site) == 1  # with a third person the window is published


def test_the_officers_own_address_alone_counts_as_nobody(site: Site) -> None:
    _give(site, _officers_address(site), "fp_FAKEown")  # the officer's own card, once
    for n in (1, 2):
        _give(site, giver_email(n), f"fp_FAKEgiver{n}")
    site.payout()
    site.publish_totals()
    assert _snapshots(site) == 0  # two people and the church's own


def test_only_a_keyed_hash_of_the_fingerprint_is_kept(site: Site) -> None:
    gift = _give(site, giver_email(1), "fp_FAKEkept")
    ((key, version),) = site.rows(
        "select payer_key, payer_key_version from gifts where id = %s", gift
    )
    assert len(bytes(key)) == 32
    assert version == 1
    assert b"fp_FAKEkept" not in bytes(key)
    everything = str(site.rows("select * from gifts")) + str(site.rows("select * from audit_log"))
    assert "fp_FAKEkept" not in everything
    # Every church user's address is indexed as a giver's would be (migration 0011).
    assert site.rows("select count(*) from users where giver_email_bidx is null") == [(0,)]


def test_a_church_user_made_before_the_index_is_indexed_by_the_job(site: Site) -> None:
    """Users invited before migration 0011 have no giver index; the totals job fills it
    before it counts, so their own gifts count as the church's own too."""
    with owner_tx(site.church.tenant_id) as owner:  # as a user made before 0011 would be
        owner.execute("update users set giver_email_bidx = null,"
                      " giver_email_bidx_key_version = null")  # fmt: skip
    _give(site, _officers_address(site), "fp_FAKEown2")
    for n in (1, 2):
        _give(site, giver_email(n), f"fp_FAKEgiver2{n}")
    site.payout()
    site.publish_totals()
    assert site.rows("select count(*) from users where giver_email_bidx is null") == [(0,)]
    assert _snapshots(site) == 0  # the officer, filled in, is the church's own
    with site.tx() as conn:
        assert site.stack.auth.fill_giver_indexes(conn, vault=site.stack.vault) == 0
