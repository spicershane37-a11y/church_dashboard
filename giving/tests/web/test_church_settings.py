# SPDX-License-Identifier: AGPL-3.0-or-later
"""The officers' settings screen on the real stack: the set-up checklist, the church's
details, limits, privacy choices (a change that needs a second officer is refused), the off
switch, opening the church for giving, the payment account's three steps, and funds."""

from __future__ import annotations

import html
from dataclasses import replace
from uuid import UUID

import pytest

from giving.contracts.auth import SIGN_IN_CODE_STEP_UP
from giving.contracts.authz import Role
from giving.core.ids import ProviderAccountId
from giving.providers.keys import NOT_FOR_REAL_MONEY
from giving.tenancy import SWITCH_OFF_WORDING
from giving.web import wording
from tests.fixtures.factories import SAFE_CAPABILITIES, restricted_key
from tests.web.support import Site

pytestmark = pytest.mark.db


@pytest.fixture
def officer(site: Site) -> Site:
    site.sign_in_officer()
    site.step_up()
    return site


def settings_of(site: Site) -> str:
    page = site.client.get(f"{site.base}/church/settings")
    assert page.status_code == 200, page.text
    return page.text


def test_the_home_page_lists_the_screens(officer: Site) -> None:
    page = officer.client.get(f"{officer.base}/church")
    assert "Totals by fund" in page.text
    assert "Nobody here sees what any one person gives." in page.text


def test_the_set_up_checklist_of_a_ready_church_is_all_done(officer: Site) -> None:
    text = settings_of(officer)
    assert text.count("Done: ") == 5
    # Decision 35's wording is on the screen where the switches are turned (join item 8).
    assert SWITCH_OFF_WORDING in officer.client.get(f"{officer.base}/church/switches").text


def test_the_settings_screen_needs_the_settings_right(site: Site) -> None:
    leader = site.person(5, Role.LEADER)
    leader.fresh_code()
    page = leader.client.get(f"{site.base}/church/settings")
    assert page.status_code == 403
    assert wording.NOT_ALLOWED in page.text


def test_the_churchs_details_are_changed_and_checked(officer: Site) -> None:
    form = {
        "legal_name": "Test Church 900 Inc",
        "display_name": "Test Church 900",
        "address": "1 Test Street\n\nTestville, FL 00000",
        "phone": "555-0100",
        "contact_email": "office@example.test",
        "tax_id": "",
        "website": "",
    }
    with officer.tx() as conn:
        contact = officer.stack.tenancy.get_profile(conn).contact_email
    answer = officer.post(f"{officer.base}/church/settings/profile", form)
    # A new contact address is proposed, not made (hardening fix A); the rest is saved.
    assert answer.status_code == 200
    assert wording.CONTACT_PROPOSED in html.unescape(answer.text)
    text = settings_of(officer)
    assert "Test Church 900 Inc" in text
    assert "1 Test Street\nTestville, FL 00000" in text
    with officer.tx() as conn:
        assert officer.stack.tenancy.get_profile(conn).contact_email == contact
    removed = officer.post(f"{officer.base}/church/settings/profile", {**form, "contact_email": ""})
    assert removed.status_code == 400  # the contact address is not removed, nothing saved
    form = {**form, "contact_email": str(contact)}
    assert officer.post(f"{officer.base}/church/settings/profile", form).status_code == 303
    bad = officer.post(f"{officer.base}/church/settings/profile", {**form, "phone": "call me"})
    assert bad.status_code == 400
    assert wording.REFUSED_CHANGE in bad.text


def test_limits_are_changed_in_dollars_and_checked(officer: Site) -> None:
    form = {"min": "10", "max": "$2,000.00", "ceiling": "60,000"}
    assert officer.post(f"{officer.base}/church/settings/limits", form).status_code == 303
    assert "$2,000.00" in settings_of(officer)
    bad = officer.post(f"{officer.base}/church/settings/limits", {**form, "min": "5000"})
    assert bad.status_code == 400


def test_privacy_choices_that_hide_more_are_saved(officer: Site) -> None:
    form = {"threshold": "5", "signoffs": "2", "reviewer": ""}
    assert officer.post(f"{officer.base}/church/settings/policy", form).status_code == 303
    rows = officer.rows("select policy->>'small_group_threshold' from tenant_settings")
    assert rows == [("5",)]
    reviewers = officer.post(f"{officer.base}/church/settings/policy", {**form, "reviewer": "yes"})
    # a second officer must approve; with none eligible, a 7-day wait (hardening fix A)
    assert wording.PROPOSED_WAITS in html.unescape(reviewers.text)
    assert officer.rows("select policy->>'reviewer_enabled' from tenant_settings") == [("false",)]


def test_privacy_choices_that_show_more_need_a_second_officer(officer: Site) -> None:
    officer.post(
        f"{officer.base}/church/settings/policy",
        {"threshold": "5", "signoffs": "1", "reviewer": ""},
    )
    page = officer.post(
        f"{officer.base}/church/settings/policy",
        {"threshold": "3", "signoffs": "1", "reviewer": ""},
    )
    assert page.status_code == 200
    assert wording.PROPOSED_WAITS in html.unescape(page.text)  # proposed, not made
    rows = officer.rows("select policy->>'small_group_threshold' from tenant_settings")
    assert rows == [("5",)]


@pytest.mark.parametrize(
    "form", [{"threshold": "x", "signoffs": "1"}, {"threshold": "2", "signoffs": "1"}]
)
def test_privacy_choices_that_are_not_numbers_or_too_small_are_refused(
    officer: Site, form: dict[str, str]
) -> None:
    page = officer.post(f"{officer.base}/church/settings/policy", form)
    assert page.status_code == 400
    assert wording.REFUSED_CHANGE in page.text


def test_an_unknown_settings_part_is_not_found(officer: Site) -> None:
    assert officer.post(f"{officer.base}/church/settings/colour").status_code == 404


def test_the_off_switch_and_the_pause(officer: Site) -> None:
    form = {"giving": "off", "recurring": "paused"}
    answer = officer.post(f"{officer.base}/church/switches", form)
    assert answer.status_code == 303
    assert answer.headers["location"] == f"{officer.base}/church/switches?done=1"
    text = settings_of(officer)
    assert "Giving is off" in text
    assert "Repeating gifts are paused" in text
    assert "Mail from the church is being sent" in text  # no mail field: left as it was
    assert officer.client.get(f"{officer.base}/give").status_code == 503
    officer.post(f"{officer.base}/church/switches", {"giving": "on", "recurring": "running"})
    assert officer.client.get(f"{officer.base}/give").status_code == 200


def test_the_switch_screen_shows_every_switch_and_pauses_the_churchs_mail(officer: Site) -> None:
    """Join note item 8: the church's switches are turned here (audited ``switch.church``);
    the service-wide ones are shown, never turned, from a church screen."""
    page = officer.client.get(f"{officer.base}/church/switches")
    assert page.status_code == 200
    assert "Giving everywhere: on" in page.text
    assert "Mail from the church is being sent" in page.text
    assert "switch global" not in page.text
    assert 'name="global' not in page.text
    form = {"giving": "on", "recurring": "running", "mail": "paused"}
    assert officer.post(f"{officer.base}/church/switches", form).status_code == 303
    assert officer.rows("select mail_paused from tenant_settings") == [(True,)]
    after = officer.client.get(f"{officer.base}/church/switches?done=1").text
    assert "Mail from the church is paused" in after
    assert officer.rows(
        "select data from audit_log where action = 'switch.church' order by seq desc limit 1"
    ) == [('{"giving_enabled":true,"mail_paused":true,"recurring_paused":false}',)]
    officer.post(f"{officer.base}/church/switches", {**form, "mail": "sending"})
    assert officer.rows("select mail_paused from tenant_settings") == [(False,)]


def test_a_leader_may_not_see_or_turn_the_switches(site: Site) -> None:
    leader = site.person(7, Role.LEADER)
    assert leader.client.get(f"{site.base}/church/switches").status_code == 403
    refused = leader.post(f"{site.base}/church/switches", {"giving": "off", "recurring": "paused"})
    assert refused.status_code == 403
    assert site.rows("select giving_enabled from tenant_settings") == [(True,)]


def test_stepping_back_and_opening_the_church_again(officer: Site) -> None:
    assert officer.post(f"{officer.base}/church/status", {"status": "pending"}).status_code == 303
    assert "Open the church for giving" in settings_of(officer)
    assert officer.client.get(f"{officer.base}/give").status_code == 503
    assert officer.post(f"{officer.base}/church/status", {"status": "active"}).status_code == 303
    assert officer.client.get(f"{officer.base}/give").status_code == 200


def test_a_church_that_is_not_ready_cannot_open(officer: Site) -> None:
    officer.post(f"{officer.base}/church/status", {"status": "pending"})
    with officer.tx() as conn:
        contact = str(officer.stack.tenancy.get_profile(conn).contact_email)
    officer.post(
        f"{officer.base}/church/settings/profile",
        {"legal_name": "Test Church Inc", "address": "", "phone": "", "contact_email": contact},
    )
    page = officer.post(f"{officer.base}/church/status", {"status": "active"})
    assert page.status_code == 400
    assert wording.REFUSED_CHANGE in page.text
    assert "Not yet: The church&#39;s details are complete" in page.text


def new_account(officer: Site, key: str) -> str:
    page = officer.post(
        f"{officer.base}/church/processor", {"processor": "fake", "mode": "test", "key": key}
    )
    assert page.status_code == 200, page.text
    assert (
        "Register this address with the processor: https://giving.example.test/hooks/" in page.text
    )
    rows = officer.rows("select id::text from provider_accounts where status = 'pending'")
    return str(rows[-1][0])


def test_the_payment_accounts_three_steps(officer: Site) -> None:
    account = new_account(officer, restricted_key(901))
    assert "The signing secret the processor showed" in settings_of(officer)
    secret = officer.post(
        f"{officer.base}/church/processor/{account}/secret", {"secret": "whsec_FAKE901"}
    )
    assert secret.status_code == 303
    again = officer.post(
        f"{officer.base}/church/processor/{account}/secret", {"secret": "whsec_FAKE902"}
    )
    assert again.status_code == 400  # set once
    assert "Check the key and use this account" in settings_of(officer)
    # A new key for the processor account the church already uses is used at once (hardening
    # fix A; a different account waits for the change rules, tests/web/test_account_change.py).
    tenant = officer.church.tenant_id
    old_ref = officer.stack.fakes.get(tenant, officer.church.account_id).account_ref
    officer.stack.fakes.provider(
        tenant,
        ProviderAccountId(UUID(account)),
        webhook_secret="whsec_FAKE901",
        account_ref=old_ref,
    )
    used = officer.post(f"{officer.base}/church/processor/{account}/activate")
    assert used.status_code == 303
    assert officer.rows("select status from provider_accounts where id = %s", account) == [
        ("active",)
    ]


def test_a_key_that_can_do_more_than_take_gifts_is_not_used(officer: Site) -> None:
    account = new_account(officer, restricted_key(902))
    officer.post(f"{officer.base}/church/processor/{account}/secret", {"secret": "whsec_FAKE903"})
    fake = officer.stack.fakes.provider(
        officer.church.tenant_id, ProviderAccountId(UUID(account)), webhook_secret="whsec_FAKE903",
        account_ref=None,
    )  # fmt: skip
    fake.set_capabilities(replace(SAFE_CAPABILITIES, can_refund=True))
    page = officer.post(f"{officer.base}/church/processor/{account}/activate")
    assert page.status_code == 400
    assert "restricted key that can only take gifts" in page.text


@pytest.mark.parametrize(
    "form",
    [
        {"processor": "fake", "mode": "test", "key": "sk_test_FAKE_full_power"},
        {"processor": "paypal", "mode": "test", "key": "rk_test_FAKE1"},
    ],
)
def test_a_key_that_is_not_a_restricted_one_is_refused(officer: Site, form: dict[str, str]) -> None:
    page = officer.post(f"{officer.base}/church/processor", form)
    assert page.status_code == 400
    assert wording.REFUSED_CHANGE in page.text


@pytest.mark.parametrize(
    "form",
    [
        {"processor": "stripe", "mode": "live", "key": "rk_live_FAKE904"},
        {"processor": "stripe", "mode": "test", "key": "rk_live_FAKE905"},
        {"processor": "stripe", "mode": "live", "key": "sk_live_FAKE906"},
        {"processor": "stripe", "mode": "live", "key": "rk_test_FAKE907"},
    ],
)
def test_a_live_key_is_refused_with_the_gate_a_reason(officer: Site, form: dict[str, str]) -> None:
    """Fix B item 2 (R4 finding 4): the screen offers test mode only and says why; anything
    live posted anyway is refused with the plain reason and nothing is stored. Removal proof
    (fix-B.md): without the route's ``refuse_live`` the ``sk_live_`` key gets only the
    generic refusal."""
    page = officer.post(f"{officer.base}/church/processor", form)
    assert page.status_code == 400
    assert NOT_FOR_REAL_MONEY in page.text  # the refusal itself, not the screen's own note
    assert "FAKE90" not in page.text  # the key is never shown back
    assert officer.rows("select count(*) from provider_accounts where mode = 'live'") == [(0,)]
    settings = settings_of(officer)
    assert 'value="live"' not in settings
    assert "Test mode only." in settings


def test_a_malformed_restricted_key_is_refused_with_its_reason(officer: Site) -> None:
    """R4 finding 27: the refusal says what is wrong, not only "not accepted"."""
    page = officer.post(
        f"{officer.base}/church/processor",
        {"processor": "stripe", "mode": "test", "key": "rk_test_FAKE-908"},
    )
    assert page.status_code == 400
    assert "not in the expected form" in page.text
    assert "FAKE-908" not in page.text


def test_an_unknown_account_is_not_found(officer: Site) -> None:
    for path in ("not-an-id/secret", "00000000-0000-4000-8000-000000000000/activate"):
        assert officer.post(f"{officer.base}/church/processor/{path}").status_code == 404


def test_funds_are_added_and_closed(officer: Site) -> None:
    assert officer.post(f"{officer.base}/church/funds", {"name": "Missions"}).status_code == 303
    assert "Missions" in officer.client.get(f"{officer.base}/give").text
    twice = officer.post(f"{officer.base}/church/funds", {"name": "missions"})
    assert twice.status_code == 400
    ((fund_id,),) = officer.rows("select id::text from funds where name = 'Missions'")
    closed = officer.post(f"{officer.base}/church/funds/{fund_id}/archive")
    assert closed.status_code == 303
    assert "Missions" not in officer.client.get(f"{officer.base}/give").text
    changes = officer.rows(
        "select data::jsonb->>'change' from audit_log where action = 'manage_funds' order by seq"
    )
    assert changes == [("created",), ("archived",)]
    assert officer.post(f"{officer.base}/church/funds/nonsense/archive").status_code == 404


def test_a_fund_with_repeating_gifts_cannot_be_closed(officer: Site) -> None:
    from tests.web.test_manage_pages import monthly_gift

    monthly_gift(officer)
    page = officer.post(f"{officer.base}/church/funds/{officer.fund_id}/archive")
    assert page.status_code == 400
    assert "still has repeating gifts" in page.text
    # The answer says someone gives to the fund, so asking is written down (fix A item 9).
    assert officer.rows(
        "select data::jsonb->>'change' from audit_log where action = 'manage_funds'"
    ) == [("close_refused",)]


def test_the_losing_side_of_the_archive_race_gets_the_same_words(
    officer: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fix-round-2 C7: the page's own check saw no repeating gift, then one was set up
    before the archive took the fund's lock: the ledger refuses (``Conflict``) and the
    officer is told in words, not with an error page; the fund stays open."""
    from tests.web.test_manage_pages import monthly_gift

    monthly_gift(officer)
    monkeypatch.setattr(officer.stack.ledger, "fund_has_live_schedules", lambda *a, **k: False)
    page = officer.post(f"{officer.base}/church/funds/{officer.fund_id}/archive")
    assert page.status_code == 400
    assert "still has repeating gifts" in page.text
    # The answer says someone gives to the fund, so asking is written down (fix A item 9).
    assert officer.rows(
        "select data::jsonb->>'change' from audit_log where action = 'manage_funds'"
    ) == [("close_refused",)]
    assert officer.rows("select status from funds where id = %s", officer.fund_id) == [("active",)]


def test_a_change_without_a_fresh_code_asks_for_one(site: Site) -> None:
    site.sign_in_officer()
    # The sign-in code counts as a fresh code for one minute (hardening fix A item 9: the
    # same code cannot be given again, so asking at once was a trap).
    assert site.client.get(f"{site.base}/church/people").status_code == 200
    site.later(SIGN_IN_CODE_STEP_UP)  # signed in, but no fresh code any more
    answer = site.post(f"{site.base}/church/settings/profile", {"legal_name": "Test Church X"})
    assert answer.status_code == 303
    assert answer.headers["location"] == f"{site.base}/church/step-up?next={site.base}/church"
