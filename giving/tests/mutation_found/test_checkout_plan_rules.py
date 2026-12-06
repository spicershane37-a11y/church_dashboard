# SPDX-License-Identifier: AGPL-3.0-or-later
"""R1 mutation review, checkout's server-side rules (docs/build-notes/hardening/R1-mutation.md).

``plan_gift`` and ``check_giver_details`` were only reached through the service, never at
their edges: the longest address, the last start day a year ahead, and which methods a
request that already chose one is offered."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from giving.checkout.rules import MAX_EMAIL_LENGTH, MAX_START_AHEAD, check_giver_details, plan_gift
from giving.contracts.checkout import GiftRequest
from giving.contracts.ledger import Cadence
from giving.contracts.provider import MethodKind
from giving.core.errors import InvalidInput
from giving.core.ids import FundId, TenantId, new_uuid
from giving.core.money import Cents
from tests.unit.checkout.fakes import FakeTenancy

TODAY = date(2026, 12, 1)


def _settings() -> object:
    return FakeTenancy(TenantId(new_uuid()), datetime(2026, 12, 1, 12, tzinfo=UTC)).settings


def _address(length: int) -> str:
    local = "a" * 64
    tld = "test"
    domain = "b" * (length - len(local) - 1 - 1 - len(tld))
    address = f"{local}@{domain}.{tld}"
    assert len(address) == length
    return address


def test_the_longest_address_allowed_is_accepted() -> None:
    # mutant checkout/rules.py:120 "len(email) > MAX" -> ">= MAX"
    assert MAX_EMAIL_LENGTH == 254
    check_giver_details("Test Giver 001", _address(254))
    with pytest.raises(InvalidInput):
        check_giver_details("Test Giver 001", _address(255))


def _request(**values: object) -> GiftRequest:
    base: dict[str, object] = {
        "fund_id": FundId(new_uuid()),
        "amount_cents": Cents(2500),
        "email": "giver001@example.test",
        "name": "Test Giver 001",
    }
    base.update(values)
    return GiftRequest(**base)  # type: ignore[arg-type]


def test_a_request_that_chose_a_method_is_planned_for_that_method_only() -> None:
    # mutant checkout/rules.py:143 "method_kind is None" -> "is not None"
    settings = _settings()
    plan = plan_gift(_request(method_kind=MethodKind.CARD), settings, TODAY)  # type: ignore[arg-type]
    assert plan.method_kinds == (MethodKind.CARD,)
    both = plan_gift(_request(), settings, TODAY)  # type: ignore[arg-type]
    assert set(both.method_kinds) == {MethodKind.CARD, MethodKind.BANK}


def test_a_repeating_gift_may_start_on_the_last_day_allowed() -> None:
    # mutant checkout/rules.py:161 "start - today > MAX" -> ">= MAX"
    settings = _settings()
    last = TODAY + MAX_START_AHEAD
    plan = plan_gift(
        _request(method_kind=MethodKind.CARD, cadence=Cadence.MONTHLY, start_date=last),
        settings,  # type: ignore[arg-type]
        TODAY,
    )
    assert plan.recurring is not None
    with pytest.raises(InvalidInput, match="within a year"):
        plan_gift(
            _request(
                method_kind=MethodKind.CARD,
                cadence=Cadence.MONTHLY,
                start_date=last + timedelta(days=1),
            ),
            settings,  # type: ignore[arg-type]
            TODAY,
        )
