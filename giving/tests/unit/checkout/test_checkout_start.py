# SPDX-License-Identifier: AGPL-3.0-or-later
"""Starting a gift: every check on the server, the order of writes, cover-the-fee, and the
authorization recorded exactly as rendered."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import date, timedelta
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from giving.checkout.rules import CHECKOUT_LIFETIME
from giving.checkout.wording import WORDING_VERSIONS
from giving.contracts.checkout import GiftRequest
from giving.contracts.ledger import (
    AttemptKind,
    AttemptStatus,
    AuthorizationKind,
    Cadence,
    GiftStatus,
    GiverStatus,
    ScheduleStatus,
)
from giving.contracts.provider import (
    CheckoutMode,
    CheckoutRequest,
    MethodKind,
    ProviderError,
    customer_idempotency_key_for,
    setup_idempotency_key_for,
)
from giving.contracts.reasons import GiftEventReason
from giving.contracts.settings import (
    STANDARD_BANK_RATE,
    STANDARD_CARD_RATE,
    Features,
    FeeRate,
    Limits,
    fee_rate_for,
)
from giving.contracts.states import RateState
from giving.core.errors import Conflict, InvalidInput, SwitchedOff
from giving.core.ids import FundId, GiverId, new_uuid
from giving.core.money import BasisPoints, Cents, fee_for
from tests.conftest import EPOCH
from tests.unit.checkout.fakes import World, person, profile_without_phone, set_rate

TODAY = date(2026, 12, 1)  # EPOCH in America/New_York
NONPROFIT = FeeRate(BasisPoints(220), Cents(30))


def one_time(world: World, amount: int = 5000, **kw: Any) -> GiftRequest:
    return GiftRequest(fund_id=world.fund_id, amount_cents=Cents(amount), **{**person(), **kw})


def monthly(
    world: World,
    start: date = TODAY,
    amount: int = 5000,
    *,
    cadence: Cadence = Cadence.MONTHLY,
    method_kind: MethodKind | None = MethodKind.CARD,
    **kw: Any,
) -> GiftRequest:
    return world.shown(
        GiftRequest(
            fund_id=world.fund_id,
            amount_cents=Cents(amount),
            cadence=cadence,
            start_date=start,
            method_kind=method_kind,
            **{**person(), **kw},
        )
    )


# --- One-time gifts ---------------------------------------------------------------------------


def test_a_one_time_gift_is_written_then_sent_to_the_hosted_page(world: World) -> None:
    redirect = world.service.start(world.tenant_id, one_time(world), at=EPOCH)

    (gift,) = world.ledger.gifts.values()
    (attempt,) = world.ledger.attempts_of(gift.id)
    session = world.provider.only_session()
    req = session.request
    assert redirect == session.redirect
    assert redirect.url.startswith("https://")
    assert gift.status is GiftStatus.PENDING
    assert gift.checkout_ref == redirect.checkout_ref
    assert gift.amount_cents == 5000
    assert gift.fee_cover_cents == 0
    assert gift.provider_account_id == world.factory.account_id
    assert attempt.kind is AttemptKind.CHECKOUT
    assert attempt.status is AttemptStatus.STARTED
    assert session.idempotency_key == attempt.idempotency_key
    assert req.mode is CheckoutMode.PAYMENT
    assert req.amount_cents == gift.total_cents
    assert req.reference == str(gift.id)
    assert req.attempt_reference == str(attempt.id)
    assert req.method_kinds == (MethodKind.BANK, MethodKind.CARD)  # bank first (PLAN 4.1)
    assert req.save_method is False
    assert req.covers_fee is False
    assert req.description == "Gift to General Fund"
    assert req.expires_at == EPOCH + CHECKOUT_LIFETIME
    slug = world.tenancy.tenant.slug
    assert req.success_url == (
        f"https://giving.example.test/c/{slug}/give/return/{gift.id}"
        "?session_id={CHECKOUT_SESSION_ID}"
    )
    assert req.cancel_url == f"https://giving.example.test/c/{slug}/give/cancelled/{gift.id}"
    assert [e.reason for e in world.ledger.events_of(gift.id)] == [
        GiftEventReason.GIFT_CREATED,
        GiftEventReason.CHECKOUT_OPENED,
    ]
    assert world.ledger.events_of(gift.id)[1].attempt_id == attempt.id
    # Checked once before the giver's customer is made (decision 5), and again with the gift.
    assert world.tenancy.calls == ["require_giving_enabled(recurring=False)"] * 2
    (giver,) = world.givers.givers.values()
    assert req.customer_ref == giver.processor_customer_ref is not None


def test_the_attempt_is_committed_before_the_processor_is_asked(world: World) -> None:
    """Review checkout F4, R5: the first transaction has ended (committed) when the page is
    asked for, and the page is named in a second one."""
    seen: list[tuple[str, list[AttemptStatus], int, int]] = []

    def look(req: CheckoutRequest, key: str) -> None:
        gift = next(iter(world.ledger.gifts.values()))
        statuses = [a.status for a in world.ledger.attempts_of(gift.id)]
        seen.append((key, statuses, world.open_transactions, world.transactions_opened))

    world.provider.on_create.append(look)
    world.service.start(world.tenant_id, one_time(world), at=EPOCH)
    (gift,) = world.ledger.gifts.values()
    # Two short transactions made the giver's customer first (decision 5), then the gift's.
    assert seen == [(f"gift-{gift.id}-attempt-1", [AttemptStatus.STARTED], 0, 3)]
    assert world.transactions_opened == 4
    assert gift.status is GiftStatus.PENDING


def test_the_giver_is_found_by_email_and_their_processor_customer_reused(world: World) -> None:
    world.service.start(world.tenant_id, one_time(world), at=EPOCH)
    (giver_id,) = world.givers.givers
    first = world.givers.givers[giver_id].processor_customer_ref
    world.service.start(world.tenant_id, one_time(world, email="GIVER001@example.test"), at=EPOCH)
    assert len(world.givers.givers) == 1
    assert world.provider.last_session().request.customer_ref == first is not None
    assert world.provider.calls.count("create_customer") == 1


def test_the_givers_one_customer_is_made_before_any_page_with_no_transaction_open(
    world: World,
) -> None:
    """Decision 5 (review checkout F1's cause): the processor customer is made before the
    first page, with no transaction open (R5), keyed by the giver, and stored; a one-time and
    a monthly page opened one after the other share it."""
    seen: list[int] = []
    real = world.provider.create_customer

    def look(*, reference: str, idempotency_key: str) -> str:
        seen.append(world.open_transactions)
        return real(reference=reference, idempotency_key=idempotency_key)

    world.provider.create_customer = look  # type: ignore[method-assign]
    world.service.start(world.tenant_id, one_time(world), at=EPOCH)
    world.service.start(world.tenant_id, monthly(world, start=TODAY), at=EPOCH)
    (giver_id,) = world.givers.givers
    customer = world.givers.givers[giver_id].processor_customer_ref
    assert seen == [0]
    assert list(world.provider.customers) == [customer_idempotency_key_for(giver_id)]
    assert {s.request.customer_ref for s in world.provider.sessions.values()} == {customer}


def test_a_customer_stored_meanwhile_by_another_start_is_kept(world: World) -> None:
    """Set once: if another start stored the giver's customer while this one was asking the
    processor, that one stays and is used."""
    real = world.provider.create_customer

    def other_tab_first(*, reference: str, idempotency_key: str) -> str:
        made = real(reference=reference, idempotency_key=idempotency_key)
        (giver_id,) = world.givers.givers
        world.givers.set_customer_ref(None, giver_id, "cus_FAKE_OTHER_TAB")
        return made

    world.provider.create_customer = other_tab_first  # type: ignore[method-assign]
    world.service.start(world.tenant_id, one_time(world), at=EPOCH)
    assert world.provider.only_session().request.customer_ref == "cus_FAKE_OTHER_TAB"


def test_a_refused_customer_starts_nothing(world: World) -> None:
    world.provider.fail_customer = True
    with pytest.raises(ProviderError):
        world.service.start(world.tenant_id, one_time(world), at=EPOCH)
    assert world.ledger.gifts == {}
    assert world.provider.sessions == {}


def test_a_giver_who_is_not_active_cannot_start_a_gift(world: World) -> None:
    world.service.start(world.tenant_id, one_time(world), at=EPOCH)
    (giver_id,) = world.givers.givers
    world.givers.set_status(giver_id, GiverStatus.DISABLED)
    with pytest.raises(InvalidInput):
        world.service.start(world.tenant_id, one_time(world), at=EPOCH)
    assert len(world.ledger.gifts) == 1


def test_a_giver_disabled_after_their_customer_was_made_cannot_start(world: World) -> None:
    """The gift's own transaction checks the giver again: one disabled between the customer
    step (decision 5) and the gift starts nothing."""
    real = world.provider.create_customer

    def disabled_meanwhile(*, reference: str, idempotency_key: str) -> str:
        made = real(reference=reference, idempotency_key=idempotency_key)
        (giver_id,) = world.givers.givers
        world.givers.set_status(giver_id, GiverStatus.DISABLED)
        return made

    world.provider.create_customer = disabled_meanwhile  # type: ignore[method-assign]
    with pytest.raises(InvalidInput):
        world.service.start(world.tenant_id, one_time(world), at=EPOCH)
    assert world.ledger.gifts == {}


def test_a_page_that_is_not_https_is_never_used(world: World) -> None:
    world.provider.url_scheme = "http://"
    with pytest.raises(ProviderError):
        world.service.start(world.tenant_id, one_time(world), at=EPOCH)
    (gift,) = world.ledger.gifts.values()
    (attempt,) = world.ledger.attempts_of(gift.id)
    assert gift.status is GiftStatus.CANCELLED  # the start is abandoned at once
    assert attempt.status is AttemptStatus.EXPIRED
    assert gift.checkout_ref is None


def test_a_set_up_page_that_is_not_https_is_never_used(world: World) -> None:
    world.provider.url_scheme = "javascript:"
    with pytest.raises(ProviderError):
        world.service.start(
            world.tenant_id, monthly(world, start=TODAY + timedelta(days=5)), at=EPOCH
        )
    (schedule,) = world.scheduler.rows.values()
    assert schedule.status is ScheduleStatus.CANCELLED
    assert schedule.setup_checkout_ref is None


# --- Limits, switches and features are checked on the server -----------------------------------


@given(amount=st.integers(min_value=-(10**9), max_value=10**9))
def test_amounts_outside_the_churchs_limits_are_refused_before_anything_is_written(
    amount: int,
) -> None:
    world = World(EPOCH)
    world.tenancy.set(limits=Limits(Cents(500), Cents(100_000)))
    request = one_time(world, amount=amount)
    if 500 <= amount <= 100_000:
        world.service.start(world.tenant_id, request, at=EPOCH)
        (gift,) = world.ledger.gifts.values()
        assert gift.amount_cents == amount
    else:
        with pytest.raises(InvalidInput):
            world.service.start(world.tenant_id, request, at=EPOCH)
        assert world.nothing_written()


@pytest.mark.parametrize("amount", [499, 1_000_001, 0, -5])
def test_the_limits_apply_to_repeating_gifts_too(world: World, amount: int) -> None:
    with pytest.raises(InvalidInput):
        world.service.start(world.tenant_id, monthly(world, amount=amount), at=EPOCH)
    assert world.nothing_written()


def test_an_amount_that_is_not_whole_cents_is_refused(world: World) -> None:
    request = one_time(world)
    object.__setattr__(request, "amount_cents", True)
    with pytest.raises(InvalidInput):
        world.service.start(world.tenant_id, request, at=EPOCH)
    object.__setattr__(request, "amount_cents", "5000")
    with pytest.raises(InvalidInput):
        world.service.start(world.tenant_id, request, at=EPOCH)
    assert world.nothing_written()


@pytest.mark.parametrize(
    "switch",
    ["all_giving_off", "church_off", "church_not_active"],
)
def test_the_off_switches_stop_a_gift_before_anything_is_written(world: World, switch: str) -> None:
    from giving.contracts.states import TenantStatus

    if switch == "all_giving_off":
        world.tenancy.all_giving_off = True
    elif switch == "church_off":
        world.tenancy.set(giving_enabled=False)
    else:
        world.tenancy.tenant = replace(world.tenancy.tenant, status=TenantStatus.SUSPENDED)
    with pytest.raises(SwitchedOff):
        world.service.start(world.tenant_id, one_time(world), at=EPOCH)
    with pytest.raises(SwitchedOff):
        world.service.start(world.tenant_id, monthly(world), at=EPOCH)
    assert world.nothing_written()


def test_no_active_processor_account_means_no_gift(world: World) -> None:
    world.factory.active = False
    with pytest.raises(SwitchedOff):
        world.service.start(world.tenant_id, one_time(world), at=EPOCH)
    assert world.nothing_written()


@pytest.mark.parametrize(
    ("features", "request_kw"),
    [
        (Features(one_time=False), {}),
        (Features(card=False), {"method_kind": MethodKind.CARD}),
        (Features(bank=False), {"method_kind": MethodKind.BANK}),
        (Features(cover_fee=False), {"cover_fee": True, "method_kind": MethodKind.CARD}),
    ],
)
def test_features_the_church_has_switched_off_are_refused(
    world: World, features: Features, request_kw: dict[str, Any]
) -> None:
    world.tenancy.set(features=features)
    with pytest.raises(InvalidInput):
        world.service.start(world.tenant_id, one_time(world, **request_kw), at=EPOCH)
    assert world.nothing_written()


@pytest.mark.parametrize(
    "features",
    [Features(recurring=False), Features(cadences=frozenset({Cadence.WEEKLY}))],
)
def test_repeating_gifts_the_church_does_not_offer_are_refused(
    world: World, features: Features
) -> None:
    world.tenancy.set(features=features)
    with pytest.raises(InvalidInput):
        world.service.start(world.tenant_id, monthly(world), at=EPOCH)
    assert world.nothing_written()


def test_only_the_methods_the_church_offers_are_shown(world: World) -> None:
    world.tenancy.set(features=Features(bank=False))
    world.service.start(world.tenant_id, one_time(world), at=EPOCH)
    assert world.provider.only_session().request.method_kinds == (MethodKind.CARD,)


def test_an_unknown_or_archived_fund_is_refused(world: World) -> None:
    archived = world.ledger.add_fund("Old Roof Fund", EPOCH, archived=True)
    for fund_id in (archived, FundId(new_uuid())):
        request = GiftRequest(fund_id=fund_id, amount_cents=Cents(5000), **person())
        with pytest.raises(InvalidInput):
            world.service.start(world.tenant_id, request, at=EPOCH)
    # Checked by checkout itself too, even if a fund list ever included archived funds.
    every_fund = list(world.ledger.funds.values())
    world.ledger.list_funds = lambda conn, include_archived=False: every_fund  # type: ignore[method-assign]
    request = GiftRequest(fund_id=archived, amount_cents=Cents(5000), **person())
    with pytest.raises(InvalidInput):
        world.service.start(world.tenant_id, request, at=EPOCH)
    assert world.nothing_written()


@pytest.mark.parametrize(
    ("name", "email"),
    [
        ("", "giver001@example.test"),
        (" Test Giver 001", "giver001@example.test"),
        ("Test\nGiver 001", "giver001@example.test"),
        ("x" * 201, "giver001@example.test"),
        ("Test Giver 001", "not-an-address"),
        ("Test Giver 001", "giver001@example.test\n"),
        ("Test Giver 001", "a b@example.test"),
        ("Test Giver 001", ("x" * 250) + "@example.test"),
    ],
)
def test_names_and_addresses_are_checked(world: World, name: str, email: str) -> None:
    with pytest.raises(InvalidInput):
        world.service.start(world.tenant_id, one_time(world, name=name, email=email), at=EPOCH)
    assert world.nothing_written()


# --- Cover the fee ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "fee", "rate"),
    [
        (MethodKind.CARD, 330, STANDARD_CARD_RATE),  # PLAN 4.3: about $3.30 on $100
        (MethodKind.BANK, 81, STANDARD_BANK_RATE),  # PLAN 4.3: about $0.81 on $100
    ],
)
def test_covering_the_fee_adds_the_plans_amounts_and_offers_one_method(
    world: World, kind: MethodKind, fee: int, rate: FeeRate
) -> None:
    world.service.start(
        world.tenant_id, one_time(world, 10_000, cover_fee=True, method_kind=kind), at=EPOCH
    )
    (gift,) = world.ledger.gifts.values()
    req = world.provider.only_session().request
    assert gift.fee_cover_cents == fee
    assert gift.total_cents == 10_000 + fee
    assert world.ledger.gift_rates[gift.id] == rate
    assert gift.method_kind is kind
    assert req.method_kinds == (kind,)
    assert req.covers_fee is True
    assert req.amount_cents == 10_000 + fee
    assert world.service.cover_fee_offer(world.conn, Cents(10_000), kind) == fee


@pytest.mark.parametrize("state", list(RateState))
def test_the_nonprofit_card_rate_is_used_only_once_verified(world: World, state: RateState) -> None:
    entered = NONPROFIT if state in {RateState.CHURCH_SAYS_APPROVED, RateState.VERIFIED,
                                     RateState.MISMATCH} else None  # fmt: skip
    set_rate(world, state, entered)
    world.service.start(
        world.tenant_id,
        one_time(world, 10_000, cover_fee=True, method_kind=MethodKind.CARD),
        at=EPOCH,
    )
    (gift,) = world.ledger.gifts.values()
    expected = NONPROFIT if state is RateState.VERIFIED else STANDARD_CARD_RATE
    assert world.ledger.gift_rates[gift.id] == expected
    # (10000 + 30) / (1 - 0.022) rounded up is 10256; at the standard rate 10330.
    assert gift.fee_cover_cents == (256 if state is RateState.VERIFIED else 330)


def test_a_bank_gift_uses_the_bank_rate_even_with_a_verified_card_rate(world: World) -> None:
    set_rate(world, RateState.VERIFIED, NONPROFIT)
    world.service.start(
        world.tenant_id,
        one_time(world, 10_000, cover_fee=True, method_kind=MethodKind.BANK),
        at=EPOCH,
    )
    (gift,) = world.ledger.gifts.values()
    assert world.ledger.gift_rates[gift.id] == STANDARD_BANK_RATE


@given(
    amount=st.integers(min_value=500, max_value=1_000_000),
    kind=st.sampled_from(list(MethodKind)),
    verified=st.booleans(),
)
def test_the_covered_fee_is_always_fee_rate_fors_and_the_church_nets_the_gift(
    amount: int, kind: MethodKind, verified: bool
) -> None:
    world = World(EPOCH)
    if verified:
        set_rate(world, RateState.VERIFIED, NONPROFIT)
    world.service.start(
        world.tenant_id, one_time(world, amount, cover_fee=True, method_kind=kind), at=EPOCH
    )
    (gift,) = world.ledger.gifts.values()
    rate = fee_rate_for(kind, None, world.tenancy.settings.fee_rates, world.reconcile.rate_check)
    assert world.ledger.gift_rates[gift.id] == rate
    total = gift.total_cents
    assert total - fee_for(total, rate.pct, rate.fixed, rate.cap) >= amount
    assert total - 1 - fee_for(Cents(total - 1), rate.pct, rate.fixed, rate.cap) < amount
    assert gift.fee_cover_cents <= amount


def test_no_fee_rate_is_looked_up_when_the_giver_does_not_cover_it(world: World) -> None:
    world.reconcile.rate_check = None  # type: ignore[assignment]
    world.service.start(world.tenant_id, one_time(world, method_kind=MethodKind.CARD), at=EPOCH)
    (gift,) = world.ledger.gifts.values()
    assert gift.fee_cover_cents == 0
    assert world.ledger.gift_rates[gift.id] is None


def test_a_fee_larger_than_the_gift_is_refused(world: World) -> None:
    world.tenancy.set(limits=Limits(Cents(1), Cents(100_000)))
    with pytest.raises(InvalidInput):
        world.service.start(
            world.tenant_id,
            one_time(world, 10, cover_fee=True, method_kind=MethodKind.CARD),
            at=EPOCH,
        )
    assert world.nothing_written()


# --- Repeating gifts ----------------------------------------------------------------------------


def test_a_repeating_gift_starting_today_takes_its_first_gift_now(world: World) -> None:
    request = monthly(world, cover_fee=True)
    shown = world.service.authorization_text(world.conn, request, at=EPOCH)
    world.service.start(world.tenant_id, request, at=EPOCH)

    (schedule,) = world.scheduler.rows.values()
    (gift,) = world.ledger.gifts.values()
    (auth,) = world.ledger.authorizations.values()
    req = world.provider.only_session().request
    assert schedule.status is ScheduleStatus.PENDING_SETUP
    new = schedule.new
    assert (new.cadence, new.start_date, new.anchor_day_1) == (Cadence.MONTHLY, TODAY, 1)
    assert new.fee_cover_cents == gift.fee_cover_cents == 180
    assert new.fee_rate == STANDARD_CARD_RATE
    assert new.method_kind is MethodKind.CARD
    assert gift.schedule_id == schedule.id
    assert gift.due_date == TODAY
    assert gift.status is GiftStatus.PENDING
    assert req.mode is CheckoutMode.PAYMENT
    assert req.save_method is True
    assert req.method_kinds == (MethodKind.CARD,)
    # The authorization: recorded when the giver pressed the button, for this schedule,
    # with no method yet, and exactly the text our page showed.
    assert auth.kind is AuthorizationKind.RECURRING_CARD
    assert auth.wording_version == WORDING_VERSIONS[AuthorizationKind.RECURRING_CARD]
    assert auth.schedule_id == schedule.id
    assert auth.payment_method_id is None
    assert auth.accepted_at == EPOCH
    assert shown is not None
    assert auth.text.encode("utf-8") == shown.encode("utf-8")
    assert auth.text_sha256 == hashlib.sha256(shown.encode("utf-8")).digest()


@pytest.mark.parametrize("kind", list(MethodKind))
@pytest.mark.parametrize("cadence", list(Cadence))
@pytest.mark.parametrize("cover_fee", [False, True])
def test_the_authorization_stored_equals_the_text_rendered_byte_for_byte(
    world: World, kind: MethodKind, cadence: Cadence, cover_fee: bool
) -> None:
    request = monthly(
        world,
        start=TODAY + timedelta(days=30),
        method_kind=kind,
        cadence=cadence,
        cover_fee=cover_fee,
        name="Test Giver 001 Ünïcødé",
    )
    shown = world.service.authorization_text(world.conn, request, at=EPOCH)
    world.service.start(world.tenant_id, request, at=EPOCH)
    (auth,) = world.ledger.authorizations.values()
    assert shown is not None
    assert auth.text.encode("utf-8") == shown.encode("utf-8")
    assert auth.text_sha256 == hashlib.sha256(shown.encode("utf-8")).digest()
    assert auth.kind is (
        AuthorizationKind.RECURRING_BANK if kind is MethodKind.BANK
        else AuthorizationKind.RECURRING_CARD
    )  # fmt: skip
    assert "Ünïcødé" in auth.text
    assert "DRAFT" in auth.text


def test_a_church_without_a_legal_name_or_phone_still_has_wording(world: World) -> None:
    world.tenancy.set(profile=profile_without_phone())
    text = world.service.authorization_text(world.conn, monthly(world), at=EPOCH)
    assert text is not None
    assert "Test Church 001" in text
    assert "the church office" in text


def test_a_one_time_gift_has_no_authorization_box(world: World) -> None:
    assert world.service.authorization_text(world.conn, one_time(world), at=EPOCH) is None
    world.service.start(world.tenant_id, one_time(world, method_kind=MethodKind.BANK), at=EPOCH)
    assert world.ledger.authorizations == {}


def test_a_repeating_gift_starting_later_saves_a_method_only(world: World) -> None:
    start = TODAY + timedelta(days=6)
    world.service.start(
        world.tenant_id, monthly(world, start=start, method_kind=MethodKind.BANK), at=EPOCH
    )
    (schedule,) = world.scheduler.rows.values()
    session = world.provider.only_session()
    assert world.ledger.gifts == {}
    assert session.request.mode is CheckoutMode.SETUP
    assert session.request.amount_cents is None
    assert session.request.attempt_reference is None
    assert session.request.reference == str(schedule.id)
    assert session.request.method_kinds == (MethodKind.BANK,)
    assert session.idempotency_key == setup_idempotency_key_for(schedule.id)
    assert session.request.expires_at == EPOCH + CHECKOUT_LIFETIME


@pytest.mark.parametrize(
    ("cadence", "start", "anchors"),
    [
        (Cadence.WEEKLY, date(2026, 12, 6), (7, None, None)),
        (Cadence.BIWEEKLY, date(2026, 12, 2), (3, None, None)),
        (Cadence.MONTHLY, date(2027, 1, 31), (None, 31, None)),
        (Cadence.SEMIMONTHLY, date(2026, 12, 1), (None, 1, 16)),
        (Cadence.SEMIMONTHLY, date(2026, 12, 16), (None, 16, 31)),
        (Cadence.SEMIMONTHLY, date(2026, 12, 17), (None, 2, 17)),
        (Cadence.SEMIMONTHLY, date(2026, 12, 31), (None, 16, 31)),
    ],
)
def test_a_schedules_anchors_follow_its_start_date(
    world: World, cadence: Cadence, start: date, anchors: tuple[int | None, ...]
) -> None:
    world.service.start(world.tenant_id, monthly(world, start=start, cadence=cadence), at=EPOCH)
    (schedule,) = world.scheduler.rows.values()
    new = schedule.new
    assert (new.anchor_weekday, new.anchor_day_1, new.anchor_day_2) == anchors


def test_a_repeating_gift_needs_its_method_chosen_first(world: World) -> None:
    request = GiftRequest(
        fund_id=world.fund_id, amount_cents=Cents(5000), cadence=Cadence.MONTHLY,
        start_date=TODAY, **person(),
    )  # fmt: skip
    with pytest.raises(InvalidInput):
        world.service.start(world.tenant_id, request, at=EPOCH)
    assert world.nothing_written()


@pytest.mark.parametrize("start", [TODAY - timedelta(days=1), TODAY + timedelta(days=367)])
def test_a_repeating_gift_starts_between_today_and_a_year_ahead(world: World, start: date) -> None:
    with pytest.raises(InvalidInput):
        world.service.start(world.tenant_id, monthly(world, start=start), at=EPOCH)
    assert world.nothing_written()


def test_today_is_the_churchs_today_not_utcs(world: World) -> None:
    late = EPOCH.replace(hour=23, minute=30)  # 18:30 in New York, still December 1st there
    world.tenancy.set(time_zone="Pacific/Kiritimati")  # UTC+14: already December 2nd
    with pytest.raises(InvalidInput):
        world.service.start(world.tenant_id, monthly(world, start=TODAY), at=late)
    world.tenancy.set(time_zone="America/New_York")
    world.service.start(world.tenant_id, monthly(world, start=TODAY), at=late)
    assert len(world.ledger.gifts) == 1


def test_a_request_without_a_start_date_is_refused_even_if_built_by_hand(world: World) -> None:
    request = monthly(world)
    object.__setattr__(request, "start_date", None)
    with pytest.raises(InvalidInput):
        world.service.start(world.tenant_id, request, at=EPOCH)
    assert world.nothing_written()


# --- What was shown is what is stored (review checkout F5) -------------------------------------


def test_the_wording_shown_before_midnight_and_sent_after_is_refused(world: World) -> None:
    """Review F5: the page was shown on December 1st and pressed on December 2nd; the text
    stored would say another day, so the giver is asked to review it again."""
    request = monthly(world, start=TODAY + timedelta(days=5))  # hashed at EPOCH (Dec 1)
    next_day = EPOCH + timedelta(days=1)
    with pytest.raises(Conflict, match="review it again"):
        world.service.start(world.tenant_id, request, at=next_day)
    assert world.nothing_written()
    shown = world.service.authorization_text(world.conn, request, at=next_day)
    assert shown is not None
    again = replace(request, shown_text_sha256=hashlib.sha256(shown.encode()).digest())
    world.service.start(world.tenant_id, again, at=next_day)
    (auth,) = world.ledger.authorizations.values()
    assert auth.text == shown


@pytest.mark.parametrize(
    "change",
    [
        {"shown_text_sha256": None},
        {"shown_text_sha256": b"\x00" * 32},
        {"amount_cents": Cents(5001)},
    ],
)
def test_a_repeating_gift_without_the_hash_of_its_wording_is_refused(
    world: World, change: dict[str, Any]
) -> None:
    request = replace(monthly(world), **change)
    with pytest.raises(Conflict):
        world.service.start(world.tenant_id, request, at=EPOCH)
    assert world.nothing_written()


def test_a_settings_change_after_the_page_was_shown_is_caught(world: World) -> None:
    request = monthly(world)
    world.tenancy.set(profile=profile_without_phone())
    with pytest.raises(Conflict):
        world.service.start(world.tenant_id, request, at=EPOCH)


# --- One customer per giver (decision 5) ------------------------------------------------------


def test_the_givers_customer_is_read_under_the_givers_lock(world: World) -> None:
    world.service.start(world.tenant_id, one_time(world), at=EPOCH)
    (giver_id,) = world.givers.givers
    # Read, made and stored under the lock (decision 5), then read again for the page.
    assert world.reads.locks == [f"customer:{giver_id}"] * 3 + [f"{next(iter(world.ledger.gifts))}"]


def test_a_customer_stored_by_another_tab_is_used_for_the_next_page(world: World) -> None:
    """The customer is read again under the lock, not taken from the first look-up."""
    seen = []
    real_lock = world.reads.lock_customer

    def lock_then_other_tab_finishes(conn: object, tenant_id: object, giver_id: Any) -> None:
        real_lock(conn, tenant_id, giver_id)  # type: ignore[arg-type]
        world.givers.set_customer_ref(None, giver_id, "cus_FAKE_OTHER_TAB")
        seen.append(giver_id)

    world.reads.lock_customer = lock_then_other_tab_finishes  # type: ignore[method-assign]
    world.service.start(world.tenant_id, one_time(world), at=EPOCH)
    assert seen
    assert world.provider.only_session().request.customer_ref == "cus_FAKE_OTHER_TAB"


# --- Names and addresses on one line (review checkout F10) -------------------------------------


@pytest.mark.parametrize(
    "bad",
    ["\u0085", "\u2028", "\u2029", "\u202e", "\u200b", "\x9b", "\x00", "\x7f"],
)
def test_names_with_breaks_or_direction_marks_are_refused(world: World, bad: str) -> None:
    with pytest.raises(InvalidInput):
        world.service.start(world.tenant_id, one_time(world, name=f"Test{bad}Giver 001"), at=EPOCH)
    with pytest.raises(InvalidInput):
        world.service.start(
            world.tenant_id, one_time(world, email=f"giver{bad}001@example.test"), at=EPOCH
        )
    assert world.nothing_written()


def test_a_name_in_another_script_is_still_welcome(world: World) -> None:
    world.service.start(world.tenant_id, one_time(world, name="Test Giver Ŵàłę 001"), at=EPOCH)
    assert len(world.ledger.gifts) == 1


# --- A refusal from the processor cancels the start (review F4) --------------------------------


def test_a_first_gift_refused_by_the_processor_cancels_its_schedule_too(world: World) -> None:
    world.provider.fail_create = True
    with pytest.raises(ProviderError):
        world.service.start(world.tenant_id, monthly(world), at=EPOCH)
    (gift,) = world.ledger.gifts.values()
    (schedule,) = world.scheduler.rows.values()
    assert gift.status is GiftStatus.CANCELLED
    assert schedule.status is ScheduleStatus.CANCELLED
    assert world.outbox.queued == []  # the giver saw the refusal on our page


def test_two_starts_at_once_make_one_customer_at_the_processor(world: World) -> None:
    """Decision 5: the key is the giver's, so a second start that asks for a customer while the
    first is still asking (neither stored yet) gets the same one: no stray customer is made."""
    real = world.provider.create_customer
    nested: list[str] = []

    def second_start_meanwhile(*, reference: str, idempotency_key: str) -> str:
        if not nested:
            nested.append("second")
            world.service.start(world.tenant_id, one_time(world), at=EPOCH)
        return real(reference=reference, idempotency_key=idempotency_key)

    world.provider.create_customer = second_start_meanwhile  # type: ignore[method-assign]
    world.service.start(world.tenant_id, one_time(world), at=EPOCH)
    made = {customer for _, customer in world.provider.customers.values()}
    assert len(made) == 1
    assert {s.request.customer_ref for s in world.provider.sessions.values()} == made


# --- R3 F6: every gift set up here is attached to its address as unconfirmed ----------------


def test_a_gift_is_attached_to_its_address_as_unconfirmed_with_the_gift(world: World) -> None:
    """``start`` records the claim of a one-time gift on the gift, of a repeating gift on its
    schedule, unconfirmed: the page was given with no session of that address's giver."""
    world.service.start(world.tenant_id, one_time(world), at=EPOCH)
    (gift,) = world.ledger.gifts.values()
    assert world.givers.claims == [(gift.giver_id, gift.id, None, False)]
    world.service.start(world.tenant_id, monthly(world, start=TODAY + timedelta(days=3)), at=EPOCH)
    (schedule_id,) = world.scheduler.rows
    assert world.givers.claims[1] == (gift.giver_id, None, schedule_id, False)


def test_a_gift_given_signed_in_under_ones_own_address_is_confirmed(world: World) -> None:
    world.service.start(world.tenant_id, one_time(world), at=EPOCH)
    (gift,) = world.ledger.gifts.values()
    other = GiverId(new_uuid())
    world.service.start(world.tenant_id, one_time(world, signed_in_giver=gift.giver_id), at=EPOCH)
    world.service.start(world.tenant_id, one_time(world, signed_in_giver=other), at=EPOCH)
    assert [c[3] for c in world.givers.claims] == [False, True, False]
