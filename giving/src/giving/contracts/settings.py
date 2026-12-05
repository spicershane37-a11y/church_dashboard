# SPDX-License-Identifier: AGPL-3.0-or-later
"""A church's settings as typed values (decision D26; review finding B2).

``tenant_settings`` keeps five JSON objects. Each has exactly one type here, written with
``to_json`` and read with ``from_json``; each JSON object carries ``"version": 1`` so a later
shape can be told apart. ``from_json`` refuses unknown keys, missing keys and wrong types, so
a setting is validated every time it is read as well as when it is written. The database
also checks the parts it can (the ``version`` key, the limits, the small-group floor).

=================  ===========================  =========================================
column             type                         written by / read by
=================  ===========================  =========================================
``profile``        ``ChurchProfile``            P01 / P11 (receipts, statements), P05
``policy``         ``contracts.authz.ChurchPolicy``  P01 / P10
``features``       ``Features``                 P01 / P05, P06, I1
``fee_rates``      ``FeeRates``                 P01 / P05 (cover the fee), P08
``limits``         ``Limits``                   P01 / P05, P06
=================  ===========================  =========================================

The **verified nonprofit rate is not a setting**: it lives in ``rate_check``
(``expected_card_pct_bp``, ``expected_card_fixed_cents``) and is read as ``RateCheck``. The
one function that chooses the rate for a gift is ``fee_rate_for``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Final

from giving.contracts.ledger import Cadence
from giving.contracts.provider import Funding, MethodKind
from giving.contracts.states import RateState
from giving.core.errors import InvalidInput
from giving.core.money import BasisPoints, Cents, basis_points, cents, gross_up

SETTINGS_JSON_VERSION: Final = 1
"""The ``"version"`` every settings JSON object carries today."""

MAX_GIFT_CEILING_CENTS: Final = 100_000_000
"""No church may set a single-gift maximum or daily ceiling above $1,000,000."""


def _object(data: Mapping[str, object], name: str, keys: frozenset[str]) -> None:
    if data.get("version") != SETTINGS_JSON_VERSION:
        raise InvalidInput(f"{name}: unknown or missing version")
    unknown = set(data) - keys - {"version"}
    missing = keys - set(data)
    if unknown or missing:
        raise InvalidInput(f"{name}: unexpected or missing keys")


def _bool(data: Mapping[str, object], key: str, name: str) -> bool:
    value = data[key]
    if not isinstance(value, bool):
        raise InvalidInput(f"{name}.{key} must be true or false")
    return value


def _int(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise InvalidInput(f"{label} must be a whole number")
    return value


def _text(value: object, label: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise InvalidInput(f"{label} must be text or null")
    return value


# --- Fee rates ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FeeRate:
    """One processor price: ``pct`` basis points of the total plus ``fixed`` cents, the whole
    fee limited to ``cap`` when there is one (``core.money.fee_for``)."""

    pct: BasisPoints
    fixed: Cents
    cap: Cents | None = None

    def __post_init__(self) -> None:
        basis_points(self.pct)
        cents(self.fixed)
        if self.cap is not None:
            cents(self.cap)

    def to_json(self) -> dict[str, int | None]:
        return {"pct_bp": self.pct, "fixed_cents": self.fixed, "cap_cents": self.cap}

    @classmethod
    def from_json(cls, data: object, label: str) -> FeeRate:
        if not isinstance(data, Mapping) or set(data) != {"pct_bp", "fixed_cents", "cap_cents"}:
            raise InvalidInput(f"{label} must have pct_bp, fixed_cents and cap_cents")
        cap = data["cap_cents"]
        return cls(
            pct=BasisPoints(_int(data["pct_bp"], label)),
            fixed=Cents(_int(data["fixed_cents"], label)),
            cap=None if cap is None else Cents(_int(cap, label)),
        )


STANDARD_CARD_RATE: Final = FeeRate(BasisPoints(290), Cents(30))
"""Stripe's published US card price: 2.9% + 30 cents (PLAN part 3.2)."""
STANDARD_BANK_RATE: Final = FeeRate(BasisPoints(80), Cents(0), Cents(500))
"""Stripe's published US bank debit price: 0.8%, capped at $5.00."""


MAX_CARD_PCT_BP: Final = 500
MAX_CARD_FIXED_CENTS: Final = 100
MAX_BANK_PCT_BP: Final = 200
MAX_BANK_CAP_CENTS: Final = 1000


@dataclass(frozen=True, slots=True)
class FeeRates:
    """The processor's standard prices for this church (``tenant_settings.fee_rates``).

    **Limits (decision 10; review tenancy T3):** card percent at most ``MAX_CARD_PCT_BP``
    (5%), card fixed at most ``MAX_CARD_FIXED_CENTS`` (100 cents), bank percent at most
    ``MAX_BANK_PCT_BP`` (2%), bank cap at most ``MAX_BANK_CAP_CENTS`` (1,000 cents). Refused
    above that, here and by the database (migration 0002); the same limits bound the
    nonprofit rate an officer enters.

    These are the rates "cover the fee" uses until the nonprofit rate is verified
    (PLAN 3.2 item 4), and always for bank gifts. A church edits them only if its processor
    account has different published pricing.
    """

    card: FeeRate = STANDARD_CARD_RATE
    bank: FeeRate = STANDARD_BANK_RATE

    def __post_init__(self) -> None:
        if self.card.pct > MAX_CARD_PCT_BP or self.card.fixed > MAX_CARD_FIXED_CENTS:
            raise InvalidInput("a card rate above 5% plus 100 cents is refused")
        if self.bank.pct > MAX_BANK_PCT_BP or (
            self.bank.cap is not None and self.bank.cap > MAX_BANK_CAP_CENTS
        ):
            raise InvalidInput("a bank rate above 2%, or capped above 1,000 cents, is refused")

    def to_json(self) -> dict[str, object]:
        return {
            "version": SETTINGS_JSON_VERSION,
            "card": self.card.to_json(),
            "bank": self.bank.to_json(),
        }

    @classmethod
    def from_json(cls, data: Mapping[str, object]) -> FeeRates:
        _object(data, "fee_rates", frozenset({"card", "bank"}))
        return cls(
            card=FeeRate.from_json(data["card"], "fee_rates.card"),
            bank=FeeRate.from_json(data["bank"], "fee_rates.bank"),
        )


@dataclass(frozen=True, slots=True)
class RateCheck:
    """The nonprofit rate state (``rate_check`` row; PLAN part 3.2), as the fee code needs it.

    ``entered_card_rate`` is the rate the officer entered from the processor's email
    (``expected_card_pct_bp``, ``expected_card_fixed_cents``): present in the states
    ``church_says_approved``, ``verified`` and ``mismatch``, absent otherwise (the database
    checks the same). Only ``verified`` makes it the rate used.
    """

    state: RateState
    entered_card_rate: FeeRate | None = None

    def __post_init__(self) -> None:
        needs_rate = self.state in {
            RateState.CHURCH_SAYS_APPROVED,
            RateState.VERIFIED,
            RateState.MISMATCH,
        }
        if needs_rate != (self.entered_card_rate is not None):
            raise InvalidInput("an entered card rate goes with exactly the approved states")


def fee_rate_for(
    method: MethodKind, funding: Funding | None, settings: FeeRates, rate_check: RateCheck
) -> FeeRate:
    """The rate "cover the fee" uses for a gift by ``method`` (PLAN 4.3 and 3.2 item 4).

    * Bank: ``settings.bank`` (the nonprofit program does not change bank pricing).
    * Card: the entered nonprofit card rate **only when** ``rate_check.state`` is
      ``verified``; in every other state, including ``mismatch``, ``settings.card``.

    ``funding`` (debit, credit, unknown, or ``None`` before the giver has chosen a card) does
    not change the rate today. It is part of the signature so that a debit-card price can
    be added to ``FeeRates`` later (as JSON version 2) without changing any caller.
    """
    del funding  # see the docstring: no funding-specific price exists yet
    if method is MethodKind.BANK:
        return settings.bank
    if rate_check.state is RateState.VERIFIED and rate_check.entered_card_rate is not None:
        return rate_check.entered_card_rate
    return settings.card


def fee_cover_cents(amount: Cents, rate: FeeRate) -> Cents:
    """The extra a giver adds to cover the fee on a gift of ``amount`` at ``rate``: the
    smallest extra such that the church nets at least ``amount`` (``core.money.gross_up``).
    Stored as ``gifts.fee_cover_cents`` together with the rate (``gifts.fee_rate_*``)."""
    return Cents(gross_up(amount, rate.pct, rate.fixed, rate.cap) - amount)


# --- Features -------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Features:
    """What the church offers (``tenant_settings.features``). Defaults: everything on.

    At least one of ``card`` and ``bank`` must be on. ``recurring`` needs at least one
    cadence. Turning a feature off stops new gifts of that kind; it does not cancel existing
    schedules (that is ``tenant_settings.recurring_paused`` or a schedule change).
    """

    one_time: bool = True
    recurring: bool = True
    card: bool = True
    bank: bool = True
    cover_fee: bool = True
    cadences: frozenset[Cadence] = field(default_factory=lambda: frozenset(Cadence))

    def __post_init__(self) -> None:
        if not (self.card or self.bank):
            raise InvalidInput("features: at least one of card and bank must be on")
        if self.recurring and not self.cadences:
            raise InvalidInput("features: recurring giving needs at least one cadence")

    def method_kinds(self) -> tuple[MethodKind, ...]:
        """The methods offered, bank first (PLAN 4.1)."""
        kinds = ((MethodKind.BANK, self.bank), (MethodKind.CARD, self.card))
        return tuple(kind for kind, on in kinds if on)

    def to_json(self) -> dict[str, object]:
        return {
            "version": SETTINGS_JSON_VERSION,
            "one_time": self.one_time,
            "recurring": self.recurring,
            "card": self.card,
            "bank": self.bank,
            "cover_fee": self.cover_fee,
            "cadences": sorted(c.value for c in self.cadences),
        }

    @classmethod
    def from_json(cls, data: Mapping[str, object]) -> Features:
        flags = ("one_time", "recurring", "card", "bank", "cover_fee")
        _object(data, "features", frozenset({*flags, "cadences"}))
        raw = data["cadences"]
        if not isinstance(raw, list):
            raise InvalidInput("features.cadences must be a list")
        try:
            cadences = frozenset(Cadence(c) for c in raw)
        except ValueError as exc:
            raise InvalidInput("features.cadences names an unknown cadence") from exc
        values = {name: _bool(data, name, "features") for name in flags}
        return cls(cadences=cadences, **values)


# --- Profile --------------------------------------------------------------------------------

_PHONE = re.compile(r"^[0-9+()\- .]{7,40}$")
_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,189}\.[^@\s]{2,63}$")
_TAX_ID = re.compile(r"^[0-9]{2}-[0-9]{7}$")


@dataclass(frozen=True, slots=True)
class ChurchProfile:
    """The church's own public details, printed on receipts and statements
    (``tenant_settings.profile``; PLAN 4.4 "[Legal name], [address]. Questions: [phone],
    [email]").

    **Church-level data only** (review L9): the church's legal name, its postal address, its
    office phone and a role mailbox such as ``giving@...``. Never a person's name, personal
    phone or personal email; P01's settings page says so beside each field. Every field may
    be ``None`` while the church is being set up; ``is_complete`` must be true before the
    church can be activated and before P11 sends any receipt.
    """

    legal_name: str | None = None
    address_lines: tuple[str, ...] = ()
    phone: str | None = None
    contact_email: str | None = None
    tax_id: str | None = None  # US EIN, "12-3456789"; printed on statements if present
    website: str | None = None
    display_name: str | None = None
    """The name people call the church, which opens a receipt (PLAN 4.4; review notify N15);
    ``None``: the church's ``tenants.display_name``, else the legal name (integration)."""

    def __post_init__(self) -> None:
        if self.legal_name is not None and not 1 <= len(self.legal_name.strip()) <= 200:
            raise InvalidInput("profile.legal_name must be 1 to 200 characters")
        if self.display_name is not None and not 1 <= len(self.display_name.strip()) <= 200:
            raise InvalidInput("profile.display_name must be 1 to 200 characters")
        if len(self.address_lines) > 4 or any(
            not 1 <= len(line.strip()) <= 200 for line in self.address_lines
        ):
            raise InvalidInput("profile.address_lines: at most 4 lines of 1 to 200 characters")
        if self.phone is not None and not _PHONE.match(self.phone):
            raise InvalidInput("profile.phone is not a phone number")
        if self.contact_email is not None and not _EMAIL.match(self.contact_email):
            raise InvalidInput("profile.contact_email is not an email address")
        if self.tax_id is not None and not _TAX_ID.match(self.tax_id):
            raise InvalidInput("profile.tax_id must look like 12-3456789")
        if self.website is not None and not (
            self.website.startswith("https://") and len(self.website) <= 300
        ):
            raise InvalidInput("profile.website must be an https:// address")

    def is_complete(self) -> bool:
        """Everything a receipt needs is present: legal name, address, phone, email."""
        return bool(self.legal_name and self.address_lines and self.phone and self.contact_email)

    def to_json(self) -> dict[str, object]:
        return {
            "version": SETTINGS_JSON_VERSION,
            "legal_name": self.legal_name,
            "address_lines": list(self.address_lines),
            "phone": self.phone,
            "contact_email": self.contact_email,
            "tax_id": self.tax_id,
            "website": self.website,
            "display_name": self.display_name,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, object]) -> ChurchProfile:
        texts = ("legal_name", "phone", "contact_email", "tax_id", "website", "display_name")
        _object(data, "profile", frozenset({*texts, "address_lines"}))
        lines = data["address_lines"]
        if not isinstance(lines, list) or not all(isinstance(x, str) for x in lines):
            raise InvalidInput("profile.address_lines must be a list of text")
        values = {name: _text(data[name], f"profile.{name}") for name in texts}
        return cls(address_lines=tuple(lines), **values)


# --- Limits ---------------------------------------------------------------------------------

DEFAULT_MIN_GIFT: Final = Cents(500)
DEFAULT_MAX_GIFT: Final = Cents(1_000_000)
DEFAULT_DAILY_CEILING: Final = Cents(5_000_000)


@dataclass(frozen=True, slots=True)
class Limits:
    """Amount limits (``tenant_settings.limits``), checked on the server for every gift.

    ``min_gift_cents``/``max_gift_cents`` bound one gift's **amount** (before any covered
    fee). ``daily_run_ceiling_cents`` bounds the total of one day's scheduler run (PLAN 4.2);
    the run stops before passing it. "One day" is the church's **real** today, and the total
    is the sum of ``scheduler_runs.total_cents`` asked that day, retries included, across every
    run of the day (contract-gaps 28, decision 3). Defaults: $5, $10,000 and $50,000.
    """

    min_gift_cents: Cents = DEFAULT_MIN_GIFT
    max_gift_cents: Cents = DEFAULT_MAX_GIFT
    daily_run_ceiling_cents: Cents = DEFAULT_DAILY_CEILING

    def __post_init__(self) -> None:
        low, high, ceiling = (
            _int(self.min_gift_cents, "limits.min_gift_cents"),
            _int(self.max_gift_cents, "limits.max_gift_cents"),
            _int(self.daily_run_ceiling_cents, "limits.daily_run_ceiling_cents"),
        )
        if not 0 < low <= high <= MAX_GIFT_CEILING_CENTS:
            raise InvalidInput("limits: need 0 < min_gift_cents <= max_gift_cents <= $1,000,000")
        if not 0 < ceiling <= MAX_GIFT_CEILING_CENTS:
            raise InvalidInput(
                "limits: the daily ceiling must be above zero and at most $1,000,000"
            )

    def allows(self, amount: Cents) -> bool:
        """Whether one gift of ``amount`` (before any covered fee) is within the limits."""
        return self.min_gift_cents <= amount <= self.max_gift_cents

    def to_json(self) -> dict[str, int]:
        return {
            "version": SETTINGS_JSON_VERSION,
            "min_gift_cents": self.min_gift_cents,
            "max_gift_cents": self.max_gift_cents,
            "daily_run_ceiling_cents": self.daily_run_ceiling_cents,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, object]) -> Limits:
        names = ("min_gift_cents", "max_gift_cents", "daily_run_ceiling_cents")
        _object(data, "limits", frozenset(names))
        values = {name: Cents(_int(data[name], f"limits.{name}")) for name in names}
        return cls(**values)
