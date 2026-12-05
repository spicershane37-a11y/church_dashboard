# SPDX-License-Identifier: AGPL-3.0-or-later
"""The nonprofit rate check as pure rules (PLAN part 3.2; BUILD P08).

No database, no clock: ``service`` reads the ``rate_check`` row, calls ``judge`` and writes
back what it returns. Kept apart so every rule can be tested over all inputs.

The rules:

* Only a **clean** card gift is judged: it succeeded, it is a card, a US Visa, Mastercard
  or Discover card, in US dollars (the only currency this program accepts), and its fee is
  known. American Express, international cards and bank gifts are never judged: their
  prices differ, so they say nothing about the nonprofit card rate.
* **A zero fee is never read as free** (PLAN 3.2 "The fee may read zero"). A fee of zero, or
  a payment whose fees are billed separately, is not judged at all: it neither counts
  towards verification nor raises the alarm.
* A fee that is not known yet (``fee_cents is None``, it can arrive late) is not judged; the
  ``charge.updated`` event brings it later.
* The expected fee is ``core.money.fee_for`` at the entered rate: Stripe's rounding, half a
  cent up. Equal to the cent is a match; anything else is a mismatch.
* A payment created before the day the processor approved the rate is not judged.
* Two clean matches **in a row**, from **two different payments**, verify the rate. A
  mismatch at any time while approved or verified raises the alarm (``mismatch``), resets
  the count and is remembered (when, which payment). Nothing leaves ``mismatch`` except a new
  decision by an officer (``record_rate_decision``).
* Two different payments: the schema keeps a count, not the payments counted (see the
  hand-back, "Contract problems"). A match therefore counts only if its payment was created
  **after** the rate check last changed (``changed_at``), and a counted match moves
  ``changed_at`` to at least that payment's creation time. The same payment seen twice (a
  repeated ``charge.updated``) can then never count twice; the price is that a payment
  created before an earlier count was written is not counted (verification waits for the
  next gift), which only ever delays verification.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime
from enum import StrEnum
from typing import Final

from giving.contracts.provider import CardBrand, MethodKind, PaymentState, PaymentStatus
from giving.contracts.settings import FeeRate
from giving.contracts.states import RATE_CHECK_CLEAN_MATCHES_TO_VERIFY, RateState
from giving.core.clock import local_date
from giving.core.errors import InvalidInput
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


@dataclass(frozen=True, slots=True)
class Outcome:
    """The row to write back (``None``: write nothing) and the judgement made."""

    judgement: Judgement
    row: RateRow | None = None

    @property
    def raises_alarm(self) -> bool:
        return self.judgement is Judgement.MISMATCH


def is_clean(payment: PaymentState) -> bool:
    """A gift the rate check may judge (PLAN 3.2 step 2), ignoring its fee."""
    return (
        payment.status is PaymentStatus.SUCCEEDED
        and payment.method_kind is MethodKind.CARD
        and payment.card_brand in CLEAN_BRANDS
        and payment.card_country == CLEAN_COUNTRY
        and payment.currency == "usd"
    )


def expected_fee(amount: Cents, rate: FeeRate) -> Cents:
    """The fee the processor takes on ``amount`` at ``rate`` (half a cent rounds up)."""
    return fee_for(amount, rate.pct, rate.fixed, rate.cap)


def judge(row: RateRow, payment: PaymentState, *, at: datetime, zone: str) -> Outcome:
    """Judge one observed payment and say what the ``rate_check`` row becomes."""
    if row.state not in JUDGED_STATES or row.entered is None or not is_clean(payment):
        return Outcome(Judgement.NOT_JUDGED)
    if row.approved_on is not None and local_date(payment.created_at, zone) < row.approved_on:
        return Outcome(Judgement.NOT_JUDGED)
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
    if row.state is RateState.VERIFIED or payment.created_at <= row.changed_at:
        # Already verified, or a payment that may already have been counted: nothing to
        # write (see the module docstring on counting two different payments).
        return Outcome(Judgement.MATCH)
    count = row.clean_match_count + 1
    verified = count >= RATE_CHECK_CLEAN_MATCHES_TO_VERIFY
    return Outcome(
        Judgement.MATCH,
        replace(
            row,
            state=RateState.VERIFIED if verified else row.state,
            verified_on=local_date(at, zone) if verified else None,
            clean_match_count=count,
            changed_at=max(at, payment.created_at),
        ),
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
