# SPDX-License-Identifier: AGPL-3.0-or-later
"""``ChurchAdmin`` (P01): each settings-screen action asks ``decide`` first, changes nothing
when refused, and writes one audit entry in the same transaction when allowed.

``decide``, ``audit`` and the processor accounts belong to other packages (P10, P04); here
they are small in-test fakes that follow their contracts."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import cast

import pytest

from giving.authz import decide as real_decide
from giving.contracts.audit import JsonValue, SubjectRef, canonical_json
from giving.contracts.authz import (
    Action,
    ChurchPolicy,
    Decision,
    Principal,
    PrincipalKind,
    Resource,
    Role,
)
from giving.contracts.provider import Capabilities, KeyKind
from giving.contracts.settings import Limits
from giving.contracts.states import ProcessorName, ProviderMode, TenantStatus
from giving.contracts.vault import KeyVault
from giving.core.clock import FakeClock
from giving.core.errors import Conflict, InvalidInput, NotFound, PermissionDenied
from giving.core.ids import ProviderAccountId, TenantId, UserId, new_uuid
from giving.core.money import Cents
from giving.db import service_tx, tenant_tx
from giving.db.pool import Conn, Pool
from giving.tenancy import ChurchAdmin, Tenancy
from tests.fixtures.factories import (
    SAFE_CAPABILITIES,
    fake_sealed,
    make_church,
    prepare_for_activation,
    restricted_key,
    webhook_secret,
)
from tests.fixtures.strict import StrictAudit

# The JSON form, with the route set kept as a set for the constructor.
SAFE_JSON = {**SAFE_CAPABILITIES.to_json(), "refused_routes": SAFE_CAPABILITIES.refused_routes}
UNSAFE = Capabilities(**{**SAFE_JSON, "can_refund": True,  # type: ignore[arg-type]
                         "key_kind": KeyKind.RESTRICTED})  # fmt: skip


def fake_decide(
    principal: Principal, action: Action, resource: Resource, policy: ChurchPolicy
) -> Decision:
    """The real, pure ``authz.decide`` (R6: no stand-in where the real one exists)."""
    return real_decide(principal, action, resource, policy)


@dataclass
class Recorder:
    decided: list[tuple[Action, ChurchPolicy]] = field(default_factory=list)
    entries: list[tuple[str, SubjectRef, str, datetime]] = field(default_factory=list)

    def decide(
        self, principal: Principal, action: Action, resource: Resource, policy: ChurchPolicy
    ) -> Decision:
        self.decided.append((action, policy))
        return fake_decide(principal, action, resource, policy)

    def audit(
        self,
        conn: Conn,
        *,
        actor: Principal,
        action: str,
        subject: SubjectRef,
        data: Mapping[str, JsonValue],
        occurred_at: datetime,
        vault: KeyVault,
    ) -> int:
        conn.execute("select 1")  # in the caller's transaction
        # R6: refuse what the real writer refuses (the one registry, decision 39).
        StrictAudit()(conn, actor=actor, action=action, subject=subject, data=data,
                      occurred_at=occurred_at, vault=vault)  # fmt: skip
        self.entries.append((action, subject, canonical_json(data), occurred_at))
        return len(self.entries)


@dataclass
class FakeAccounts:
    """``ProviderAccountsApi`` with a scripted probe result."""

    probe_result: Capabilities = SAFE_CAPABILITIES
    keys_seen: list[str] = field(default_factory=list)

    def add_account(
        self,
        conn: Conn,
        *,
        processor: ProcessorName,
        mode: ProviderMode,
        api_key: str,
        webhook_secret: str,
        at: datetime,
    ) -> ProviderAccountId:
        self.keys_seen.append(api_key)
        tenant = conn.execute("select id from tenants").fetchone()
        assert tenant is not None
        row = conn.execute(
            "insert into provider_accounts (tenant_id, processor, mode, key_sealed,"
            " webhook_secret_sealed, status, created_at, updated_at)"
            " values (%s, %s, %s, %s, %s, 'pending', %s, %s) returning id",
            (tenant[0], processor.value, mode.value, fake_sealed(), fake_sealed(), at, at),
        ).fetchone()
        assert row is not None
        return ProviderAccountId(row[0])

    def probe_and_activate(
        self, conn: Conn, account_id: ProviderAccountId, *, at: datetime
    ) -> Capabilities:
        caps = self.probe_result
        conn.execute(
            "update provider_accounts set capabilities = %s, capabilities_probed_at = %s,"
            " status = %s, updated_at = %s where id = %s",
            (
                json.dumps(caps.to_json()),
                at,
                "active" if caps.is_usable() else "pending",
                at,
                account_id,
            ),
        )
        return caps

    def disable_account(self, conn: Conn, account_id: ProviderAccountId, *, at: datetime) -> None:
        raise NotImplementedError


def officer(tenant_id: TenantId, *, stepped_up: bool = True) -> Principal:
    return Principal(
        kind=PrincipalKind.USER,
        tenant_id=tenant_id,
        user_id=UserId(new_uuid()),
        roles=frozenset({Role.OFFICER}),
        stepped_up=stepped_up,
    )


def leader(tenant_id: TenantId) -> Principal:
    return Principal(
        kind=PrincipalKind.USER,
        tenant_id=tenant_id,
        user_id=UserId(new_uuid()),
        roles=frozenset({Role.LEADER}),
        stepped_up=True,
    )


@pytest.fixture
def rec() -> Recorder:
    return Recorder()


@pytest.fixture
def accounts() -> FakeAccounts:
    return FakeAccounts()


@pytest.fixture
def admin(rec: Recorder, accounts: FakeAccounts) -> ChurchAdmin:
    return ChurchAdmin(
        tenancy=Tenancy(),
        decide=rec.decide,
        audit=rec.audit,
        vault=cast(KeyVault, object()),
        accounts=accounts,
    )


def limits_of(pool: Pool, tenant_id: TenantId) -> Limits:
    with tenant_tx(pool, tenant_id) as conn:
        return Tenancy().get_settings(conn).limits


NEW_LIMITS = Limits(Cents(1_000), Cents(20_000), Cents(100_000))


def test_an_officer_changes_settings_and_it_is_recorded(
    app_pool: Pool, clock: FakeClock, admin: ChurchAdmin, rec: Recorder
) -> None:
    church = make_church(app_pool, clock)
    with tenant_tx(app_pool, church.tenant_id) as conn:
        settings = admin.change_settings(
            conn,
            officer(church.tenant_id),
            at=clock.now(),
            limits=NEW_LIMITS,
            time_zone="America/Denver",
        )
    assert settings.limits == NEW_LIMITS
    assert settings.time_zone == "America/Denver"
    assert rec.entries == [
        (
            "settings.update",
            SubjectRef("settings", str(church.tenant_id)),
            '{"changed":["time_zone","limits"]}',
            clock.now(),
        )
    ]


@pytest.mark.parametrize(
    ("who", "error"),
    [("leader", PermissionDenied), ("not_stepped_up", PermissionDenied), ("other", NotFound)],
)
def test_a_refused_change_changes_nothing_and_records_nothing(
    app_pool: Pool,
    clock: FakeClock,
    admin: ChurchAdmin,
    rec: Recorder,
    who: str,
    error: type[Exception],
) -> None:
    church, other = make_church(app_pool, clock), make_church(app_pool, clock)
    actor = {
        "leader": leader(church.tenant_id),
        "not_stepped_up": officer(church.tenant_id, stepped_up=False),
        "other": officer(other.tenant_id),
    }[who]
    with pytest.raises(error), tenant_tx(app_pool, church.tenant_id) as conn:
        admin.change_settings(conn, actor, at=clock.now(), limits=NEW_LIMITS)
    for call in (
        lambda conn: admin.set_church_switches(conn, actor, at=clock.now(), giving_enabled=True),
        lambda conn: admin.set_church_status(conn, actor, TenantStatus.ACTIVE, at=clock.now()),
        lambda conn: admin.connect_processor(
            conn,
            actor,
            processor=ProcessorName.FAKE,
            mode=ProviderMode.TEST,
            api_key=restricted_key(1),
            webhook_secret=webhook_secret(1),
            at=clock.now(),
        ),
    ):
        with pytest.raises(error), tenant_tx(app_pool, church.tenant_id) as conn:
            call(conn)
    assert limits_of(app_pool, church.tenant_id) == Limits()
    assert rec.entries == []
    with tenant_tx(app_pool, church.tenant_id) as conn:
        assert not Tenancy().get_settings(conn).giving_enabled
        assert conn.execute("select count(*) from provider_accounts").fetchone() == (0,)


def test_the_policy_before_the_change_decides(
    app_pool: Pool, clock: FakeClock, admin: ChurchAdmin, rec: Recorder
) -> None:
    """Someone who narrows away their own ``manage_settings`` cannot use it again. (Since
    decision 18 an officer can no longer lose it, so a leader given it by the policy does.)"""
    church = make_church(app_pool, clock)
    widened = ChurchPolicy(widen={Role.LEADER: frozenset({Action.MANAGE_SETTINGS})})
    with tenant_tx(app_pool, church.tenant_id) as conn:
        admin.change_settings(conn, officer(church.tenant_id), at=clock.now(), policy=widened)
    actor = leader(church.tenant_id)
    narrowed = ChurchPolicy()
    with tenant_tx(app_pool, church.tenant_id) as conn:
        admin.change_settings(conn, actor, at=clock.now(), policy=narrowed)
    assert rec.decided[-1] == (Action.MANAGE_SETTINGS, widened)
    with pytest.raises(PermissionDenied), tenant_tx(app_pool, church.tenant_id) as conn:
        admin.change_settings(conn, actor, at=clock.now(), policy=widened)
    assert rec.decided[-1] == (Action.MANAGE_SETTINGS, narrowed)
    assert len(rec.entries) == 2


def test_nothing_to_change_records_nothing(
    app_pool: Pool, clock: FakeClock, admin: ChurchAdmin, rec: Recorder
) -> None:
    church = make_church(app_pool, clock)
    with tenant_tx(app_pool, church.tenant_id) as conn:
        settings = admin.change_settings(conn, officer(church.tenant_id), at=clock.now())
        switches = admin.set_church_switches(conn, officer(church.tenant_id), at=clock.now())
    assert settings == switches
    assert rec.entries == []
    assert [action for action, _ in rec.decided] == [
        Action.MANAGE_SETTINGS,
        Action.OPERATE_SWITCHES,
    ]


def test_a_bad_setting_records_nothing(
    app_pool: Pool, clock: FakeClock, admin: ChurchAdmin, rec: Recorder
) -> None:
    church = make_church(app_pool, clock)
    with pytest.raises(InvalidInput), tenant_tx(app_pool, church.tenant_id) as conn:
        admin.change_settings(conn, officer(church.tenant_id), at=clock.now(), time_zone="Mars/X")
    assert rec.entries == []


def test_the_church_switches_are_recorded(
    app_pool: Pool, clock: FakeClock, admin: ChurchAdmin, rec: Recorder
) -> None:
    church = make_church(app_pool, clock)
    with tenant_tx(app_pool, church.tenant_id) as conn:
        settings = admin.set_church_switches(
            conn, officer(church.tenant_id), at=clock.now(), giving_enabled=True
        )
        settings = admin.set_church_switches(
            conn, officer(church.tenant_id), at=clock.now(), recurring_paused=True
        )
    assert (settings.giving_enabled, settings.recurring_paused) == (True, True)
    assert [(action, data) for action, _, data, _ in rec.entries] == [
        ("switch.church", '{"giving_enabled":true}'),
        ("switch.church", '{"recurring_paused":true}'),
    ]
    assert rec.decided[0][0] is Action.OPERATE_SWITCHES


def test_connecting_a_safe_key_then_activating_the_church(
    app_pool: Pool, clock: FakeClock, admin: ChurchAdmin, rec: Recorder
) -> None:
    church = make_church(app_pool, clock)
    actor = officer(church.tenant_id)
    with tenant_tx(app_pool, church.tenant_id) as conn:
        outcome = admin.connect_processor(
            conn,
            actor,
            processor=ProcessorName.FAKE,
            mode=ProviderMode.TEST,
            api_key=restricted_key(2),
            webhook_secret=webhook_secret(2),
            at=clock.now(),
        )
        prepare_for_activation(conn, church.tenant_id, clock)
        admin.set_church_status(conn, actor, TenantStatus.ACTIVE, at=clock.now())
        assert Tenancy().get_tenant(conn).status is TenantStatus.ACTIVE
    assert outcome.active
    assert outcome.capabilities == SAFE_CAPABILITIES
    assert [(a, s, d) for a, s, d, _ in rec.entries] == [
        (
            "processor.connect",
            SubjectRef("processor_account", str(outcome.account_id)),
            '{"usable":true}',
        ),
        (
            "church.status",
            SubjectRef("church", str(church.tenant_id)),
            '{"from_status":"pending","to_status":"active"}',
        ),
    ]
    assert rec.decided[0][0] is Action.MANAGE_PROCESSOR


def test_an_unsafe_key_is_recorded_and_the_church_cannot_activate(
    app_pool: Pool, clock: FakeClock, admin: ChurchAdmin, rec: Recorder, accounts: FakeAccounts
) -> None:
    church = make_church(app_pool, clock)
    actor = officer(church.tenant_id)
    accounts.probe_result = UNSAFE
    with tenant_tx(app_pool, church.tenant_id) as conn:
        outcome = admin.connect_processor(
            conn,
            actor,
            processor=ProcessorName.FAKE,
            mode=ProviderMode.TEST,
            api_key=restricted_key(3),
            webhook_secret=webhook_secret(3),
            at=clock.now(),
        )
    assert not outcome.active
    assert rec.entries[-1][2] == '{"usable":false}'
    with pytest.raises(Conflict, match="safe"), tenant_tx(app_pool, church.tenant_id) as conn:
        admin.set_church_status(conn, actor, TenantStatus.ACTIVE, at=clock.now())
    assert len(rec.entries) == 1


@pytest.mark.parametrize("key", ["sk_test_FAKE001", "pk_test_FAKE001", "FAKE001", ""])
def test_only_a_restricted_key_is_passed_on(
    app_pool: Pool,
    clock: FakeClock,
    admin: ChurchAdmin,
    rec: Recorder,
    accounts: FakeAccounts,
    key: str,
) -> None:
    church = make_church(app_pool, clock)
    with pytest.raises(InvalidInput) as refused, tenant_tx(app_pool, church.tenant_id) as conn:
        admin.connect_processor(
            conn,
            officer(church.tenant_id),
            processor=ProcessorName.FAKE,
            mode=ProviderMode.TEST,
            api_key=key,
            webhook_secret=webhook_secret(4),
            at=clock.now(),
        )
    assert accounts.keys_seen == []
    assert rec.entries == []
    if key:
        assert key not in str(refused.value)


def test_a_church_cannot_suspend_or_close_itself_through_the_screen(
    app_pool: Pool, clock: FakeClock, admin: ChurchAdmin, rec: Recorder
) -> None:
    church = make_church(app_pool, clock)
    for status in (TenantStatus.SUSPENDED, TenantStatus.CLOSED):
        with pytest.raises(PermissionDenied), tenant_tx(app_pool, church.tenant_id) as conn:
            admin.set_church_status(conn, officer(church.tenant_id), status, at=clock.now())
    assert rec.entries == []
    with service_tx(app_pool) as conn:
        found = Tenancy().tenant_by_slug(conn, church.slug)
    assert found is not None
    assert found.status is TenantStatus.PENDING
