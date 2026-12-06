# SPDX-License-Identifier: AGPL-3.0-or-later
"""The authorization wording, the request rules and the return addresses."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from giving.checkout.rules import authorization_kind, page_description, schedule_anchors
from giving.checkout.service import HttpsReturnUrls
from giving.checkout.wording import (
    DRAFT_LINE,
    AuthorizationTerms,
    describe_cadence,
    format_cents,
    format_date,
    ordinal,
    render_authorization,
)
from giving.contracts.ledger import AuthorizationKind, Cadence
from giving.contracts.provider import MethodKind
from giving.contracts.scheduler import RETRY_EXPIRES_AFTER, RETRY_RULES
from giving.contracts.states import TenantStatus
from giving.contracts.tenancy import TenantRecord
from giving.core.errors import InvalidInput
from giving.core.ids import TenantId, new_uuid
from giving.core.money import Cents
from giving.scheduler.calendar import due_dates
from tests.conftest import EPOCH

TERMS = AuthorizationTerms(
    kind=AuthorizationKind.RECURRING_BANK,
    giver_name="Test Giver 001",
    church_name="Test Church 001",
    church_phone="555-0100",
    fund_name="General Fund",
    amount_cents=Cents(10_000),
    fee_cover_cents=Cents(81),
    cadence=Cadence.WEEKLY,
    start_date=date(2026, 12, 6),
    anchor_weekday=7,
    anchor_day_1=None,
    anchor_day_2=None,
    accepted_on=date(2026, 12, 1),
)


def test_the_bank_wording_says_exactly_what_was_agreed() -> None:
    text = render_authorization(TERMS)
    assert text == (
        f"{DRAFT_LINE}\n"
        "Permission For A Repeating Bank Gift\n"
        "I, Test Giver 001, give Test Church 001 permission to take $100.81 from the bank"
        " account I choose on the next page, every week on Sunday, starting December 6, 2026,"
        " until I stop it.\n"
        "Each time, $100.00 is my gift to the General Fund and $0.81 is the amount I chose"
        " to add to pay the payment processor's fee, so the church receives about my full"
        " gift.\n"
        "If a date falls on a weekend or holiday, the gift may be taken the next business"
        " day.\n"
        "If a gift does not go through because there is not enough money in the account, the"
        " church will email me. It may try it up to two more times, within 10 days of the date"
        " it was due. Then it will stop trying.\n"
        "If the church ever needs to change the amount or the date, it will tell me in writing"
        " first: 10 days ahead for the amount, 7 days ahead for the date.\n"
        "To stop or change this gift: use the Manage My Giving link in any email from the"
        " church, or call 555-0100. Please do this at least 3 business days before the next"
        " gift. I can also ask my bank to stop a payment.\n"
        "I own this account or am allowed to use it.\n"
        'Today is December 1, 2026. By pressing the button "I agree. Continue to the payment'
        ' page", I am signing this. A copy will be emailed to me. I can ask for a paper copy.\n'
    )


def test_the_retry_wording_matches_the_schedulers_rules() -> None:
    """Lead decision at the integration: every permission that mentions retries says 10 days,
    which is the scheduler's own cap, and the number of tries is the rule's."""
    assert timedelta(days=10) == RETRY_EXPIRES_AFTER
    words = {1: "one more time", 2: "two more times", 3: "three more times"}
    for kind, method in (
        (AuthorizationKind.RECURRING_BANK, MethodKind.BANK),
        (AuthorizationKind.RECURRING_CARD, MethodKind.CARD),
    ):
        text = render_authorization(replace(TERMS, kind=kind, fee_cover_cents=Cents(0)))
        assert "within 10 days of the date it was due" in text
        assert f"up to {words[RETRY_RULES[method].max_retries]}" in text
        assert "\u2014" not in text  # plain words, no em dash
        assert "DRAFT" in text


def test_the_card_wording_says_exactly_what_was_agreed() -> None:
    terms = replace(
        TERMS,
        kind=AuthorizationKind.RECURRING_CARD,
        fee_cover_cents=Cents(0),
        cadence=Cadence.MONTHLY,
        anchor_weekday=None,
        anchor_day_1=31,
        start_date=date(2027, 1, 31),
    )
    assert render_authorization(terms) == (
        f"{DRAFT_LINE}\n"
        "Permission For A Repeating Card Gift\n"
        "I, Test Giver 001, give Test Church 001, 555-0100, permission to charge the card I"
        " choose on the next page, or the card that replaces it, $100.00 every month on the"
        " 31st (or the last day of a shorter month), starting January 31, 2027, until I stop"
        " it.\n"
        "Each gift goes to the General Fund.\n"
        "To stop: use the Manage My Giving link in any receipt, or call 555-0100.\n"
        "If a charge does not go through, the church will email me. For some reasons, such as"
        " a temporary decline, it may try the charge up to three more times, within 10 days of"
        " the date it was due. Then it will stop trying.\n"
        'Today is December 1, 2026. By pressing the button "I agree. Continue to the payment'
        ' page", I agree. I will get a receipt after each gift.\n'
    )


def test_the_same_terms_always_give_the_same_bytes() -> None:
    assert render_authorization(TERMS).encode() == render_authorization(replace(TERMS)).encode()
    assert repr(TERMS) == "AuthorizationTerms(kind=recurring_bank, <hidden>)"


def test_there_is_no_wording_for_kinds_this_build_does_not_record() -> None:
    for kind in (AuthorizationKind.ONE_TIME_BANK, AuthorizationKind.SAVED_BANK):
        with pytest.raises(InvalidInput):
            render_authorization(replace(TERMS, kind=kind))


@pytest.mark.parametrize(
    "change",
    [
        {"giver_name": ""},
        {"giver_name": "Test Giver 001\nI also agree to anything"},
        {"church_name": " Test Church 001"},
        {"fund_name": "General\tFund"},
        {"church_phone": ""},
        {"amount_cents": Cents(0)},
        {"fee_cover_cents": Cents(10_001)},
        {"fee_cover_cents": Cents(-1)},
    ],
)
def test_terms_that_could_mislead_are_refused(change: dict[str, object]) -> None:
    with pytest.raises(InvalidInput):
        render_authorization(replace(TERMS, **change))  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("cadence", "anchors", "words"),
    [
        (Cadence.WEEKLY, (1, None, None), "every week on Monday"),
        (Cadence.BIWEEKLY, (5, None, None), "every two weeks on Friday"),
        (Cadence.MONTHLY, (None, 1, None), "every month on the 1st"),
        (Cadence.MONTHLY, (None, 28, None), "every month on the 28th"),
        (
            Cadence.SEMIMONTHLY,
            (None, 15, 30),
            "twice a month, on the 15th and the 30th (or the last day of a shorter month)",
        ),
    ],
)
def test_cadences_are_described_plainly(
    cadence: Cadence, anchors: tuple[int | None, int | None, int | None], words: str
) -> None:
    weekday, day_1, day_2 = anchors
    got = describe_cadence(cadence, anchor_weekday=weekday, anchor_day_1=day_1, anchor_day_2=day_2)
    assert got == words


@pytest.mark.parametrize(
    ("cadence", "anchors"),
    [
        (Cadence.WEEKLY, (None, None, None)),
        (Cadence.WEEKLY, (8, None, None)),
        (Cadence.MONTHLY, (None, None, None)),
        (Cadence.MONTHLY, (None, 32, None)),
        (Cadence.SEMIMONTHLY, (None, 15, None)),
        (Cadence.SEMIMONTHLY, (None, 15, 15)),
        (Cadence.SEMIMONTHLY, (None, 15, 32)),
    ],
)
def test_impossible_anchors_are_refused(
    cadence: Cadence, anchors: tuple[int | None, int | None, int | None]
) -> None:
    weekday, day_1, day_2 = anchors
    with pytest.raises(InvalidInput):
        describe_cadence(cadence, anchor_weekday=weekday, anchor_day_1=day_1, anchor_day_2=day_2)


@pytest.mark.parametrize(
    ("day", "word"),
    [(1, "1st"), (2, "2nd"), (3, "3rd"), (4, "4th"), (11, "11th"), (12, "12th"), (13, "13th"),
     (21, "21st"), (22, "22nd"), (23, "23rd"), (30, "30th"), (31, "31st"), (111, "111th")],
)  # fmt: skip
def test_ordinals(day: int, word: str) -> None:
    assert ordinal(day) == word


@given(st.integers(min_value=0, max_value=10**12))
def test_cents_are_written_exactly(amount: int) -> None:
    text = format_cents(amount)
    dollars, cents_part = text[1:].replace(",", "").split(".")
    assert int(dollars) * 100 + int(cents_part) == amount
    assert text.startswith("$")
    assert len(cents_part) == 2


@pytest.mark.parametrize("bad", [-1, True])
def test_bad_amounts_cannot_be_written(bad: int) -> None:
    with pytest.raises(InvalidInput):
        format_cents(bad)


def test_dates_are_written_the_same_everywhere() -> None:
    assert format_date(date(2027, 2, 28)) == "February 28, 2027"


@given(st.dates(min_value=date(2026, 1, 1), max_value=date(2030, 12, 31)), st.sampled_from(Cadence))
def test_a_schedules_anchors_always_include_its_start_date(start: date, cadence: Cadence) -> None:
    anchors = schedule_anchors(cadence, start)
    if cadence in {Cadence.WEEKLY, Cadence.BIWEEKLY}:
        assert anchors.weekday == start.isoweekday()
        assert anchors.day_1 is None
    elif cadence is Cadence.MONTHLY:
        assert anchors.day_1 == start.day
        assert anchors.weekday is None
        assert anchors.day_2 is None
    else:
        assert anchors.day_1 is not None
        assert anchors.day_2 is not None
        assert 1 <= anchors.day_1 < anchors.day_2 <= 31
        assert start.day in {anchors.day_1, anchors.day_2}
        assert anchors.day_2 - anchors.day_1 == 15
    describe_cadence(
        cadence,
        anchor_weekday=anchors.weekday,
        anchor_day_1=anchors.day_1,
        anchor_day_2=anchors.day_2,
    )


@given(
    st.dates(min_value=date(2026, 1, 1), max_value=date(2030, 12, 31)),
    st.sampled_from([Cadence.MONTHLY, Cadence.SEMIMONTHLY]),
)
def test_the_start_date_is_a_due_date_of_the_rule_p06_charges_by(
    start: date, cadence: Cadence
) -> None:
    """Contract-gaps 90, review scheduler L3: P06's own calendar, run from a rule that began
    long before, falls due on the start date (so no start date is off the rule)."""
    anchors = schedule_anchors(cadence, start)
    found = list(
        due_dates(
            cadence,
            start_date=date(2025, 1, 1),
            anchor_weekday=None,
            anchor_day_1=anchors.day_1,
            anchor_day_2=anchors.day_2,
            first_after=start - timedelta(days=1),
            through=start,
        )
    )
    assert found == [start]


@pytest.mark.parametrize("bad", ["\u0085", "\u2028", "\u2029", "\u202e", "\u200f", "\x9b"])
def test_wording_refuses_breaks_and_direction_marks_in_any_name(bad: str) -> None:
    """Review F10: Unicode categories Cc, Cf, Zl and Zp never reach the sealed text."""
    for label in ("giver_name", "church_name", "fund_name", "church_phone"):
        with pytest.raises(InvalidInput):
            render_authorization(replace(TERMS, **{label: f"Test{bad}001"}))  # type: ignore[arg-type]


def test_a_change_is_worded_without_a_name() -> None:
    text = render_authorization(replace(TERMS, giver_name=None))
    assert "I give Test Church 001 permission" in text
    card = render_authorization(
        replace(TERMS, giver_name=None, kind=AuthorizationKind.RECURRING_CARD)
    )
    assert "I give Test Church 001, 555-0100, permission" in card


def test_each_method_has_its_own_authorization_kind() -> None:
    assert authorization_kind(MethodKind.BANK) is AuthorizationKind.RECURRING_BANK
    assert authorization_kind(MethodKind.CARD) is AuthorizationKind.RECURRING_CARD
    assert page_description(" General Fund ") == "Gift to General Fund"


def test_return_addresses_are_https_on_our_own_site() -> None:
    tenant = TenantRecord(
        id=TenantId(new_uuid()), slug="test-church-001", display_name="Test Church 001",
        status=TenantStatus.ACTIVE, created_at=EPOCH,
    )  # fmt: skip
    urls = HttpsReturnUrls("https://giving.example.test")
    assert urls(tenant, "abc") == (
        "https://giving.example.test/c/test-church-001/give/return/abc"
        "?session_id={CHECKOUT_SESSION_ID}",
        "https://giving.example.test/c/test-church-001/give/cancelled/abc",
    )


@pytest.mark.parametrize(
    "base",
    [
        "http://giving.example.test",
        "https://giving.example.test/",
        "https://giving.example.test?next=x",
        "https://giving.example.test#x",
        "https://giving example.test",
        "javascript:alert(1)",
    ],
)
def test_bad_public_addresses_are_refused(base: str) -> None:
    with pytest.raises(InvalidInput):
        HttpsReturnUrls(base)


def test_a_fund_not_named_fund_gets_the_word_once() -> None:
    terms = replace(TERMS, fund_name="Building", fee_cover_cents=Cents(0))
    assert "Each gift goes to the Building fund.\n" in render_authorization(terms)
