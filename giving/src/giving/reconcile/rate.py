# SPDX-License-Identifier: AGPL-3.0-or-later
"""The nonprofit rate check as pure rules (PLAN part 3.2; BUILD P08; decision 9).

No database, no clock: ``service`` reads the ``rate_check`` row **locked**
(``select ... for update``, decision 9), calls ``judge`` and writes back what it returns.
Kept apart so every rule can be tested over all inputs.

The rules:

* Only a **clean** card gift is judged: it succeeded, it is a card, a US Visa, Mastercard
  or Discover card, in US dollars (the only currency this program accepts), of at least
  ``RATE_CHECK_MIN_CENTS`` (decision 9), and its fee is known. American Express,
  international cards and bank gifts are never judged: their prices differ, so they say
  nothing about the nonprofit card rate.
* **A gift whose fee is the same at both rates is not judged** (review F9): at 50 cents
  2.9% + 30 and 2.2% + 30 both give 31, so such a fee cannot tell the rates apart.
* **A zero fee is never read as free** (PLAN 3.2 "The fee may read zero"). A fee of zero, or
  a payment whose fees are billed separately, is not judged at all: it neither counts
  towards verification nor raises the alarm.
* A fee that is not known yet (``fee_cents is None``, it can arrive late) is not judged; the
  ``charge.updated`` event brings it later.
* The expected fee is ``core.money.fee_for`` at the entered rate: Stripe's rounding, half a
  cent up. Equal to the cent is a match; anything else is a mismatch.
* A payment made **on or before** the day the processor approved the rate (in the church's
  time zone) is not judged (review F10): the switch may take effect during that day.
* Two clean matches **in a row**, from **two different payments**, verify the rate. Each
  payment counts once: ``service`` inserts it into ``rate_check_payments`` and counts it
  only when the row is new (contract-gaps 32). A mismatch at any time while approved or
  verified raises the alarm (``mismatch``), resets the count and is remembered (when, which
  payment). Nothing leaves ``mismatch`` except a new decision by an officer
  (``record_rate_decision``).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime
from enum import StrEnum
from typing import Final

from giving.contracts.provider import CardBrand, MethodKind, PaymentState, PaymentStatus
from giving.contracts.reconcile import RATE_CHECK_MIN_CENTS
from giving.contracts.settings import FeeRate
from giving.contracts.states import RATE_CHECK_CLEAN_MATCHES_TO_VERIFY, RateState
from giving.core.clock import local_date
from giving.core.errors import Conflict, InvalidInput
from giving.core.money import Cents, fee_for

CLEAN_BRANDS: Final = frozenset({CardBrand.VISA, CardBrand.MASTERCARD, CardBrand.DISCOVER})
"""PLAN 3.2: "a US Visa, Mastercard or Discover card"."""

CLEAN_COUNTRY: Final = "US"

JUDGED_STATES: Final = frozenset({RateState.CHURCH_SAYS_APPROVED, RateState.VERIFIED})
"""States in which a clean gift is judged. In ``mismatch`` the alarm stands until an officer
records a new decision; before approval there is no rate to compare with."""


class Judgement(StrEnum):
    """What one observed payment says about the entered rate."""

    NOT_JUDGED = "not_judged"  # not a clean gift, or nothing to compare with
    FEE_NOT_KNOWN = "fee_not_known"  # the fee has not arrived yet
    FEE_BILLED_SEPARATELY = "fee_billed_separately"  # zero here; never read as free
    MATCH = "match"
    MISMATCH = "mismatch"


@dataclass(frozen=True, slots=True)
class RateRow:
    """The ``rate_check`` row, as the rules need it."""

    state: RateState
    entered: FeeRate | None
    approved_on: date | None
    verified_on: date | None
    clean_match_count: int
    last_mismatch_at: datetime | None
    last_mismatch_payment_ref: str | None
    changed_at: datetime  # rate_check.updated_at
    applied_on: date | None = None
    last_counted_payment_ref: str | None = None


@dataclass(frozen=True, slots=True)
class Outcome:
    """The row to write back (``None``: write nothing) and the judgement made.

    ``counts``: a match that counts towards verification **if** its payment has not been
    counted before; ``service`` writes ``row`` only once ``rate_check_payments`` took it."""

    judgement: Judgement
    row: RateRow | None = None
    counts: bool = False

    @property
    def raises_alarm(self) -> bool:
        return self.judgement is Judgement.MISMATCH


def is_clean(payment: PaymentState) -> bool:
    """A gift the rate check may judge (PLAN 3.2 step 2; decision 9), ignoring its fee."""
    return (
        payment.status is PaymentStatus.SUCCEEDED
        and payment.method_kind is MethodKind.CARD
        and payment.card_brand in CLEAN_BRANDS
        and payment.card_country == CLEAN_COUNTRY
        and payment.currency == "usd"
        and payment.amount_cents >= RATE_CHECK_MIN_CENTS
    )


def expected_fee(amount: Cents, rate: FeeRate) -> Cents:
    """The fee the processor takes on ``amount`` at ``rate`` (half a cent rounds up)."""
    return fee_for(amount, rate.pct, rate.fixed, rate.cap)


def judge(
    row: RateRow, payment: PaymentState, *, standard: FeeRate, at: datetime, zone: str
) -> Outcome:
    """Judge one observed payment and say what the ``rate_check`` row becomes.
    ``standard``: the church's standard card rate (``FeeRates.card``)."""
    if row.state not in JUDGED_STATES or row.entered is None or not is_clean(payment):
        return Outcome(Judgement.NOT_JUDGED)
    if row.approved_on is not None and local_date(payment.created_at, zone) <= row.approved_on:
        return Outcome(Judgement.NOT_JUDGED)
    if expected_fee(payment.amount_cents, row.entered) == expected_fee(
        payment.amount_cents, standard
    ):
        return Outcome(Judgement.NOT_JUDGED)  # this fee cannot tell the rates apart
    if payment.fee_billed_separately or payment.fee_cents == 0:
        return Outcome(Judgement.FEE_BILLED_SEPARATELY)
    if payment.fee_cents is None:
        return Outcome(Judgement.FEE_NOT_KNOWN)
    if payment.fee_cents != expected_fee(payment.amount_cents, row.entered):
        return Outcome(
            Judgement.MISMATCH,
            replace(
                row,
                state=RateState.MISMATCH,
                verified_on=None,
                clean_match_count=0,
                last_mismatch_at=at,
                last_mismatch_payment_ref=payment.payment_ref,
                changed_at=at,
            ),
        )
    if row.state is RateState.VERIFIED:
        return Outcome(Judgement.MATCH)  # already verified: nothing to write
    count = row.clean_match_count + 1
    verified = count >= RATE_CHECK_CLEAN_MATCHES_TO_VERIFY
    return Outcome(
        Judgement.MATCH,
        replace(
            row,
            state=RateState.VERIFIED if verified else row.state,
            verified_on=local_date(at, zone) if verified else None,
            clean_match_count=count,
            last_counted_payment_ref=payment.payment_ref,
            changed_at=at,
        ),
        counts=True,
    )


def decide(
    row: RateRow, *, entered: FeeRate, approved_on: date, at: datetime, zone: str
) -> RateRow:
    """The officer pressed "Stripe said yes" (PLAN 3.2 step 1): start judging again.

    Refuses a rate with a cap (card prices have none, and ``rate_check`` cannot store one)
    and an approval dated after today in the church's time zone.
    """
    if entered.cap is not None:
        raise InvalidInput("a card rate has no cap")
    if approved_on > local_date(at, zone):
        raise InvalidInput("the approval date cannot be in the future")
    return replace(
        row,
        state=RateState.CHURCH_SAYS_APPROVED,
        entered=entered,
        approved_on=approved_on,
        verified_on=None,
        clean_match_count=0,
        changed_at=at,
    )


def applied(row: RateRow, *, applied_on: date, at: datetime, zone: str) -> RateRow:
    """The officer applied for the nonprofit rate (contract-gaps 35): ``not_applied ->
    applied``. Refuses (``Conflict``) from any other state and (``InvalidInput``) a date
    after today in the church's time zone."""
    if row.state is not RateState.NOT_APPLIED:
        raise Conflict("the nonprofit rate has already been applied for")
    if applied_on > local_date(at, zone):
        raise InvalidInput("the application date cannot be in the future")
    return replace(row, state=RateState.APPLIED, applied_on=applied_on, changed_at=at)
