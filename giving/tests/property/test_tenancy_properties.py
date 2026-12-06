# SPDX-License-Identifier: AGPL-3.0-or-later
"""P01 over wide inputs, against the database: this program and the schema agree on what a
church address is, and every valid setting comes back from the database exactly as stored."""

from __future__ import annotations

import re
from datetime import UTC, datetime

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from giving.contracts.authz import ChurchPolicy
from giving.contracts.settings import FeeRate, FeeRates, Limits
from giving.core.clock import FakeClock
from giving.core.errors import InvalidInput
from giving.core.money import BasisPoints, Cents
from giving.db import service_tx, tenant_tx
from giving.db.pool import Pool
from giving.tenancy import Tenancy
from giving.tenancy.rules import check_slug
from tests.fixtures.factories import agreed_policy, make_church

T = Tenancy()
DB_SETTINGS = settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.too_slow])


@pytest.fixture(scope="module")
def slug_pattern(app_pool: Pool) -> str:
    """The regular expression in the ``tenants.slug`` CHECK, read from the database."""
    with service_tx(app_pool) as conn:
        rows = conn.execute(
            "select pg_get_constraintdef(oid) from pg_constraint"
            " where conrelid = 'tenants'::regclass and contype = 'c'"
        ).fetchall()
    found = [m.group(1) for (text,) in rows if (m := re.search(r"slug ~ '([^']+)'", text))]
    assert len(found) == 1
    return found[0]


SLUGGY = st.text(alphabet="abcxyz019-_A \n.é", max_size=70)


@DB_SETTINGS
@given(text=st.one_of(SLUGGY, st.text(max_size=70)).filter(lambda t: "\x00" not in t))
def test_this_program_and_the_database_agree_on_church_addresses(
    app_pool: Pool, slug_pattern: str, text: str
) -> None:
    with service_tx(app_pool) as conn:
        row = conn.execute("select %s ~ %s", (text, slug_pattern)).fetchone()
    assert row is not None
    try:
        check_slug(text)
        accepted = True
    except InvalidInput:
        accepted = False
    assert accepted == bool(row[0])


@st.composite
def limits(draw: st.DrawFn) -> Limits:
    low = draw(st.integers(min_value=1, max_value=100_000_000))
    high = draw(st.integers(min_value=low, max_value=100_000_000))
    ceiling = draw(st.integers(min_value=1, max_value=100_000_000))
    return Limits(Cents(low), Cents(high), Cents(ceiling))


# Within decision 10's limits (contracts.settings.FeeRates); above them is refused.
card_rates = st.builds(
    FeeRate,
    st.integers(min_value=0, max_value=500).map(BasisPoints),
    st.integers(min_value=0, max_value=100).map(Cents),
    st.one_of(st.none(), st.integers(min_value=0, max_value=10_000).map(Cents)),
)
bank_rates = st.builds(
    FeeRate,
    st.integers(min_value=0, max_value=200).map(BasisPoints),
    st.integers(min_value=0, max_value=1_000).map(Cents),
    st.one_of(st.none(), st.integers(min_value=0, max_value=1_000).map(Cents)),
)
policies = st.builds(
    ChurchPolicy,
    reviewer_enabled=st.booleans(),
    small_group_threshold=st.integers(min_value=3, max_value=100),
    signoffs_required=st.integers(min_value=1, max_value=5),
)


@pytest.fixture(scope="module")
def one_church(app_pool: Pool) -> object:
    return make_church(app_pool, FakeClock(datetime(2026, 12, 1, tzinfo=UTC))).tenant_id


@DB_SETTINGS
@given(limits=limits(), card=card_rates, bank=bank_rates, policy=policies)
def test_every_valid_setting_comes_back_exactly(
    app_pool: Pool,
    one_church: object,
    limits: Limits,
    card: FeeRate,
    bank: FeeRate,
    policy: ChurchPolicy,
) -> None:
    at = datetime(2026, 12, 2, tzinfo=UTC)
    # The policy is written as two officers would agree it: since migration 0009 the
    # program's login writes only a policy that shows less (hardening fix A item 2).
    agreed_policy(one_church, policy)  # type: ignore[arg-type]
    with tenant_tx(app_pool, one_church) as conn:  # type: ignore[arg-type]
        T.update_settings(conn, at=at, limits=limits, fee_rates=FeeRates(card=card, bank=bank))
        back = T.get_settings(conn)
    assert back.limits == limits
    assert back.fee_rates == FeeRates(card=card, bank=bank)
    assert back.policy == policy
