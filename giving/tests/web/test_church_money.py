# SPDX-License-Identifier: AGPL-3.0-or-later
"""The church's money screens on the real stack: totals from published snapshots only,
deposits by fund (lines for the steward alone, with a reason, logged first), explaining what
the books cannot, month sign-off, the nonprofit rate, and items set aside."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

import pytest

from giving.contracts.authz import Role
from giving.contracts.provider import MethodKind
from giving.contracts.stuck import StuckKind
from giving.db.stuck import stuck_items
from giving.web import wording
from tests.web.support import Site

pytestmark = pytest.mark.db


@pytest.fixture
def officer(site: Site) -> Site:
    site.sign_in_officer()
    site.step_up()
    return site


def logged(site: Site, action: str) -> int:
    ((count,),) = site.rows("select count(*) from audit_log where action = %s", action)
    return int(count)


# --- Totals ------------------------------------------------------------------------------------


def test_totals_before_anything_is_published(officer: Site) -> None:
    page = officer.client.get(f"{officer.base}/church/totals")
    assert page.status_code == 200
    assert "No figures have been published for 2026 yet." in page.text
    assert logged(officer, "view_totals") == 1


def test_totals_show_only_the_published_snapshot_with_small_groups_hidden(officer: Site) -> None:
    for n in (1, 2, 3):
        officer.paid_gift(n)
    with officer.tx() as conn:
        policy = officer.stack.tenancy.get_policy(conn)
        assert (
            officer.stack.totals.publish_snapshot(
                conn, year=2026, policy=policy, zone="America/New_York", at=officer.now()
            )
            is None
        )  # nothing paid out into the bank yet (fix-round-2 C1)
    officer.payout()
    officer.paid_gift(4)  # not paid out: not counted
    with officer.tx() as conn:
        seq = officer.stack.totals.publish_snapshot(
            conn, year=2026, policy=policy, zone="America/New_York", at=officer.now()
        )
    assert seq is not None
    officer.sign_in_officer()  # the payout took three days: a new session
    page = officer.client.get(f"{officer.base}/church/totals?year=2026")
    assert page.status_code == 200
    assert "$150.00" in page.text
    assert "$200.00" not in page.text
    assert "Deposited in December 2026" in page.text  # by the deposits' month (fix round 3)
    assert "Deposited in quarter 4 of 2026" in page.text
    assert "Deposited in 2026" in page.text
    assert "in the deposits dated in that month" in page.text
    assert "All funds" in page.text


def test_totals_of_a_year_out_of_range_are_not_found(officer: Site) -> None:
    assert officer.client.get(f"{officer.base}/church/totals?year=1999").status_code == 404


def test_a_leader_sees_totals_but_not_deposits(site: Site) -> None:
    leader = site.person(5, Role.LEADER)
    assert leader.client.get(f"{site.base}/church/totals").status_code == 200
    page = leader.client.get(f"{site.base}/church/deposits")
    assert page.status_code == 403
    assert [entry[:2] for entry in site.audited("view_deposits")] == [
        ("denied:not_permitted", "deposit")
    ]  # the refusal itself is written down


# --- Deposits ----------------------------------------------------------------------------------


def test_deposits_are_listed_and_shown_by_fund(site: Site) -> None:
    site.sign_in_officer()
    assert "No deposits yet." in site.client.get(f"{site.base}/church/deposits").text
    for n in (1, 2, 3):
        site.paid_gift(n)
    payout = site.payout()
    officer = site
    officer.sign_in_officer()
    listing = officer.client.get(f"{officer.base}/church/deposits")
    assert f"/church/deposits/{payout}" in listing.text
    assert "Matches to the cent" in listing.text
    # Until the totals of its gifts' window are published, a deposit shows its total only
    # (follow-ups note item 1).
    page = officer.client.get(f"{officer.base}/church/deposits/{payout}")
    assert "only its total is shown" in page.text
    assert "General Fund" not in page.text
    site.publish_totals()
    page = officer.client.get(f"{officer.base}/church/deposits/{payout}")
    assert page.status_code == 200
    assert "General Fund" in page.text
    assert "$150.00" in page.text
    assert "$50.00" not in page.text  # never one gift
    assert "Included in the funds above" in page.text  # no correction shown on its own
    assert logged(officer, "view_deposits") == 4  # the list twice, the deposit twice


def test_a_deposit_that_is_not_one_is_not_found(officer: Site) -> None:
    for payout in ("nonsense", "00000000-0000-4000-8000-000000000000"):
        assert officer.client.get(f"{officer.base}/church/deposits/{payout}").status_code == 404


def test_only_the_steward_opens_a_deposits_lines_with_a_reason(site: Site) -> None:
    site.paid_gift(1)
    payout = site.payout()
    site.sign_in_officer()
    site.step_up()
    form = {"reason": "board_review", "note": ""}
    refused = site.post(f"{site.base}/church/deposits/{payout}/lines", form)
    assert refused.status_code == 403
    steward = site.person(6, Role.STEWARD)
    steward.fresh_code()
    page = steward.post(f"{site.base}/church/deposits/{payout}/lines", form)
    assert page.status_code == 200
    assert "$50.00" in page.text
    assert [entry[:2] for entry in site.audited("view_deposit_lines")] == [
        ("denied:not_permitted", "deposit"),
        ("done", "payout"),
    ]  # the officer's refusal, then the steward's look
    no_reason = steward.post(f"{site.base}/church/deposits/{payout}/lines", {"reason": "why"})
    assert no_reason.status_code == 400
    other = steward.post(f"{site.base}/church/deposits/{payout}/lines", {"reason": "other"})
    assert other.status_code == 403  # "other" needs the steward's own words
    bad = steward.post(f"{site.base}/church/deposits/nonsense/lines", form)
    assert bad.status_code == 404


def _paid_twice(site: Site) -> tuple[str, str]:
    """Giver 1 pays one gift in two tabs; the second payment is recorded as no gift's (as
    the webhooks would, here naming no gift), and the deposit pulled. The payout and the
    second payment's line."""
    from giving.contracts.reasons import UnmatchedReason
    from giving.core.money import Cents

    answer = site.give(1)
    found = re.search(r"(cs_[A-Za-z0-9_]+)", answer.headers["location"])
    assert found is not None
    site.fake().complete_checkout(found.group(1), method_kind=MethodKind.CARD, pay_twice=True)
    ((gift_id,),) = site.rows("select id::text from gifts where checkout_ref = %s", found.group(1))
    site.client.get(f"{site.base}/give/return/{gift_id}")
    ((first,),) = site.rows("select payment_ref from gifts where id = %s", gift_id)
    (second,) = [p.ref for p in site.fake()._payments.values()
                 if p.reference == gift_id and p.ref != first]  # fmt: skip
    with site.tx() as conn:
        site.stack.ledger.record_unmatched_payment(
            conn, provider_account_id=site.church.account_id, payment_ref=second,
            amount_cents=Cents(5000), claimed_gift_id=None,
            reason=UnmatchedReason.UNKNOWN_REFERENCE, at=site.now(),
        )  # fmt: skip
    payout = site.payout()
    ((line,),) = site.rows(
        "select id::text from payout_lines where payout_id = %s and payment_ref = %s",
        payout,
        second,
    )
    return payout, line


def test_the_steward_explains_a_payment_no_gifts_and_the_deposit_agrees(site: Site) -> None:
    """Fix-round-3 item 4 (the payment named no gift: nothing held to release)."""
    payout, line = _paid_twice(site)
    steward = site.person(6, Role.STEWARD)
    steward.fresh_code()
    path = f"{site.base}/church/deposits/{payout}/lines/{line}/explain"
    form = {"reason": "board_review", "note": ""}
    missing = steward.post(path, form)
    assert missing.status_code == 400
    assert "Please choose what happened to this payment." in missing.text
    assert steward.post(f"{site.base}/church/deposits/{payout}/lines/nonsense/explain",
                        {**form, "resolution": "not_a_gift"}).status_code == 404  # fmt: skip
    done = steward.post(path, {**form, "resolution": "not_a_gift"})
    assert done.status_code == 303
    assert done.headers["location"] == f"{site.base}/church?done=1"
    assert site.rows("select reconcile_status from payouts where id = %s", payout) == [("matched",)]
    assert wording.SAVED in steward.client.get(done.headers["location"]).text
    assert [e[:2] for e in site.audited("explain_unmatched_payment")] == [("done", "payout")]


# --- Explaining what the books cannot ----------------------------------------------------------


def test_a_reserve_line_is_explained_by_an_officer(site: Site) -> None:
    site.paid_gift(1)
    site.fake().add_reserve(-500)
    site.payout()
    officer = site
    officer.sign_in_officer()
    officer.step_up()
    page = officer.client.get(f"{officer.base}/church/explain")
    assert page.status_code == 200
    assert "Money the processor held back: a line of -$5.00" in page.text
    ((line_id,),) = officer.rows("select id::text from payout_lines where category = 'reserve'")
    missing = officer.post(f"{officer.base}/church/explain/line/{line_id}", {"code": "other"})
    assert missing.status_code == 400
    assert wording.REASON_NEEDED in missing.text
    unknown_code = officer.post(
        f"{officer.base}/church/explain/line/{line_id}", {"code": "magic", "note": "x"}
    )
    assert unknown_code.status_code == 400
    done = officer.post(
        f"{officer.base}/church/explain/line/{line_id}",
        {"code": "processor_reserve", "note": "The processor held money back."},
    )
    assert done.status_code == 303
    assert "Nothing to explain." in officer.client.get(f"{officer.base}/church/explain").text
    assert logged(officer, "acknowledge_deposit_line") == 1
    notes = officer.rows(
        "select ack_note_sealed is not null from payout_lines where id = %s", line_id
    )
    assert notes == [(True,)]


def test_explaining_something_that_is_not_there_is_not_found(officer: Site) -> None:
    form = {"code": "other", "note": "a note"}
    assert officer.post(f"{officer.base}/church/explain/thing/x", form).status_code == 404
    assert officer.post(f"{officer.base}/church/explain/line/nonsense", form).status_code == 404


# --- Month sign-off ----------------------------------------------------------------------------


def test_a_month_that_has_not_ended_cannot_be_signed(officer: Site) -> None:
    assert officer.client.get(f"{officer.base}/church/sign-off").status_code == 200
    page = officer.post(f"{officer.base}/church/sign-off", {"month": "2026-12"})
    assert page.status_code == 409
    assert wording.MONTH_NOT_READY in page.text
    assert officer.post(f"{officer.base}/church/sign-off", {"month": "soon"}).status_code == 400
    assert logged(officer, "sign_off_month") == 0


def test_a_month_is_signed_and_a_later_change_is_explained(site: Site) -> None:
    officer = site
    officer.paid_gift(1)
    payout = officer.payout()
    officer.stack.clock.set(datetime(2027, 1, 3, 12, tzinfo=UTC))
    officer.stack.reconciler.pull_payouts(
        officer.church.tenant_id, since=datetime(2026, 11, 1, tzinfo=UTC).date()
    )
    officer.sign_in_officer()
    officer.step_up()
    signed = officer.post(f"{officer.base}/church/sign-off", {"month": "2026-12"})
    assert signed.status_code == 303, signed.text
    assert wording.SAVED in officer.client.get(signed.headers["location"]).text
    assert officer.rows(
        "select data::jsonb->>'signoffs_so_far' from audit_log where action = 'sign_off_month'"
    ) == [("1",)]
    ((ref,),) = officer.rows("select processor_payout_ref from payouts where id = %s", payout)
    officer.fake().fail_payout(ref)
    officer.stack.reconciler.pull_payouts(
        officer.church.tenant_id, since=datetime(2026, 11, 1, tzinfo=UTC).date()
    )
    page = officer.client.get(f"{officer.base}/church/explain")
    assert "went from paid to failed" in page.text
    ((change_id,),) = officer.rows("select id::text from payout_status_changes")
    done = officer.post(
        f"{officer.base}/church/explain/change/{change_id}",
        {"code": "payout_failed", "note": "The bank refused the deposit."},
    )
    assert done.status_code == 303
    assert "Nothing changed." in officer.client.get(f"{officer.base}/church/explain").text


# --- The nonprofit rate ------------------------------------------------------------------------


def test_the_rate_screen_and_stripe_said_yes(officer: Site) -> None:
    page = officer.client.get(f"{officer.base}/church/rate")
    assert "Not applied" in page.text
    assert logged(officer, "view_rate_state") == 1
    applied = officer.post(f"{officer.base}/church/rate/applied", {"on": "2026-11-20"})
    assert applied.status_code == 303
    assert "Applied" in officer.client.get(f"{officer.base}/church/rate").text
    said_yes = officer.post(
        f"{officer.base}/church/rate/approved", {"on": "2026-11-30", "pct": "2.2", "fixed": "0.30"}
    )
    assert said_yes.status_code == 303
    page = officer.client.get(f"{officer.base}/church/rate?done=1")
    assert "The church says the processor approved it" in page.text
    assert "2.20% plus $0.30" in page.text
    states = officer.rows(
        "select data::jsonb->>'state' from audit_log where action = 'record_rate_decision'"
        " order by seq"
    )
    assert states == [("applied",), ("church_says_approved",)]


@pytest.mark.parametrize(
    "form", [{"on": "soon"}, {"on": "2026-11-30", "pct": "lots", "fixed": "0.30"}]
)
def test_a_rate_that_is_not_right_is_refused(officer: Site, form: dict[str, str]) -> None:
    step = "approved" if "pct" in form else "applied"
    page = officer.post(f"{officer.base}/church/rate/{step}", form)
    assert page.status_code == 400
    assert wording.REFUSED_CHANGE in page.text


def test_an_unknown_rate_step_is_not_found(officer: Site) -> None:
    assert (
        officer.post(f"{officer.base}/church/rate/guess", {"on": "2026-11-30"}).status_code == 404
    )


# --- Items set aside ---------------------------------------------------------------------------


def test_items_set_aside_are_listed_by_id_and_code_only(officer: Site) -> None:
    assert "Nothing is stuck." in officer.client.get(f"{officer.base}/church/stuck").text
    with officer.tx() as conn:
        for _ in range(5):
            stuck_items.record_failure(
                conn, kind=StuckKind.CHECKOUT_EXPIRY, subject_id="gift-x",
                error_code="provider_error", at=officer.now() - timedelta(minutes=1),
            )  # fmt: skip
    page = officer.client.get(f"{officer.base}/church/stuck")
    assert "gift-x" in page.text
    assert "provider_error" in page.text


def test_an_explanation_that_is_too_long_is_refused(site: Site) -> None:
    site.paid_gift(1)
    site.fake().add_reserve(-500)
    site.payout()
    site.sign_in_officer()
    site.step_up()
    ((line_id,),) = site.rows("select id::text from payout_lines where category = 'reserve'")
    page = site.post(
        f"{site.base}/church/explain/line/{line_id}",
        {"code": "processor_reserve", "note": "x" * 2001},
    )
    assert page.status_code == 400
    blank = site.post(
        f"{site.base}/church/explain/line/{line_id}", {"code": "processor_reserve", "note": "  "}
    )
    assert blank.status_code == 400  # the route's own rule: a note with words in it
    assert site.rows("select ack_code from payout_lines where id = %s", line_id) == [(None,)]
