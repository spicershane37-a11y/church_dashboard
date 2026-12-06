# SPDX-License-Identifier: AGPL-3.0-or-later
"""``ChurchAdmin`` (P01): each settings-screen action asks ``decide`` first, changes nothing
when refused, and writes one audit entry in the same transaction when allowed.

``decide`` is the real, pure ``authz.decide``; ``audit`` is ``StrictAudit`` (the registry's
own rules, R6; the real writer is used in ``test_tenancy_real_stack.py``). The processor
accounts are a stand-in that obeys ``ProviderAccountsApi``'s docstrings exactly and writes
real rows, so the database's own checks apply; the real P04 is used in the real-stack file.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import cast

import pytest

from giving.authz import decide as real_decide
from giving.contracts.audit import SubjectRef, canonical_json
from giving.contracts.authz import (
    Action,
    ChurchPolicy,
    Decision,
    Principal,
    PrincipalKind,
    Resource,
    Role,
)
from giving.contracts.provider import Capabilities, KeyKind, ProbedAccount, classify_key
from giving.contracts.settings import Features, FeeRate, FeeRates, Limits
from giving.contracts.states import ProcessorName, ProviderMode, TenantStatus
from giving.contracts.vault import KeyVault
from giving.contracts.webhooks import WEBHOOK_PATH
from giving.core.clock import FakeClock
from giving.core.errors import Conflict, InvalidInput, NotFound, PermissionDenied
from giving.core.ids import ProviderAccountId, TenantId, UserId, new_uuid
from giving.core.money import BasisPoints, Cents
from giving.db import service_tx, tenant_tx
from giving.db.pool import Conn, Pool
from giving.tenancy import SWITCH_OFF_WORDING, ChurchAdmin, ProcessorAdded, Tenancy
from giving.vault import LocalKeyVault, ensure_church_keys
from tests.fixtures.factories import (
    SAFE_CAPABILITIES,
    Church,
    activate_first_account,
    church_profile,
    fake_sealed,
    make_church,
    owner_tx,
    populate_church,
    prepare_for_activation,
    restricted_key,
    signed_state,
    webhook_secret,
)
from tests.fixtures.strict import StrictAudit, StrictOutbox

# The JSON form, with the route set kept as a set for the constructor.
SAFE_JSON = {**SAFE_CAPABILITIES.to_json(), "refused_routes": SAFE_CAPABILITIES.refused_routes}
UNSAFE = Capabilities(**{**SAFE_JSON, "can_refund": True,  # type: ignore[arg-type]
                         "key_kind": KeyKind.RESTRICTED})  # fmt: skip


@dataclass
class Decisions:
    """The real ``decide``, with the policy each call saw kept for the test."""

    decided: list[tuple[Action, ChurchPolicy]] = field(default_factory=list)

    def __call__(
        self, principal: Principal, action: Action, resource: Resource, policy: ChurchPolicy
    ) -> Decision:
        self.decided.append((action, policy))
        return real_decide(principal, action, resource, policy)


class StrictAccounts:
    """``ProviderAccountsApi`` as its docstrings say, on real rows, with a scripted probe:
    ``add_account`` refuses a key that is not restricted or not of ``mode``;
    ``set_webhook_secret`` only for a ``pending`` account, once; ``probe`` only a ``pending``
    account with its secret, in a transaction of its own; ``activate_probed`` only its own
    probe's result, for a still ``pending`` account, active only if usable."""

    def __init__(self) -> None:
        self.probe_result: Capabilities = SAFE_CAPABILITIES
        self.keys_seen: list[str] = []
        self.proof = object()

    def add_account(
        self,
        conn: Conn,
        *,
        processor: ProcessorName,
        mode: ProviderMode,
        api_key: str,
        webhook_secret: str | None = None,
        at: datetime,
    ) -> ProviderAccountId:
        self.keys_seen.append(api_key)  # every key handed over, even one refused here
        if classify_key(api_key) is not KeyKind.RESTRICTED:
            raise InvalidInput("not a restricted key")
        if ("_live_" in api_key) != (mode is ProviderMode.LIVE):
            raise InvalidInput("the key's mode differs")
        tenant = conn.execute("select id from tenants").fetchone()
        assert tenant is not None
        row = conn.execute(
            "insert into provider_accounts (tenant_id, processor, mode, key_sealed,"
            " webhook_secret_sealed, status, created_at, updated_at)"
            " values (%s, %s, %s, %s, %s, 'pending', %s, %s) returning id",
            (
                tenant[0],
                processor.value,
                mode.value,
                fake_sealed(),
                None if webhook_secret is None else fake_sealed(),
                at,
                at,
            ),
        ).fetchone()
        assert row is not None
        return ProviderAccountId(row[0])

    def set_webhook_secret(
        self, conn: Conn, account_id: ProviderAccountId, secret: str, *, at: datetime
    ) -> None:
        assert secret
        changed = conn.execute(
            "update provider_accounts set webhook_secret_sealed = %s, updated_at = %s"
            " where id = %s and status = 'pending' and webhook_secret_sealed is null",
            (fake_sealed(), at, account_id),
        ).rowcount
        if changed != 1:
            raise Conflict("the secret is set once, on a pending account")

    def reprobe(
        self, pool: Pool, tenant_id: TenantId, account_id: ProviderAccountId, *, at: datetime
    ) -> Capabilities:
        raise NotImplementedError

    def probe(
        self, pool: Pool, tenant_id: TenantId, account_id: ProviderAccountId
    ) -> ProbedAccount:
        with tenant_tx(pool, tenant_id) as conn:
            row = conn.execute(
                "select status, webhook_secret_sealed is not null from provider_accounts"
                " where id = %s",
                (account_id,),
            ).fetchone()
        if row is None:
            raise NotFound("no such processor account")
        if row[0] != "pending" or not row[1]:
            raise Conflict("only a pending account with its webhook signing secret is probed")
        return ProbedAccount(tenant_id, account_id, self.probe_result, None, self.proof)

    def activate_probed(
        self,
        conn: Conn,
        probed: ProbedAccount,
        *,
        at: datetime,
        by: Principal | None = None,
    ) -> Capabilities:
        """Active at once only for the church's first account (migration 0009: the only
        immediate way here, the stand-in's probe names no processor account)."""
        del by
        if probed.proof is not self.proof:
            raise InvalidInput("not a probe of this package")
        caps, account_id = probed.capabilities, probed.account_id
        row = conn.execute(
            "select status from provider_accounts where id = %s for update", (account_id,)
        ).fetchone()
        if row is None or row[0] != "pending":
            raise Conflict("only a pending account is activated")
        conn.execute(
            "update provider_accounts set capabilities = %s, capabilities_probed_at = %s,"
            " updated_at = %s where id = %s",
            (json.dumps(caps.to_json()), at, at, account_id),
        )
        first = conn.execute(
            "select not exists (select 1 from provider_accounts where activated_at is not null)"
        ).fetchone()
        if caps.is_usable() and first == (True,):
            activate_first_account(conn, account_id, at)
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
        session_id=new_uuid(),
    )


def leader(tenant_id: TenantId) -> Principal:
    return Principal(
        kind=PrincipalKind.USER,
        tenant_id=tenant_id,
        user_id=UserId(new_uuid()),
        roles=frozenset({Role.LEADER}),
        stepped_up=True,
        session_id=new_uuid(),
    )


@pytest.fixture
def decisions() -> Decisions:
    return Decisions()


@pytest.fixture
def audit() -> StrictAudit:
    return StrictAudit()


@pytest.fixture
def accounts() -> StrictAccounts:
    return StrictAccounts()


@pytest.fixture
def outbox() -> StrictOutbox:
    return StrictOutbox()


@pytest.fixture
def admin(
    decisions: Decisions, audit: StrictAudit, accounts: StrictAccounts, outbox: StrictOutbox
) -> ChurchAdmin:
    return ChurchAdmin(
        tenancy=Tenancy(),
        decide=decisions,
        audit=audit,
        vault=cast(KeyVault, object()),
        accounts=accounts,
        enqueue_email=outbox,
    )


@pytest.fixture
def signing_vault() -> LocalKeyVault:
    return LocalKeyVault.from_spec(LocalKeyVault.generate_spec())


@pytest.fixture
def signing_admin(
    decisions: Decisions,
    audit: StrictAudit,
    accounts: StrictAccounts,
    outbox: StrictOutbox,
    signing_vault: LocalKeyVault,
) -> ChurchAdmin:
    """For a policy change: the program writes the policy's MAC and the church's signed
    manifest with the church's key (fix-integrity-2 item 2), so a real vault."""
    return ChurchAdmin(
        tenancy=Tenancy(),
        decide=decisions,
        audit=audit,
        vault=signing_vault,
        accounts=accounts,
        enqueue_email=outbox,
    )


def signed_church(pool: Pool, clock: FakeClock, vault: LocalKeyVault) -> Church:
    """A church with its keys and its first signed manifest, as ``create-church`` leaves it."""
    church = make_church(pool, clock)
    with tenant_tx(pool, church.tenant_id) as conn:
        ensure_church_keys(conn, church.tenant_id, vault=vault, at=clock.now())
        signed_state(conn, church.tenant_id, vault=vault, at=clock.now())
    return church


def entries(audit: StrictAudit) -> list[tuple[str, SubjectRef, str]]:
    return [(e.action, e.subject, canonical_json(e.data)) for e in audit.entries]


def settings_of(pool: Pool, tenant_id: TenantId) -> object:
    with tenant_tx(pool, tenant_id) as conn:
        return Tenancy().get_settings(conn)


def limits_of(pool: Pool, tenant_id: TenantId) -> Limits:
    with tenant_tx(pool, tenant_id) as conn:
        return Tenancy().get_settings(conn).limits


def account_rows(pool: Pool, tenant_id: TenantId) -> list[tuple[object, ...]]:
    with tenant_tx(pool, tenant_id) as conn:
        found = conn.execute(
            "select status, webhook_secret_sealed is not null from provider_accounts"
            " order by created_at, id"
        )
        return list(found.fetchall())


NEW_LIMITS = Limits(Cents(1_000), Cents(20_000), Cents(100_000))


# --- Settings --------------------------------------------------------------------------------


def test_an_officer_changes_settings_and_it_is_recorded(
    app_pool: Pool, clock: FakeClock, admin: ChurchAdmin, audit: StrictAudit
) -> None:
    church = make_church(app_pool, clock)
    # The contact address stays: once set it changes only by the change rules (fix A).
    new_profile = replace(
        church_profile(church.number + 1),
        contact_email=church_profile(church.number).contact_email,
    )
    with tenant_tx(app_pool, church.tenant_id) as conn:
        settings = admin.change_settings(
            conn,
            officer(church.tenant_id),
            at=clock.now(),
            limits=NEW_LIMITS,
            time_zone="America/Denver",
            profile=new_profile,
            features=Features(bank=False),
        )
    assert settings.limits == NEW_LIMITS
    assert settings.time_zone == "America/Denver"
    assert (settings.profile, settings.features) == (new_profile, Features(bank=False))
    assert entries(audit) == [
        (
            "settings.update",
            SubjectRef("settings", str(church.tenant_id)),
            '{"changed":["time_zone","profile","features","limits"]}',
        )
    ]
    assert audit.entries[0].occurred_at == clock.now()


def test_a_policy_and_fee_rate_change_records_what_changed(
    app_pool: Pool,
    clock: FakeClock,
    signing_admin: ChurchAdmin,
    signing_vault: LocalKeyVault,
    audit: StrictAudit,
    outbox: StrictOutbox,
) -> None:
    """Review T8: a widening, or a new fee rate, is visible in the log as codes, and a policy
    change alerts the officers. Widening who may open names goes only through a proposal
    and a second officer's approval since migration 0009 (hardening fix A, R2 F2): even with
    a ``second`` principal, ``change_settings`` cannot make it (the database refuses)."""
    church = signed_church(app_pool, clock, signing_vault)
    widened = ChurchPolicy(widen={Role.LEADER: frozenset({Action.VIEW_DEPOSITS})})
    rates = FeeRates(card=FeeRate(BasisPoints(220), Cents(30)))
    with tenant_tx(app_pool, church.tenant_id) as conn:
        signing_admin.change_settings(
            conn, officer(church.tenant_id), at=clock.now(), policy=widened, fee_rates=rates,
        )  # fmt: skip
    assert [data for _, _, data in entries(audit)] == [
        '{"changed":["policy.widen.leader+view_deposits","fee_rates.card.pct_bp:290>220"]}'
    ]
    assert outbox.alerts() == [("policy_changed", str(church.tenant_id))]
    names = ChurchPolicy(widen={Role.LEADER: frozenset({Action.LOOK_UP_GIVER})})
    with pytest.raises(PermissionDenied), tenant_tx(app_pool, church.tenant_id) as conn:
        signing_admin.change_settings(
            conn, officer(church.tenant_id), at=clock.now(), policy=names,
            second=officer(church.tenant_id),
        )  # fmt: skip


def test_widening_who_sees_names_alone_is_refused_and_changes_nothing(
    app_pool: Pool,
    clock: FakeClock,
    signing_admin: ChurchAdmin,
    signing_vault: LocalKeyVault,
    audit: StrictAudit,
    outbox: StrictOutbox,
) -> None:
    """Review authz F11 wired at the integration: P01 calls P10's ``check_policy_change``
    before storing a policy. One officer alone cannot let leaders open names; a change that
    widens nothing sensitive needs no second officer but still alerts."""
    church = signed_church(app_pool, clock, signing_vault)
    before = settings_of(app_pool, church.tenant_id)
    widened = ChurchPolicy(widen={Role.LEADER: frozenset({Action.LOOK_UP_GIVER})})
    with pytest.raises(PermissionDenied), tenant_tx(app_pool, church.tenant_id) as conn:
        signing_admin.change_settings(
            conn, officer(church.tenant_id), at=clock.now(), policy=widened
        )
    assert settings_of(app_pool, church.tenant_id) == before
    assert (audit.entries, outbox.queued) == ([], [])
    stricter = ChurchPolicy(small_group_threshold=5)
    with tenant_tx(app_pool, church.tenant_id) as conn:
        signing_admin.change_settings(
            conn, officer(church.tenant_id), at=clock.now(), policy=stricter
        )
    assert outbox.alerts() == [("policy_changed", str(church.tenant_id))]


def test_settings_given_unchanged_are_neither_written_nor_recorded(
    app_pool: Pool, clock: FakeClock, admin: ChurchAdmin, audit: StrictAudit
) -> None:
    church = make_church(app_pool, clock)
    before = settings_of(app_pool, church.tenant_id)
    later = clock.advance(timedelta(minutes=5))
    with tenant_tx(app_pool, church.tenant_id) as conn:
        same = Tenancy().get_settings(conn)
        result = admin.change_settings(
            conn,
            officer(church.tenant_id),
            at=later,
            time_zone=same.time_zone,
            profile=same.profile,
            policy=same.policy,
            features=same.features,
            fee_rates=same.fee_rates,
            limits=same.limits,
        )
    assert result == before == settings_of(app_pool, church.tenant_id)
    assert audit.entries == []


@pytest.mark.parametrize(
    ("who", "error"),
    [("leader", PermissionDenied), ("not_stepped_up", PermissionDenied), ("other", NotFound)],
)
def test_a_refused_change_changes_nothing_and_records_nothing(
    app_pool: Pool,
    clock: FakeClock,
    admin: ChurchAdmin,
    audit: StrictAudit,
    accounts: StrictAccounts,
    who: str,
    error: type[Exception],
) -> None:
    church, other = make_church(app_pool, clock), make_church(app_pool, clock)
    with tenant_tx(app_pool, church.tenant_id) as conn:
        pending = accounts.add_account(
            conn,
            processor=ProcessorName.FAKE,
            mode=ProviderMode.TEST,
            api_key=restricted_key(9),
            at=clock.now(),
        )
    accounts.keys_seen.clear()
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
        lambda conn: admin.add_processor(
            conn,
            actor,
            processor=ProcessorName.FAKE,
            mode=ProviderMode.TEST,
            api_key=restricted_key(1),
            at=clock.now(),
        ),
        lambda conn: admin.set_processor_webhook_secret(
            conn, actor, pending, webhook_secret=webhook_secret(1), at=clock.now()
        ),
    ):
        with pytest.raises(error), tenant_tx(app_pool, church.tenant_id) as conn:
            call(conn)
    with pytest.raises(error):
        admin.activate_processor(app_pool, church.tenant_id, actor, pending, at=clock.now())
    assert limits_of(app_pool, church.tenant_id) == Limits()
    assert audit.entries == []
    assert accounts.keys_seen == []
    with tenant_tx(app_pool, church.tenant_id) as conn:
        assert not Tenancy().get_settings(conn).giving_enabled
    assert account_rows(app_pool, church.tenant_id) == [("pending", False)]


def test_the_policy_before_the_change_decides(
    app_pool: Pool,
    clock: FakeClock,
    signing_admin: ChurchAdmin,
    signing_vault: LocalKeyVault,
    decisions: Decisions,
    audit: StrictAudit,
) -> None:
    """Someone who narrows away their own ``manage_settings`` cannot use it again. (Since
    decision 18 an officer can no longer lose it, so a leader given it by the policy does.)"""
    church = signed_church(app_pool, clock, signing_vault)
    widened = ChurchPolicy(widen={Role.LEADER: frozenset({Action.MANAGE_SETTINGS})})
    with tenant_tx(app_pool, church.tenant_id) as conn:
        signing_admin.change_settings(
            conn, officer(church.tenant_id), at=clock.now(), policy=widened
        )
    actor = leader(church.tenant_id)
    narrowed = ChurchPolicy()
    with tenant_tx(app_pool, church.tenant_id) as conn:
        signing_admin.change_settings(conn, actor, at=clock.now(), policy=narrowed)
    assert decisions.decided[-1] == (Action.MANAGE_SETTINGS, widened)
    with pytest.raises(PermissionDenied), tenant_tx(app_pool, church.tenant_id) as conn:
        signing_admin.change_settings(conn, actor, at=clock.now(), policy=widened)
    assert decisions.decided[-1] == (Action.MANAGE_SETTINGS, narrowed)
    assert len(audit.entries) == 2


def test_nothing_to_change_records_nothing(
    app_pool: Pool, clock: FakeClock, admin: ChurchAdmin, decisions: Decisions, audit: StrictAudit
) -> None:
    church = make_church(app_pool, clock)
    with tenant_tx(app_pool, church.tenant_id) as conn:
        settings = admin.change_settings(conn, officer(church.tenant_id), at=clock.now())
        switches = admin.set_church_switches(conn, officer(church.tenant_id), at=clock.now())
    assert settings == switches
    assert audit.entries == []
    assert [action for action, _ in decisions.decided] == [
        Action.MANAGE_SETTINGS,
        Action.OPERATE_SWITCHES,
    ]


def test_a_bad_setting_records_nothing(
    app_pool: Pool, clock: FakeClock, admin: ChurchAdmin, audit: StrictAudit
) -> None:
    church = make_church(app_pool, clock)
    with pytest.raises(InvalidInput), tenant_tx(app_pool, church.tenant_id) as conn:
        admin.change_settings(conn, officer(church.tenant_id), at=clock.now(), time_zone="Mars/X")
    assert audit.entries == []


def test_a_policy_that_locks_officers_out_is_refused_and_changes_nothing(
    app_pool: Pool, clock: FakeClock, admin: ChurchAdmin, audit: StrictAudit
) -> None:
    """Review T4, decision 18: even a policy object forced past its own check."""
    church = make_church(app_pool, clock)
    before = settings_of(app_pool, church.tenant_id)
    for action in (Action.MANAGE_SETTINGS, Action.OPERATE_SWITCHES, Action.MANAGE_USERS):
        lockout = ChurchPolicy()
        object.__setattr__(lockout, "narrow", {Role.OFFICER: frozenset({action})})
        with (
            pytest.raises(InvalidInput, match="cannot take settings, the off switch or roles"),
            tenant_tx(app_pool, church.tenant_id) as conn,
        ):
            admin.change_settings(conn, officer(church.tenant_id), at=clock.now(), policy=lockout)
    assert settings_of(app_pool, church.tenant_id) == before
    assert audit.entries == []


def test_a_fee_rate_above_the_limits_is_refused_with_a_plain_message(
    app_pool: Pool, clock: FakeClock, admin: ChurchAdmin, audit: StrictAudit
) -> None:
    """Review T3, decision 10: the contract's own refusal reaches the screen."""
    church = make_church(app_pool, clock)
    before = settings_of(app_pool, church.tenant_id)
    greedy = FeeRates()
    object.__setattr__(greedy, "card", FeeRate(BasisPoints(9_999), Cents(1_000_000)))
    with (
        pytest.raises(InvalidInput, match="a card rate above 5% plus 100 cents is refused"),
        tenant_tx(app_pool, church.tenant_id) as conn,
    ):
        admin.change_settings(conn, officer(church.tenant_id), at=clock.now(), fee_rates=greedy)
    assert settings_of(app_pool, church.tenant_id) == before
    assert audit.entries == []


def test_the_time_zone_is_fixed_once_a_gift_has_succeeded(
    app_pool: Pool, clock: FakeClock, admin: ChurchAdmin, audit: StrictAudit
) -> None:
    church = populate_church(app_pool, clock).church
    with (
        pytest.raises(Conflict, match="cannot change once the church has received a gift"),
        tenant_tx(app_pool, church.tenant_id) as conn,
    ):
        admin.change_settings(
            conn, officer(church.tenant_id), at=clock.now(), time_zone="America/Denver"
        )
    with tenant_tx(app_pool, church.tenant_id) as conn:
        assert Tenancy().get_settings(conn).time_zone == "America/New_York"
    assert audit.entries == []


# --- Switches and status ---------------------------------------------------------------------


def test_the_church_switches_are_recorded(
    app_pool: Pool, clock: FakeClock, admin: ChurchAdmin, decisions: Decisions, audit: StrictAudit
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
    assert [(action, data) for action, _, data in entries(audit)] == [
        ("switch.church", '{"giving_enabled":true}'),
        ("switch.church", '{"recurring_paused":true}'),
    ]
    assert decisions.decided[0][0] is Action.OPERATE_SWITCHES


def test_the_switch_screen_says_that_days_recurring_gifts_are_skipped() -> None:
    """Decision 35."""
    assert "skipped, not made up later" in SWITCH_OFF_WORDING
    assert SWITCH_OFF_WORDING.startswith("DRAFT")


def test_activation_needs_a_fresh_code(
    app_pool: Pool, clock: FakeClock, admin: ChurchAdmin, decisions: Decisions, audit: StrictAudit
) -> None:
    """Contract-gaps 60: ``ACTIVATION_ACTION`` (``manage_settings``) with a step-up."""
    church = make_church(app_pool, clock)
    with pytest.raises(PermissionDenied), tenant_tx(app_pool, church.tenant_id) as conn:
        admin.set_church_status(
            conn, officer(church.tenant_id, stepped_up=False), TenantStatus.ACTIVE, at=clock.now()
        )
    assert decisions.decided[-1][0] is Action.MANAGE_SETTINGS
    assert audit.entries == []


@pytest.mark.parametrize("missing", ["officer", "keys"])
def test_activation_without_an_officer_or_keys_gives_the_plain_reason(
    app_pool: Pool, clock: FakeClock, admin: ChurchAdmin, audit: StrictAudit, missing: str
) -> None:
    """Decision 27 and 26: the database refuses, the screen says why in plain words."""
    church = make_church(app_pool, clock)
    actor = officer(church.tenant_id)
    with tenant_tx(app_pool, church.tenant_id) as conn:
        Tenancy().update_settings(conn, at=clock.now(), profile=church_profile(church.number))
        added = admin.add_processor(
            conn,
            actor,
            processor=ProcessorName.FAKE,
            mode=ProviderMode.TEST,
            api_key=restricted_key(5),
            at=clock.now(),
        )
        admin.set_processor_webhook_secret(
            conn, actor, added.account_id, webhook_secret=webhook_secret(5), at=clock.now()
        )
    admin.activate_processor(app_pool, church.tenant_id, actor, added.account_id, at=clock.now())
    with tenant_tx(app_pool, church.tenant_id) as conn:
        if missing == "officer":
            prepare_for_activation(conn, church.tenant_id, clock)
        else:
            prepare_for_activation(conn, church.tenant_id, clock, keys=False)
    if missing == "officer":
        with owner_tx(church.tenant_id) as owner:  # past migration 0012's guard, as the owner
            owner.execute("update users set status = 'disabled'")
    with (
        pytest.raises(Conflict, match="its data keys and at least one active officer"),
        tenant_tx(app_pool, church.tenant_id) as conn,
    ):
        admin.set_church_status(conn, actor, TenantStatus.ACTIVE, at=clock.now())
    assert [action for action, _, _ in entries(audit)][-1] == "processor.connect"


def test_a_church_cannot_suspend_or_close_itself_through_the_screen(
    app_pool: Pool, clock: FakeClock, admin: ChurchAdmin, audit: StrictAudit
) -> None:
    church = make_church(app_pool, clock)
    for status in (TenantStatus.SUSPENDED, TenantStatus.CLOSED):
        with pytest.raises(PermissionDenied), tenant_tx(app_pool, church.tenant_id) as conn:
            admin.set_church_status(conn, officer(church.tenant_id), status, at=clock.now())
    with pytest.raises(InvalidInput), tenant_tx(app_pool, church.tenant_id) as conn:
        admin.set_church_status(
            conn,
            officer(church.tenant_id),
            "deleted",  # type: ignore[arg-type]
            at=clock.now(),
        )
    assert audit.entries == []
    with service_tx(app_pool) as conn:
        found = Tenancy().tenant_by_slug(conn, church.slug)
    assert found is not None
    assert found.status is TenantStatus.PENDING


# --- Connecting a processor, in three steps (contract-gaps 14) -------------------------------


def test_connecting_a_safe_key_in_three_steps_then_activating_the_church(
    app_pool: Pool,
    clock: FakeClock,
    admin: ChurchAdmin,
    decisions: Decisions,
    audit: StrictAudit,
) -> None:
    church = make_church(app_pool, clock)
    actor = officer(church.tenant_id)
    with tenant_tx(app_pool, church.tenant_id) as conn:
        Tenancy().update_settings(conn, at=clock.now(), profile=church_profile(church.number))
        added = admin.add_processor(
            conn,
            actor,
            processor=ProcessorName.FAKE,
            mode=ProviderMode.TEST,
            api_key=restricted_key(2),
            at=clock.now(),
        )
    assert added == ProcessorAdded(
        added.account_id,
        WEBHOOK_PATH.format(tenant_id=church.tenant_id, provider_account_id=added.account_id),
    )
    assert account_rows(app_pool, church.tenant_id) == [("pending", False)]
    with tenant_tx(app_pool, church.tenant_id) as conn:
        admin.set_processor_webhook_secret(
            conn, actor, added.account_id, webhook_secret=webhook_secret(2), at=clock.now()
        )
    outcome = admin.activate_processor(
        app_pool, church.tenant_id, actor, added.account_id, at=clock.now()
    )
    with tenant_tx(app_pool, church.tenant_id) as conn:
        prepare_for_activation(conn, church.tenant_id, clock)
        admin.set_church_status(conn, actor, TenantStatus.ACTIVE, at=clock.now())
        assert Tenancy().get_tenant(conn).status is TenantStatus.ACTIVE
    assert outcome.active
    assert outcome.capabilities == SAFE_CAPABILITIES
    account = SubjectRef("processor_account", str(added.account_id))
    assert entries(audit) == [
        (
            "manage_processor",
            account,
            f'{{"change":"added","provider_account_id":"{added.account_id}"}}',
        ),
        (
            "manage_processor",
            account,
            f'{{"change":"webhook_secret_set","provider_account_id":"{added.account_id}"}}',
        ),
        (
            "processor.connect",
            account,
            f'{{"provider_account_id":"{added.account_id}","usable":true}}',
        ),
        (
            "church.status",
            SubjectRef("church", str(church.tenant_id)),
            '{"from_status":"pending","to_status":"active"}',
        ),
    ]
    assert [action for action, _ in decisions.decided] == [
        # add, secret, and activation asks twice: before the key is opened and again in the
        # transaction that stores the probe's result (R5: none is open during the probe).
        *[Action.MANAGE_PROCESSOR] * 4,
        Action.MANAGE_SETTINGS,
    ]


def test_an_unsafe_key_is_recorded_and_the_church_cannot_activate(
    app_pool: Pool,
    clock: FakeClock,
    admin: ChurchAdmin,
    audit: StrictAudit,
    accounts: StrictAccounts,
) -> None:
    church = make_church(app_pool, clock)
    actor = officer(church.tenant_id)
    accounts.probe_result = UNSAFE
    with tenant_tx(app_pool, church.tenant_id) as conn:
        added = admin.add_processor(
            conn,
            actor,
            processor=ProcessorName.FAKE,
            mode=ProviderMode.TEST,
            api_key=restricted_key(3),
            at=clock.now(),
        )
        admin.set_processor_webhook_secret(
            conn, actor, added.account_id, webhook_secret=webhook_secret(3), at=clock.now()
        )
    outcome = admin.activate_processor(
        app_pool, church.tenant_id, actor, added.account_id, at=clock.now()
    )
    assert not outcome.active
    assert entries(audit)[-1][2] == (
        f'{{"provider_account_id":"{added.account_id}","usable":false}}'
    )
    with pytest.raises(Conflict, match="safe"), tenant_tx(app_pool, church.tenant_id) as conn:
        admin.set_church_status(conn, actor, TenantStatus.ACTIVE, at=clock.now())
    assert len(audit.entries) == 3


def test_an_account_cannot_be_activated_before_its_webhook_secret(
    app_pool: Pool, clock: FakeClock, admin: ChurchAdmin, audit: StrictAudit
) -> None:
    """An account without its webhook secret is refused before any key is opened (P04's
    ``probe``; the database refuses it too, migration 0002); the screen says what to do."""
    church = make_church(app_pool, clock)
    actor = officer(church.tenant_id)
    with tenant_tx(app_pool, church.tenant_id) as conn:
        added = admin.add_processor(
            conn,
            actor,
            processor=ProcessorName.FAKE,
            mode=ProviderMode.TEST,
            api_key=restricted_key(8),
            at=clock.now(),
        )
    with pytest.raises(Conflict, match="webhook signing secret"):
        admin.activate_processor(
            app_pool, church.tenant_id, actor, added.account_id, at=clock.now()
        )
    with tenant_tx(app_pool, church.tenant_id) as conn:
        admin.set_processor_webhook_secret(
            conn, actor, added.account_id, webhook_secret=webhook_secret(8), at=clock.now()
        )
    assert admin.activate_processor(
        app_pool, church.tenant_id, actor, added.account_id, at=clock.now()
    ).active
    assert [action for action, _, _ in entries(audit)] == [
        "manage_processor",
        "manage_processor",
        "processor.connect",
    ]


def test_a_second_webhook_secret_is_refused_and_not_recorded(
    app_pool: Pool, clock: FakeClock, admin: ChurchAdmin, audit: StrictAudit
) -> None:
    church = make_church(app_pool, clock)
    actor = officer(church.tenant_id)
    with tenant_tx(app_pool, church.tenant_id) as conn:
        added = admin.add_processor(
            conn,
            actor,
            processor=ProcessorName.FAKE,
            mode=ProviderMode.TEST,
            api_key=restricted_key(6),
            at=clock.now(),
        )
        admin.set_processor_webhook_secret(
            conn, actor, added.account_id, webhook_secret=webhook_secret(6), at=clock.now()
        )
    with pytest.raises(Conflict), tenant_tx(app_pool, church.tenant_id) as conn:
        admin.set_processor_webhook_secret(
            conn, actor, added.account_id, webhook_secret=webhook_secret(7), at=clock.now()
        )
    assert len(audit.entries) == 2


@pytest.mark.parametrize("key", ["sk_test_FAKE001", "pk_test_FAKE001", "FAKE001", ""])
def test_only_a_restricted_key_is_passed_on(
    app_pool: Pool,
    clock: FakeClock,
    admin: ChurchAdmin,
    audit: StrictAudit,
    accounts: StrictAccounts,
    key: str,
) -> None:
    church = make_church(app_pool, clock)
    with pytest.raises(InvalidInput) as refused, tenant_tx(app_pool, church.tenant_id) as conn:
        admin.add_processor(
            conn,
            officer(church.tenant_id),
            processor=ProcessorName.FAKE,
            mode=ProviderMode.TEST,
            api_key=key,
            at=clock.now(),
        )
    assert accounts.keys_seen == []
    assert audit.entries == []
    if key:
        assert key not in str(refused.value)
