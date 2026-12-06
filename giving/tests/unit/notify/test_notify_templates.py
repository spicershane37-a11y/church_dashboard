# SPDX-License-Identifier: AGPL-3.0-or-later
"""The templates: every one DRAFT, plain, complete, and safe with any data in it."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from giving.contracts.email import AlertCode, TemplateKind
from giving.contracts.ledger import Cadence
from giving.contracts.provider import CardBrand, FailureCode, MethodKind
from giving.contracts.settings import ChurchProfile
from giving.core.errors import InvalidInput
from giving.notify import templates as t
from tests.fixtures.factories import church_profile

PROFILE = church_profile(1)
URL = "https://giving.example.test/c/test-church-001/manage"
GIFT = t.GiftView(5000, "General Fund", date(2026, 12, 31), MethodKind.BANK)
SCHEDULE = t.ScheduleView(5000, "General Fund", "every week on Sunday", date(2027, 1, 3), None)
DASHES = (chr(0x2014), chr(0x2013), "&mdash;", "&ndash;")  # em and en dash


def every_rendered() -> list[t.Rendered]:
    """One of every template, with ordinary data."""
    content = t.statement_content(
        PROFILE,
        year=2026,
        giver_name="Test Giver 001",
        rows=[t.StatementRow(date(2026, 1, 4), 5000, "General Fund")],
        corrected=False,
    )
    return [
        t.gift_receipt(PROFILE, GIFT, URL, display_name="Test Church"),
        t.gift_failed(PROFILE, GIFT, FailureCode.INSUFFICIENT_FUNDS, URL),
        t.gift_not_confirmed(PROFILE, GIFT, URL),
        t.gift_skipped(PROFILE, SCHEDULE, date(2027, 1, 3), URL),
        t.schedule_confirmation(PROFILE, SCHEDULE, "I agree.", URL, changed=False, method=CARD),
        t.schedule_confirmation(PROFILE, SCHEDULE, "I agree.", URL, changed=True, method=None),
        t.schedule_cancelled(PROFILE, SCHEDULE, URL),
        t.payment_method_blocked(
            PROFILE,
            t.MethodView(MethodKind.CARD, CardBrand.VISA, "4242"),
            FailureCode.EXPIRED_CARD,
            URL,
        ),
        t.statement_email(PROFILE, 2026, content, corrected=False),
        t.statement_email(PROFILE, 2026, content, corrected=True),
        t.statement_email(PROFILE, 2026, content, corrected=False, copy=True),
        t.giver_sign_in_link(PROFILE, URL),
        t.user_sign_in_link(PROFILE, URL),
        *OFFICER_EMAILS,
    ]


HEAD = t.ChainHead(41, "cd" * 32)
CARD = t.MethodView(MethodKind.CARD, CardBrand.VISA, "4242")
OFFICER_EMAILS = [
    t.officer_alert(PROFILE, AlertCode.DEPOSIT_MISMATCH, "po_FAKE1", date(2026, 12, 1), URL, HEAD),
    t.audit_monthly_summary(PROFILE, "2026-11", 12, "ab" * 32, URL, HEAD),
    t.audit_digest(PROFILE, "2026-W49", 12, "ab" * 32, URL, HEAD),
    t.operator_access_notice(PROFILE, 7, URL, HEAD),
]


# --- The wording rules ---------------------------------------------------------------------


def test_every_kind_has_a_version_the_database_accepts() -> None:
    assert set(t.TEMPLATE_VERSIONS) == set(TemplateKind)
    for version in t.TEMPLATE_VERSIONS.values():
        assert re.match(r"^[a-z0-9][a-z0-9._-]{0,99}$", version)
        assert "draft" in version


@pytest.mark.parametrize("rendered", every_rendered(), ids=lambda r: r.subject)
def test_every_email_is_marked_draft_and_plain(rendered: t.Rendered) -> None:
    assert rendered.subject.startswith(t.SUBJECT_PREFIX)
    assert rendered.text.startswith(t.DRAFT_LINE + "\n")
    assert "\n" not in rendered.subject
    assert len(rendered.subject) <= 90
    for dash in DASHES:
        assert dash not in rendered.subject
        assert dash not in rendered.text
    for line in rendered.text.splitlines():
        if not line.startswith("https://") and "https://" not in line:
            assert len(line) <= 110, line


def test_the_template_source_has_no_em_or_en_dash() -> None:
    source = Path(t.__file__).read_text(encoding="utf-8")
    for dash in DASHES:
        assert dash not in source


def test_every_failure_code_and_alert_has_words() -> None:
    assert set(t.FAILURE_WORDS) == set(FailureCode)
    assert set(t.ALERT_WORDS) == set(AlertCode)
    for why, what in t.FAILURE_WORDS.values():
        assert why.endswith(".")
        assert what.endswith(".")
    for title, sentence in t.ALERT_WORDS.values():
        assert title
        assert sentence.endswith(".")


def test_the_profiles_own_display_name_opens_the_receipt_first() -> None:
    """``ChurchProfile.display_name`` (integration; notify shared problem 4) wins over the
    church's ``tenants.display_name``, which wins over the legal name."""
    named = replace(PROFILE, display_name="Grace Chapel")
    assert (
        "Thank you. Grace Chapel received"
        in t.gift_receipt(named, GIFT, URL, display_name="Grace Test Chapel").text
    )


def test_the_receipt_follows_the_plan_draft() -> None:
    text = t.gift_receipt(PROFILE, GIFT, URL, display_name="Grace Test Chapel").text
    # PLAN 4.4 opens with the church's common name; the footer carries the legal name.
    assert "Thank you. Grace Test Chapel received your gift." in text
    assert "Date: December 31, 2026. Amount: $50.00. Fund: General Fund. Paid by: bank." in text
    assert t.RECEIPT_SENTENCE in text
    assert (
        "Test Church 001, 1 Test Street, Testville, TS 00000. "
        "Questions: 555-0100, office001@example.test." in text
    )
    card = t.GiftView(5000, "General Fund", date(2026, 12, 31), MethodKind.CARD)
    assert "Paid by: card." in t.gift_receipt(PROFILE, card, URL, display_name=None).text
    assert (
        "Thank you. Test Church 001 received"
        in t.gift_receipt(PROFILE, card, URL, display_name=" \n").text
    )


def test_a_receipt_never_says_how_it_was_paid_when_it_does_not_know() -> None:
    """Review N15: no "Paid by: online"; a gift with no method is given up, not receipted."""
    unknown = t.GiftView(5000, "General Fund", date(2026, 12, 31), None)
    with pytest.raises(t.RenderProblem) as caught:
        t.gift_receipt(PROFILE, unknown, URL, display_name=None)
    assert (caught.value.code, caught.value.final, caught.value.cancel) == (
        "method_unknown",
        True,
        False,
    )


def test_no_giver_email_is_rendered_before_the_church_profile_is_complete() -> None:
    incomplete = ChurchProfile(legal_name="Test Church 001")
    with pytest.raises(t.RenderProblem) as caught:
        t.gift_receipt(incomplete, GIFT, URL, display_name=None)
    assert caught.value.code == "profile_incomplete"
    assert not caught.value.final
    assert not caught.value.cancel
    for render in (
        lambda: t.gift_failed(incomplete, GIFT, FailureCode.OTHER, URL),
        lambda: t.gift_not_confirmed(incomplete, GIFT, URL),
        lambda: t.gift_skipped(incomplete, SCHEDULE, date(2027, 1, 3), URL),
        lambda: t.schedule_cancelled(incomplete, SCHEDULE, URL),
        lambda: t.statement_email(incomplete, 2026, "x", corrected=False),
        lambda: t.statement_content(
            incomplete, year=2026, giver_name="Test Giver 001", rows=[], corrected=False
        ),
    ):
        with pytest.raises(t.RenderProblem):
            render()


def test_a_receipt_needs_a_succeeded_gift() -> None:
    with pytest.raises(t.RenderProblem) as caught:
        t.gift_receipt(
            PROFILE, t.GiftView(5000, "General Fund", None, MethodKind.CARD), URL, display_name=None
        )
    assert caught.value.code == "gift_not_succeeded"
    assert caught.value.final


def test_a_gift_we_could_not_confirm_is_explained_and_never_retried() -> None:
    text = t.gift_not_confirmed(PROFILE, GIFT, URL).text
    assert (
        "We asked for your gift of $50.00 to General Fund, due December 31, 2026, but could"
        " not confirm it.\nWe do not know whether the money was taken." in text
    )
    assert "We will not try it again, so you are never charged twice for it." in text
    assert URL in text
    undated = t.GiftView(5000, "General Fund", None, MethodKind.CARD)
    assert "to General Fund but could not" in t.gift_not_confirmed(PROFILE, undated, URL).text


def test_a_skipped_gift_says_it_will_not_be_taken_later() -> None:
    text = t.gift_skipped(PROFILE, SCHEDULE, date(2027, 1, 3), URL).text
    assert (
        "Your repeating gift of $50.00 to General Fund for January 3, 2027 was skipped."
        " No money was taken." in text
    )
    assert "It will not be taken later." in text
    assert "Your repeating gift carries on as usual." in text
    later = t.ScheduleView(
        5000, "General Fund", "every week on Sunday", date(2027, 1, 3), date(2027, 1, 10)
    )
    assert "Your next gift is on January 10, 2027." in (
        t.gift_skipped(PROFILE, later, date(2027, 1, 3), URL).text
    )


@pytest.mark.parametrize("rendered", OFFICER_EMAILS, ids=lambda r: r.subject)
def test_every_email_to_officers_shows_the_records_latest_entry(rendered: t.Rendered) -> None:
    """Decision 17: the chain head (number and the first 16 hex digits) on every one."""
    assert (
        "Record check: the latest entry is number 41, fingerprint cdcdcdcdcdcdcdcd. Keep this"
        " email." in rendered.text
    )


def test_the_weekly_digest_carries_the_whole_fingerprint() -> None:
    text = t.audit_digest(PROFILE, "2026-W49", 12, "ab" * 32, URL, HEAD).text
    assert "Week: the week of November 30, 2026." in text
    assert "Latest entry number: 12." in text
    assert f"Latest entry fingerprint: {'ab' * 32}" in text


@pytest.mark.parametrize(("seq", "digest"), [(-1, "ab" * 32), (True, "ab" * 32), (1, "AB" * 32),
                                              (1, "ab" * 31)])  # fmt: skip
def test_a_chain_head_is_a_number_and_a_fingerprint(seq: int, digest: str) -> None:
    with pytest.raises(InvalidInput):
        t.ChainHead(seq, digest)


def test_weeks_in_words() -> None:
    assert t.format_week("2027-W01") == "the week of January 4, 2027"
    for bad in ("2026-W54", "2026-W00", "2026-49", "26-W01"):
        with pytest.raises(InvalidInput):
            t.format_week(bad)


def test_a_failure_notice_says_whether_we_will_try_again() -> None:
    later = t.GiftView(5000, "General Fund", date(2027, 1, 1), MethodKind.CARD, date(2027, 1, 4))
    text = t.gift_failed(PROFILE, later, FailureCode.INSUFFICIENT_FUNDS, URL).text
    assert "Your gift of $50.00 to General Fund, due January 1, 2027, did not go through." in text
    assert "We will try again on January 4, 2027." in text
    assert "There was not enough money in the account." in text
    once = t.GiftView(5000, "General Fund", None, MethodKind.CARD)
    text = t.gift_failed(PROFILE, once, FailureCode.EXPIRED_CARD, URL).text
    assert "Your gift of $50.00 to General Fund did not go through." in text
    assert "We will not try this gift again." in text


def test_the_confirmation_carries_the_authorization_exactly() -> None:
    wording = "Permission For A Repeating Card Gift\nI, Test Giver 001, agree.\n"
    text = t.schedule_confirmation(PROFILE, SCHEDULE, wording, URL, changed=False, method=CARD).text
    start = text.index(t.AUTHORIZATION_START) + len(t.AUTHORIZATION_START) + 1
    end = text.index(t.AUTHORIZATION_END)
    assert text[start:end] == wording
    assert "First gift: January 3, 2027." in text
    # The copy the giver keeps says which card it covers (review, PLAN 4.4).
    assert "Paid with: your Visa card ending in 4242." in text
    changed = t.ScheduleView(
        5000, "General Fund", "every week on Sunday", date(2027, 1, 3), date(2027, 2, 7)
    )
    text = t.schedule_confirmation(PROFILE, changed, wording, URL, changed=True, method=None).text
    assert "Your repeating gift has changed." in text
    assert "Next gift: February 7, 2027." in text
    assert "Paid with" not in text


@pytest.mark.parametrize(
    ("method", "words"),
    [
        (t.MethodView(MethodKind.CARD, CardBrand.VISA, "4242"), "your Visa card ending in 4242"),
        (t.MethodView(MethodKind.CARD, CardBrand.AMEX, "0005"), "your American Express card"),
        (t.MethodView(MethodKind.CARD, None, "4242"), "your card ending in 4242"),
        (t.MethodView(MethodKind.CARD, CardBrand.OTHER, None), "We can no longer use your card."),
        (t.MethodView(MethodKind.BANK, None, "6789"), "your bank account ending in 6789"),
    ],
)
def test_a_blocked_method_is_named_by_brand_and_last_four(method: t.MethodView, words: str) -> None:
    assert words in t.payment_method_blocked(PROFILE, method, FailureCode.OTHER, URL).text


def test_a_church_without_a_name_is_your_church() -> None:
    assert t.church_name(ChurchProfile()) == "your church"
    assert "at your church." in t.giver_sign_in_link(ChurchProfile(), URL).text


# --- Small pieces --------------------------------------------------------------------------


@given(st.integers(min_value=-(10**12), max_value=10**12))
def test_amounts_read_back_exactly(amount: int) -> None:
    text = t.format_cents(amount)
    assert re.match(r"^-?\$\d{1,3}(,\d{3})*\.\d{2}$", text)
    assert int(text.replace("$", "").replace(",", "").replace(".", "")) == amount


@pytest.mark.parametrize("bad", [1.5, True, "100"])
def test_amounts_are_whole_cents(bad: object) -> None:
    with pytest.raises(InvalidInput):
        t.format_cents(bad)  # type: ignore[arg-type]


def test_dates_months_and_ordinals() -> None:
    assert t.format_date(date(2026, 12, 31)) == "December 31, 2026"
    assert t.format_month("2026-01") == "January 2026"
    for bad in ("2026-13", "2026-00", "26-1", "2026-1"):
        with pytest.raises(InvalidInput):
            t.format_month(bad)
    expected = {1: "1st", 2: "2nd", 3: "3rd", 4: "4th", 11: "11th", 12: "12th", 13: "13th",
                21: "21st", 22: "22nd", 23: "23rd", 31: "31st", 111: "111th"}  # fmt: skip
    assert {day: t.ordinal(day) for day in expected} == expected


def test_how_often_in_words() -> None:
    d = t.describe_cadence
    assert d(Cadence.WEEKLY, weekday=7, day_1=None, day_2=None) == "every week on Sunday"
    assert d(Cadence.BIWEEKLY, weekday=1, day_1=None, day_2=None) == "every two weeks on Monday"
    assert d(Cadence.MONTHLY, weekday=None, day_1=1, day_2=None) == "every month on the 1st"
    assert d(Cadence.MONTHLY, weekday=None, day_1=31, day_2=None) == (
        "every month on the 31st (or the last day of a shorter month)"
    )
    assert d(Cadence.SEMIMONTHLY, weekday=None, day_1=1, day_2=15) == (
        "twice a month, on the 1st and the 15th"
    )
    for cadence in Cadence:
        with pytest.raises(InvalidInput):
            d(cadence, weekday=None, day_1=None, day_2=None)


@given(st.text())
def test_data_can_never_add_a_line(value: str) -> None:
    cleaned = t.clean(value)
    assert not any(c in cleaned for c in "\r\n\x00\x7f" + chr(0x2028) + chr(0x2029))


def test_a_fund_name_cannot_forge_a_line_or_a_header() -> None:
    sly = t.GiftView(5000, "General\nAmount: $0.00\r\nBcc: x", date(2026, 1, 1), MethodKind.CARD)
    rendered = t.gift_receipt(PROFILE, sly, URL, display_name="Test\nBcc: y")
    assert "\nAmount: $0.00" not in rendered.text
    assert "\nBcc" not in rendered.text
    assert "Fund: General Amount: $0.00 Bcc: x." in rendered.text


def test_a_givers_name_cannot_forge_a_line_on_a_statement() -> None:
    """Review M11: a name holding a line break could forge a ``Total:`` line."""
    text = t.statement_content(
        PROFILE,
        year=2026,
        giver_name="Test Giver 001\nTotal: $9,999.00 (1 gift).",
        rows=[t.StatementRow(date(2026, 3, 1), 100, "General Fund")],
        corrected=False,
    )
    assert [line for line in text.splitlines() if line.startswith("Total:")] == [
        "Total: $1.00 (1 gift)."
    ]
    assert "For: Test Giver 001 Total: $9,999.00 (1 gift)." in text


# --- Statements ----------------------------------------------------------------------------


def test_a_statement_lists_every_gift_the_total_and_the_required_sentence() -> None:
    rows = [
        t.StatementRow(date(2026, 1, 4), 5000, "General Fund"),
        t.StatementRow(date(2026, 12, 31), 123456, "Building Fund"),
    ]
    text = t.statement_content(
        PROFILE,
        year=2026,
        giver_name="Test Giver 001",
        rows=rows,
        corrected=False,
    )
    assert "Giving statement for 2026" in text
    assert "For: Test Giver 001" in text
    assert "January 4, 2026. $50.00. General Fund." in text
    assert "December 31, 2026. $1,234.56. Building Fund." in text
    assert "Total: $1,284.56 (2 gifts)." in text
    assert t.REQUIRED_SENTENCE in text
    assert "replaces" not in text
    assert "Tax id" not in text


def test_a_corrected_statement_says_so_and_an_empty_one_says_none() -> None:
    profile = ChurchProfile(
        legal_name="Test Church 001",
        address_lines=("1 Test Street",),
        phone="555-0100",
        contact_email="office001@example.test",
        tax_id="12-3456789",
    )
    text = t.statement_content(
        profile, year=2026, giver_name="Test Giver 001", rows=[], corrected=True
    )
    assert text.startswith(t.DRAFT_LINE)
    assert "Corrected giving statement for 2026" in text
    assert "This statement replaces the one we sent before." in text
    assert "None." in text
    assert "Total: $0.00 (0 gifts)." in text
    assert "Tax id: 12-3456789" in text
    assert t.REQUIRED_SENTENCE in text
    one = t.statement_content(
        profile,
        year=2026,
        giver_name="Test Giver 001",
        rows=[t.StatementRow(date(2026, 3, 1), 100, "General Fund")],
        corrected=False,
    )
    assert "Total: $1.00 (1 gift)." in one


@given(
    st.lists(
        st.tuples(st.dates(date(2026, 1, 1), date(2026, 12, 31)), st.integers(1, 10**9)),
        max_size=120,
    )
)
def test_a_statement_total_is_the_sum_of_its_lines(gifts: list[tuple[date, int]]) -> None:
    rows = [t.StatementRow(day, amount, "General Fund") for day, amount in gifts]
    text = t.statement_content(
        PROFILE, year=2026, giver_name="Test Giver 001", rows=rows, corrected=False
    )
    total = sum(amount for _, amount in gifts)
    assert f"Total: {t.format_cents(total)} (" in text
    assert text.count(". General Fund.") == len(gifts)
    assert text == t.statement_content(
        PROFILE, year=2026, giver_name="Test Giver 001", rows=rows, corrected=False
    )


def test_the_statement_email_is_the_statement_byte_for_byte() -> None:
    content = "DRAFT: x\nanything\n"
    rendered = t.statement_email(PROFILE, 2026, content, corrected=True)
    assert rendered.text == content
    assert rendered.subject == "[DRAFT] Corrected: your 2026 giving statement from Test Church 001"
    copy = t.statement_email(PROFILE, 2026, content, corrected=True, copy=True)
    assert copy.text == content
    assert copy.subject == "[DRAFT] A copy of your 2026 giving statement from Test Church 001"


def test_a_switch_subject_in_words_or_none() -> None:
    """Fix B item 6: ``ops.switches`` writes ``switch.way.who``; anything else is left to the
    generic sentence."""
    from giving.notify.templates import switch_sentence

    assert switch_sentence("giving.off.officer") == (
        "An officer turned giving off: the church takes no new gifts."
    )
    for odd in ("mail", "mail.off", "mail.sideways.operator", "mail.off.someone", "a.b.c.d"):
        assert switch_sentence(odd) is None
