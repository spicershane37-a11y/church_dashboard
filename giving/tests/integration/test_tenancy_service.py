# SPDX-License-Identifier: AGPL-3.0-or-later
"""``Tenancy`` (P01) against the real schema: churches, settings, status and switches."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from datetime import datetime, timedelta

import psycopg
import pytest
from psycopg import errors

from giving.contracts.authz import Action, ChurchPolicy, Role
from giving.contracts.ledger import Cadence
from giving.contracts.provider import Capabilities, KeyKind
from giving.contracts.reasons import SwitchReason
from giving.contracts.settings import ChurchProfile, Features, FeeRate, FeeRates, Limits
from giving.contracts.states import GlobalSwitch, TenantStatus
from giving.contracts.tenancy import Switches, TenancyApi, TenantSettings
from giving.core.clock import FakeClock
from giving.core.errors import Conflict, InvalidInput, NotFound, PermissionDenied, SwitchedOff
from giving.core.ids import TenantId, new_uuid
from giving.core.money import BasisPoints, Cents
from giving.db import service_tx, tenant_tx
from giving.db.pool import Conn, Pool
from giving.tenancy import Tenancy
from giving.tenancy import repository as repo
from giving.tenancy import service as service_module
from tests.fixtures.factories import (
    SAFE_CAPABILITIES,
    account_for,
    church_name,
    church_profile,
    fake_sealed,
    make_church,
    next_church_number,
    prepare_for_activation,
)

# The JSON form, with the route set kept as a set for the constructor.
SAFE_JSON = {**SAFE_CAPABILITIES.to_json(), "refused_routes": SAFE_CAPABILITIES.refused_routes}
T = Tenancy()


def new_church(pool: Pool, clock: FakeClock, **settings: object) -> TenantId:
    n = next_church_number()
    with service_tx(pool) as conn:
        return T.create_church(
            conn,
            slug=f"test-church-{n:03d}",
            display_name=church_name(n),
            time_zone="America/New_York",
            at=clock.now(),
            **settings,  # type: ignore[arg-type]
        )


def activate(pool: Pool, clock: FakeClock, tenant_id: TenantId) -> None:
    with tenant_tx(pool, tenant_id) as conn:
        account_for(conn, tenant_id, clock)
        prepare_for_activation(conn, tenant_id, clock)
        T.set_status(conn, tenant_id, TenantStatus.ACTIVE, at=clock.now())


def ready_church(pool: Pool, clock: FakeClock) -> TenantId:
    """An active church with giving switched on."""
    tenant_id = new_church(pool, clock, profile=church_profile(1))
    activate(pool, clock, tenant_id)
    with tenant_tx(pool, tenant_id) as conn:
        T.set_church_switches(conn, at=clock.now(), giving_enabled=True)
    return tenant_id


def add_account(conn: Conn, tenant_id: TenantId, clock: FakeClock, caps: Capabilities) -> None:
    now = clock.now()
    conn.execute(
        "insert into provider_accounts (tenant_id, processor, mode, key_sealed, capabilities,"
        " capabilities_probed_at, status, created_at, updated_at)"
        " values (%s, 'fake', 'test', %s, %s, %s, 'pending', %s, %s)",
        (tenant_id, fake_sealed(), json.dumps(caps.to_json()), now, now, now),
    )


@pytest.fixture
def global_switches(app_pool: Pool, clock: FakeClock) -> Iterator[None]:
    """Puts both global switches back on after a test that moves them."""
    yield
    with service_tx(app_pool) as conn:
        for switch in GlobalSwitch:
            T.set_global_switch(
                conn,
                switch,
                off=False,
                reason=SwitchReason.RESOLVED,
                changed_by="test-suite",
                at=clock.now(),
            )


def test_tenancy_is_a_tenancy_api() -> None:
    api: TenancyApi = T
    assert isinstance(api, Tenancy)


# --- Creating churches -----------------------------------------------------------------------


def test_a_new_church_is_pending_with_default_settings(app_pool: Pool, clock: FakeClock) -> None:
    tenant_id = new_church(app_pool, clock)
    with tenant_tx(app_pool, tenant_id) as conn:
        church = T.get_tenant(conn)
        settings = T.get_settings(conn)
        assert T.get_policy(conn) == ChurchPolicy()
        assert T.get_profile(conn) == ChurchProfile()
    assert church.id == tenant_id
    assert church.status is TenantStatus.PENDING
    assert church.created_at == clock.now()
    assert settings.tenant_id == tenant_id
    assert settings.time_zone == "America/New_York"
    assert (settings.profile, settings.policy) == (ChurchProfile(), ChurchPolicy())
    assert (settings.features, settings.fee_rates, settings.limits) == (
        Features(),
        FeeRates(),
        Limits(),
    )
    assert not settings.giving_enabled
    assert not settings.recurring_paused


def test_a_new_church_keeps_the_settings_it_was_given(app_pool: Pool, clock: FakeClock) -> None:
    given = {
        "profile": church_profile(7),
        "policy": ChurchPolicy(small_group_threshold=10, signoffs_required=2),
        "features": Features(bank=False, cadences=frozenset({Cadence.MONTHLY})),
        "fee_rates": FeeRates(card=FeeRate(BasisPoints(250), Cents(25))),
        "limits": Limits(Cents(100), Cents(200_000), Cents(1_000_000)),
    }
    tenant_id = new_church(app_pool, clock, **given)
    with tenant_tx(app_pool, tenant_id) as conn:
        settings = T.get_settings(conn)
    assert settings.profile == given["profile"]
    assert settings.policy == given["policy"]
    assert settings.features == given["features"]
    assert settings.fee_rates == given["fee_rates"]
    assert settings.limits == given["limits"]


def test_a_church_cannot_create_a_church(app_pool: Pool, clock: FakeClock) -> None:
    church = make_church(app_pool, clock)
    with (
        pytest.raises(PermissionDenied, match="service scope"),
        tenant_tx(app_pool, church.tenant_id) as conn,
    ):
        T.create_church(
            conn,
            slug="test-church-inside",
            display_name="Test Church Inside",
            time_zone="UTC",
            at=clock.now(),
        )


@pytest.mark.parametrize(
    ("slug", "name", "zone", "naive"),
    [
        ("Test-Church", "Test Church", "UTC", False),
        ("test-church-x", " Test Church", "UTC", False),
        ("test-church-x", "Test Church", "Not/AZone", False),
        ("test-church-x", "Test Church", "UTC", True),
    ],
)
def test_a_church_with_bad_details_is_not_made(
    app_pool: Pool, clock: FakeClock, slug: str, name: str, zone: str, naive: bool
) -> None:
    at = clock.now().replace(tzinfo=None) if naive else clock.now()
    with pytest.raises(InvalidInput), service_tx(app_pool) as conn:
        T.create_church(conn, slug=slug, display_name=name, time_zone=zone, at=at)
    with service_tx(app_pool) as conn:
        assert T.tenant_by_slug(conn, "test-church-x") is None


def test_a_taken_address_is_a_conflict_and_the_transaction_goes_on(
    app_pool: Pool, clock: FakeClock
) -> None:
    church = make_church(app_pool, clock)
    with service_tx(app_pool) as conn:
        with pytest.raises(Conflict, match="taken"):
            T.create_church(
                conn,
                slug=church.slug,
                display_name="Test Church Again",
                time_zone="UTC",
                at=clock.now(),
            )
        found = T.tenant_by_slug(conn, church.slug)
    assert found is not None
    assert found.display_name == church_name(church.number)


def test_the_databases_own_check_is_the_last_word(
    app_pool: Pool, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If this program's checks ever disagreed with the database's, the database refuses
    and the refusal is ``InvalidInput``, with nothing half made."""
    monkeypatch.setattr(service_module, "check_time_zone_here", lambda name: name)
    monkeypatch.setattr(repo, "time_zone_known", lambda conn, name: True)
    with pytest.raises(InvalidInput, match="database refused"), service_tx(app_pool) as conn:
        T.create_church(
            conn, slug="test-church-dbcheck", display_name="T", time_zone="Bad", at=clock.now()
        )
    church = make_church(app_pool, clock)
    with (
        pytest.raises(InvalidInput, match="database refused"),
        tenant_tx(app_pool, church.tenant_id) as conn,
    ):
        T.update_settings(conn, at=clock.now(), time_zone="Bad")
    with service_tx(app_pool) as conn:
        assert T.tenant_by_slug(conn, "test-church-dbcheck") is None


# --- Finding churches ------------------------------------------------------------------------


def test_finding_a_church_by_its_address(app_pool: Pool, clock: FakeClock) -> None:
    church = make_church(app_pool, clock)
    with service_tx(app_pool) as conn:
        found = T.tenant_by_slug(conn, church.slug)
        assert T.tenant_by_slug(conn, "test-church-nobody") is None
        assert T.tenant_by_slug(conn, "Not A Slug") is None
        assert T.tenant_by_slug(conn, church.slug + "\n") is None
    assert found is not None
    assert (found.id, found.slug, found.status) == (
        church.tenant_id,
        church.slug,
        TenantStatus.PENDING,
    )


def test_only_active_churches_are_visited_by_the_jobs(app_pool: Pool, clock: FakeClock) -> None:
    active = [ready_church(app_pool, clock) for _ in range(3)]
    pending = [make_church(app_pool, clock).tenant_id for _ in range(2)]
    with service_tx(app_pool) as conn:
        listed = T.active_tenants(conn)
    assert set(active) <= set(listed)
    assert not set(pending) & set(listed)
    with service_tx(app_pool) as conn:
        T.set_status(conn, active[1], TenantStatus.SUSPENDED, at=clock.now())
        assert active[1] not in T.active_tenants(conn)


@pytest.mark.parametrize("call", ["tenant_by_slug", "active_tenants", "set_global_switch"])
def test_service_functions_refuse_a_churchs_transaction(
    app_pool: Pool, clock: FakeClock, call: str
) -> None:
    church = make_church(app_pool, clock)
    with pytest.raises(PermissionDenied), tenant_tx(app_pool, church.tenant_id) as conn:
        if call == "tenant_by_slug":
            T.tenant_by_slug(conn, church.slug)
        elif call == "active_tenants":
            T.active_tenants(conn)
        else:
            T.set_global_switch(
                conn,
                GlobalSwitch.ALL_GIVING,
                off=True,
                reason=SwitchReason.INCIDENT,
                changed_by="operator",
                at=clock.now(),
            )
    with tenant_tx(app_pool, church.tenant_id) as conn:
        assert T.switches(conn) == Switches(False, False)


@pytest.mark.parametrize("call", ["get_tenant", "get_settings", "get_policy", "get_profile"])
def test_a_churchs_readers_find_nothing_in_service_scope(app_pool: Pool, call: str) -> None:
    with pytest.raises(NotFound), service_tx(app_pool) as conn:
        getattr(T, call)(conn)


def test_church_readers_and_writers_find_nothing_in_service_scope(
    app_pool: Pool, clock: FakeClock
) -> None:
    with pytest.raises(NotFound), service_tx(app_pool) as conn:
        T.require_giving_enabled(conn)
    with pytest.raises(NotFound), service_tx(app_pool) as conn:
        T.update_settings(conn, at=clock.now(), limits=Limits())
    with pytest.raises(NotFound), service_tx(app_pool) as conn:
        T.set_church_switches(conn, at=clock.now(), giving_enabled=True)


# --- Settings --------------------------------------------------------------------------------


def test_each_setting_changes_alone(app_pool: Pool, clock: FakeClock) -> None:
    church = make_church(app_pool, clock)
    later = clock.advance(timedelta(hours=1))
    new = {
        "profile": church_profile(42),
        "policy": ChurchPolicy(
            widen={Role.LEADER: frozenset({Action.VIEW_DEPOSITS})}, reviewer_enabled=True
        ),
        "features": Features(card=False, cover_fee=False),
        "fee_rates": FeeRates(bank=FeeRate(BasisPoints(80), Cents(0), Cents(400))),
        "limits": Limits(Cents(1_000), Cents(500_000), Cents(2_000_000)),
        "time_zone": "America/Los_Angeles",
    }
    with tenant_tx(app_pool, church.tenant_id) as conn:
        before = T.get_settings(conn)
        expected = {name: getattr(before, name) for name in new}
        for name, value in new.items():
            after = T.update_settings(conn, at=later, **{name: value})  # type: ignore[arg-type]
            expected[name] = value
            assert {key: getattr(after, key) for key in new} == expected
            assert after.updated_at == later
        unchanged = T.update_settings(conn, at=clock.now())
    assert unchanged == settings_of(app_pool, church.tenant_id)
    assert {key: getattr(unchanged, key) for key in new} == new


def settings_of(pool: Pool, tenant_id: TenantId) -> TenantSettings:
    with tenant_tx(pool, tenant_id) as conn:
        return T.get_settings(conn)


def test_a_bad_setting_is_refused_and_nothing_changes(app_pool: Pool, clock: FakeClock) -> None:
    church = make_church(app_pool, clock)
    before = settings_of(app_pool, church.tenant_id)
    tampered = ChurchPolicy()
    object.__setattr__(tampered, "widen", {Role.GIVER: frozenset({Action.VIEW_TOTALS})})
    floor = ChurchPolicy()
    object.__setattr__(floor, "small_group_threshold", 2)
    no_method = Features()
    object.__setattr__(no_method, "card", False)
    object.__setattr__(no_method, "bank", False)
    for bad in (
        {"policy": tampered},
        {"policy": floor},
        {"features": no_method},
        {"time_zone": "Not/AZone"},
        {"time_zone": "EST5EDT; drop"},
        {"time_zone": "EST5EDT"},  # known to Python, refused by the database's pattern
    ):
        with pytest.raises(InvalidInput), tenant_tx(app_pool, church.tenant_id) as conn:
            T.update_settings(conn, at=clock.now(), **bad)  # type: ignore[arg-type]
    with pytest.raises(InvalidInput), tenant_tx(app_pool, church.tenant_id) as conn:
        T.update_settings(conn, at=clock.now().replace(tzinfo=None), limits=Limits())
    assert settings_of(app_pool, church.tenant_id) == before


def test_a_setting_stored_badly_is_refused_when_read(app_pool: Pool, clock: FakeClock) -> None:
    church = make_church(app_pool, clock)
    with tenant_tx(app_pool, church.tenant_id) as conn:
        conn.execute(
            "update tenant_settings set policy = %s",
            (json.dumps({**ChurchPolicy().to_json(), "extra": True}),),
        )
        with pytest.raises(InvalidInput):
            T.get_settings(conn)
        with pytest.raises(InvalidInput):
            T.get_policy(conn)
        conn.execute(
            "update tenant_settings set policy = %s, features = %s",
            (json.dumps(ChurchPolicy().to_json()), json.dumps({"version": 1})),
        )
        with pytest.raises(InvalidInput):
            T.get_settings(conn)
        with pytest.raises(InvalidInput):
            T.require_giving_enabled(conn)


def test_a_church_sees_and_changes_only_its_own_settings(app_pool: Pool, clock: FakeClock) -> None:
    a, b = make_church(app_pool, clock), make_church(app_pool, clock)
    with tenant_tx(app_pool, a.tenant_id) as conn:
        T.update_settings(conn, at=clock.now(), limits=Limits(Cents(777), Cents(888), Cents(999)))
        assert T.get_tenant(conn).id == a.tenant_id
    with tenant_tx(app_pool, b.tenant_id) as conn:
        assert T.get_settings(conn).limits == Limits()
        assert T.get_tenant(conn).id == b.tenant_id


def test_the_church_switches(app_pool: Pool, clock: FakeClock) -> None:
    church = make_church(app_pool, clock)
    with tenant_tx(app_pool, church.tenant_id) as conn:
        s = T.set_church_switches(conn, at=clock.now(), giving_enabled=True)
        assert (s.giving_enabled, s.recurring_paused) == (True, False)
        s = T.set_church_switches(conn, at=clock.now(), recurring_paused=True)
        assert (s.giving_enabled, s.recurring_paused) == (True, True)
        s = T.set_church_switches(conn, at=clock.now())
        assert (s.giving_enabled, s.recurring_paused) == (True, True)
        s = T.set_church_switches(
            conn, at=clock.now(), giving_enabled=False, recurring_paused=False
        )
        assert (s.giving_enabled, s.recurring_paused) == (False, False)
        with pytest.raises(InvalidInput):
            T.set_church_switches(conn, at=clock.now(), giving_enabled=1)  # type: ignore[arg-type]


# --- Status ----------------------------------------------------------------------------------


def test_a_church_cannot_be_activated_with_an_unsafe_key(app_pool: Pool, clock: FakeClock) -> None:
    tenant_id = new_church(app_pool, clock, profile=church_profile(3))
    unsafe = [
        Capabilities(**{**SAFE_JSON, flag: True, "key_kind": KeyKind.RESTRICTED})  # type: ignore[arg-type]
        for flag in ("can_refund", "can_payout", "can_transfer", "can_edit_bank")
    ] + [
        Capabilities(**{**SAFE_JSON, "key_kind": KeyKind.UNRESTRICTED}),  # type: ignore[arg-type]
        Capabilities(**{**SAFE_JSON, "key_kind": KeyKind.RESTRICTED,  # type: ignore[arg-type]
                        "can_create_payments": False}),
    ]  # fmt: skip
    for caps in unsafe:
        with tenant_tx(app_pool, tenant_id) as conn:
            add_account(conn, tenant_id, clock, caps)
        with pytest.raises(errors.CheckViolation), tenant_tx(app_pool, tenant_id) as conn:
            conn.execute("update provider_accounts set status = 'active'")
    for scope in ("church", "operator"):
        with pytest.raises(Conflict, match="verified, safe processor account"):
            if scope == "church":
                with tenant_tx(app_pool, tenant_id) as conn:
                    T.set_status(conn, tenant_id, TenantStatus.ACTIVE, at=clock.now())
            else:
                with service_tx(app_pool) as conn:
                    T.set_status(conn, tenant_id, TenantStatus.ACTIVE, at=clock.now())
    with tenant_tx(app_pool, tenant_id) as conn:
        assert T.get_tenant(conn).status is TenantStatus.PENDING


def test_a_church_needs_a_complete_profile_to_be_activated(
    app_pool: Pool, clock: FakeClock
) -> None:
    tenant_id = new_church(app_pool, clock, profile=ChurchProfile(legal_name="Test Church"))
    with tenant_tx(app_pool, tenant_id) as conn:
        account_for(conn, tenant_id, clock)
        prepare_for_activation(conn, tenant_id, clock)
        with pytest.raises(Conflict, match="complete profile"):
            T.set_status(conn, tenant_id, TenantStatus.ACTIVE, at=clock.now())
        T.update_settings(conn, at=clock.now(), profile=church_profile(3))
        T.set_status(conn, tenant_id, TenantStatus.ACTIVE, at=clock.now())
        assert T.get_tenant(conn).status is TenantStatus.ACTIVE


def test_a_church_moves_itself_only_between_pending_and_active(
    app_pool: Pool, clock: FakeClock
) -> None:
    tenant_id = ready_church(app_pool, clock)
    for target in (TenantStatus.SUSPENDED, TenantStatus.CLOSED):
        with pytest.raises(PermissionDenied), tenant_tx(app_pool, tenant_id) as conn:
            T.set_status(conn, tenant_id, target, at=clock.now())
    with tenant_tx(app_pool, tenant_id) as conn:
        T.set_status(conn, tenant_id, TenantStatus.PENDING, at=clock.now())
        T.set_status(conn, tenant_id, TenantStatus.ACTIVE, at=clock.now())
    with service_tx(app_pool) as conn:
        T.set_status(conn, tenant_id, TenantStatus.SUSPENDED, at=clock.now())
    with pytest.raises(PermissionDenied), tenant_tx(app_pool, tenant_id) as conn:
        T.set_status(conn, tenant_id, TenantStatus.ACTIVE, at=clock.now())
    with tenant_tx(app_pool, tenant_id) as conn:
        assert T.get_tenant(conn).status is TenantStatus.SUSPENDED
    with service_tx(app_pool) as conn:
        T.set_status(conn, tenant_id, TenantStatus.ACTIVE, at=clock.now())
        T.set_status(conn, tenant_id, TenantStatus.CLOSED, at=clock.now())
        with pytest.raises(Conflict, match="not allowed"):
            T.set_status(conn, tenant_id, TenantStatus.ACTIVE, at=clock.now())
        with pytest.raises(Conflict, match="not allowed"):
            T.set_status(conn, tenant_id, TenantStatus.CLOSED, at=clock.now())


def test_a_church_cannot_change_another_churchs_status(app_pool: Pool, clock: FakeClock) -> None:
    a, b = make_church(app_pool, clock), make_church(app_pool, clock)
    with pytest.raises(NotFound), tenant_tx(app_pool, a.tenant_id) as conn:
        T.set_status(conn, b.tenant_id, TenantStatus.CLOSED, at=clock.now())
    with pytest.raises(NotFound), service_tx(app_pool) as conn:
        T.set_status(conn, TenantId(new_uuid()), TenantStatus.CLOSED, at=clock.now())
    with pytest.raises(InvalidInput), service_tx(app_pool) as conn:
        T.set_status(conn, a.tenant_id, TenantStatus.CLOSED, at=clock.now().replace(tzinfo=None))
    with service_tx(app_pool) as conn:
        b_now = T.tenant_by_slug(conn, b.slug)
    assert b_now is not None
    assert b_now.status is TenantStatus.PENDING


def _wait_until_blocked(pool_conninfo: str, marker: str) -> None:
    with psycopg.Connection.connect(pool_conninfo, autocommit=True) as watcher:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            row = watcher.execute(
                "select count(*) from pg_stat_activity"
                " where application_name = %s and wait_event_type = 'Lock'",
                (marker,),
            ).fetchone()
            if row and row[0]:
                return
            time.sleep(0.02)
    raise AssertionError("the church's change never waited")


def test_a_church_cannot_slip_past_a_suspension_in_flight(
    app_pool: Pool, test_db: object, clock: FakeClock
) -> None:
    """The operator activates then suspends a church in one transaction. A church's own
    "activate" that started meanwhile must see the suspension, not the old ``pending``."""
    tenant_id = new_church(app_pool, clock, profile=church_profile(4))
    with tenant_tx(app_pool, tenant_id) as conn:
        account_for(conn, tenant_id, clock)
        prepare_for_activation(conn, tenant_id, clock)
    app_url: str = test_db.app_url  # type: ignore[attr-defined]
    outcome: list[BaseException | None] = []
    with service_tx(app_pool) as operator:
        T.set_status(operator, tenant_id, TenantStatus.ACTIVE, at=clock.now())
        T.set_status(operator, tenant_id, TenantStatus.SUSPENDED, at=clock.now())

        def church_activates() -> None:
            with psycopg.Connection.connect(
                app_url, autocommit=True, application_name="tenancy-race"
            ) as raw:
                pool = _OneConnection(raw)
                try:
                    with tenant_tx(pool, tenant_id) as conn:  # type: ignore[arg-type]
                        T.set_status(conn, tenant_id, TenantStatus.ACTIVE, at=clock.now())
                    outcome.append(None)
                except BaseException as exc:  # noqa: BLE001 - handed to the test thread
                    outcome.append(exc)

        worker = threading.Thread(target=church_activates)
        worker.start()
        _wait_until_blocked(app_url, "tenancy-race")
    worker.join(10)
    assert len(outcome) == 1
    assert isinstance(outcome[0], PermissionDenied)
    with tenant_tx(app_pool, tenant_id) as conn:
        assert T.get_tenant(conn).status is TenantStatus.SUSPENDED


class _OneConnection:
    """Just enough of a pool for ``tenant_tx`` over one connection with a known name."""

    def __init__(self, conn: Conn) -> None:
        self._conn = conn

    def connection(self) -> _Hold:
        return _Hold(self._conn)


class _Hold:
    def __init__(self, conn: Conn) -> None:
        self._conn = conn

    def __enter__(self) -> Conn:
        return self._conn

    def __exit__(self, *exc: object) -> None:
        return None


# --- The gate every package calls ------------------------------------------------------------


def test_giving_needs_an_active_church_with_giving_switched_on(
    app_pool: Pool, clock: FakeClock
) -> None:
    church = make_church(app_pool, clock)
    with (
        pytest.raises(SwitchedOff, match="church_not_active"),
        tenant_tx(app_pool, church.tenant_id) as conn,
    ):
        T.require_giving_enabled(conn)
    tenant_id = new_church(app_pool, clock, profile=church_profile(5))
    activate(app_pool, clock, tenant_id)
    with (
        pytest.raises(SwitchedOff, match="church_giving_off"),
        tenant_tx(app_pool, tenant_id) as conn,
    ):
        T.require_giving_enabled(conn)
    with tenant_tx(app_pool, tenant_id) as conn:
        T.set_church_switches(conn, at=clock.now(), giving_enabled=True, recurring_paused=True)
        settings = T.require_giving_enabled(conn)
        assert settings.tenant_id == tenant_id
        with pytest.raises(SwitchedOff, match="recurring_paused"):
            T.require_giving_enabled(conn, recurring=True)
        T.set_church_switches(conn, at=clock.now(), recurring_paused=False)
        assert T.require_giving_enabled(conn, recurring=True).tenant_id == tenant_id


@pytest.mark.usefixtures("global_switches")
def test_the_global_switches_stop_every_church(app_pool: Pool, clock: FakeClock) -> None:
    churches = [ready_church(app_pool, clock) for _ in range(3)]
    with service_tx(app_pool) as conn:
        T.set_global_switch(
            conn,
            GlobalSwitch.RECURRING_RUNS,
            off=True,
            reason=SwitchReason.MAINTENANCE,
            changed_by="operator",
            at=clock.now(),
        )
    for tenant_id in churches:
        with tenant_tx(app_pool, tenant_id) as conn:
            assert T.switches(conn) == Switches(all_giving_off=False, recurring_runs_off=True)
            T.require_giving_enabled(conn)
            with pytest.raises(SwitchedOff, match="recurring_runs_off"):
                T.require_giving_enabled(conn, recurring=True)
    with service_tx(app_pool) as conn:
        T.set_global_switch(
            conn,
            GlobalSwitch.ALL_GIVING,
            off=True,
            reason=SwitchReason.INCIDENT,
            changed_by="operator",
            at=clock.now(),
        )
        row = conn.execute(
            "select is_off, reason_code, changed_by, changed_at from service_switches"
            " where name = 'all_giving'"
        ).fetchone()
    assert row == (True, "incident", "operator", clock.now())
    for tenant_id in churches:
        for recurring in (False, True):
            with (
                pytest.raises(SwitchedOff, match="all_giving_off"),
                tenant_tx(app_pool, tenant_id) as conn,
            ):
                T.require_giving_enabled(conn, recurring=recurring)


@pytest.mark.usefixtures("global_switches")
def test_bad_switch_changes_are_refused(app_pool: Pool, clock: FakeClock) -> None:
    bad: list[dict[str, object]] = [
        {"changed_by": "Test Officer 001"},
        {"changed_by": "officer001@example.test"},
        {"reason": SwitchReason.RESOLVED},
        {"at": clock.now().replace(tzinfo=None)},
        {"off": 1},
    ]
    for change in bad:
        args: dict[str, object] = {
            "off": True,
            "reason": SwitchReason.INCIDENT,
            "changed_by": "operator",
            "at": clock.now(),
            **change,
        }
        with pytest.raises(InvalidInput), service_tx(app_pool) as conn:
            T.set_global_switch(conn, GlobalSwitch.ALL_GIVING, **args)  # type: ignore[arg-type]
    with service_tx(app_pool) as conn:
        assert T.switches(conn) == Switches(False, False)


def test_times_come_from_the_caller(app_pool: Pool, clock: FakeClock) -> None:
    later: datetime = clock.advance(timedelta(days=3))
    tenant_id = new_church(app_pool, clock)
    with tenant_tx(app_pool, tenant_id) as conn:
        assert T.get_tenant(conn).created_at == later
        assert T.get_settings(conn).updated_at == later


def test_only_settings_columns_can_be_written(app_pool: Pool, clock: FakeClock) -> None:
    church, other = make_church(app_pool, clock), make_church(app_pool, clock)
    with pytest.raises(ValueError, match="tenant_id"), tenant_tx(app_pool, church.tenant_id) as c:
        repo.update_settings(c, {"tenant_id": other.tenant_id}, clock.now())


@pytest.mark.usefixtures("global_switches")
def test_a_switch_change_outside_service_scope_never_quietly_does_nothing(
    app_pool: Pool, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Behind the scope check, the change itself must touch exactly one row: in a church's
    transaction row security hides the switches from UPDATE, and the call must not look as
    if it worked."""
    church = make_church(app_pool, clock)
    monkeypatch.setattr(Tenancy, "_require_service", staticmethod(lambda conn: None))
    with pytest.raises(PermissionDenied), tenant_tx(app_pool, church.tenant_id) as conn:
        T.set_global_switch(
            conn,
            GlobalSwitch.ALL_GIVING,
            off=True,
            reason=SwitchReason.INCIDENT,
            changed_by="operator",
            at=clock.now(),
        )
    with service_tx(app_pool) as conn:
        assert T.switches(conn) == Switches(False, False)
