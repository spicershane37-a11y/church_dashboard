# SPDX-License-Identifier: AGPL-3.0-or-later
"""Processor accounts and the factory, against the real schema as ``giving_app`` and the real
neighbours (DECISIONS-AFTER-REVIEW R6): P02's ``seal``/``open_sealed`` under a real
``LocalKeyVault`` with the church's own data keys, P10's ``AuditWriter``, P01's ``Tenancy`` and
P11's ``Outbox``, all from ``tests/fixtures/real_stack.py``. Phase 1 used stand-ins here and
missed that the real audit writer refused the key-opened entry (review P04-3)."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from giving.contracts.authz import PrincipalKind
from giving.contracts.provider import (
    Capabilities,
    KeyKind,
    MethodKind,
    ProbedAccount,
    SavedChargeRequest,
    WebhookRejected,
)
from giving.contracts.states import ProcessorName, ProviderMode, TenantStatus
from giving.contracts.vault import Sealed, SealPurpose, place
from giving.core.clock import FakeClock
from giving.core.errors import ConfigError, Conflict, InvalidInput, NotFound, SwitchedOff
from giving.core.ids import ProviderAccountId, TenantId, new_uuid
from giving.core.money import Cents
from giving.db.pool import Pool
from giving.db.tx import service_tx, tenant_tx
from giving.providers.accounts import ProviderAccounts, church_of
from giving.providers.factory import KEY_OPENED, DefaultProviderFactory, SignatureVerifier
from giving.providers.fake import FakeProvider, safe_capabilities
from giving.providers.keys import NOT_FOR_REAL_MONEY, LiveKeyRefused
from giving.providers.probe import ROUTE_PROBES
from giving.providers.rotation import provider_resealers
from giving.providers.stripe_api import LibraryStripeApi
from giving.providers.stripe_provider import StripeProvider
from giving.vault import ensure_church_keys, open_sealed, seal
from giving.vault.rotation import reseal_all, rotate_seal_key
from tests.fixtures.factories import (
    make_church,
    owner_tx,
    prepare_for_activation,
    resigned_state,
    restricted_key,
    signed_state,
    webhook_secret,
)
from tests.fixtures.real_stack import RealStack, ready_church
from tests.unit.providers.stub_http import StubHttp, error

pytestmark = pytest.mark.db

KEY = restricted_key(1)
SECRET = webhook_secret(1)


@dataclass
class World:
    stack: RealStack
    pool: Pool
    clock: FakeClock
    factory: DefaultProviderFactory
    accounts: ProviderAccounts
    stubs: dict[str, StubHttp]


@pytest.fixture
def world(real_stack: RealStack) -> World:
    stack = real_stack
    stubs: dict[str, StubHttp] = {}

    def stripe_api_for(api_key: str) -> LibraryStripeApi:
        stubs[api_key] = StubHttp()
        return LibraryStripeApi.for_key(api_key, http_client=stubs[api_key])

    factory = DefaultProviderFactory(
        vault=stack.vault,
        open_sealed=open_sealed,
        audit=stack.audit,
        clock=stack.clock,
        fakes=stack.fakes,
        stripe_api_for=stripe_api_for,
    )
    accounts = ProviderAccounts(
        vault=stack.vault,
        seal=seal,
        factory=factory,
        tenancy=stack.tenancy,
        enqueue_email=stack.outbox,
    )
    return World(stack, stack.pool, stack.clock, factory, accounts, stubs)


def new_church(world: World) -> TenantId:
    """A pending church with its first data keys (decision 26), as the operator makes it."""
    church = make_church(world.pool, world.clock)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        ensure_church_keys(conn, church.tenant_id, vault=world.stack.vault, at=world.clock.now())
        # As create-church does: its first signed manifest (fix-integrity-2).
        signed_state(conn, church.tenant_id, vault=world.stack.vault, at=world.clock.now())
    return church.tenant_id


def a_charge() -> SavedChargeRequest:
    return SavedChargeRequest(
        customer_ref="cus_FAKE001",
        payment_method_ref="pm_FAKE001",
        method_kind=MethodKind.CARD,
        amount_cents=Cents(5000),
        reference="gift-1",
        attempt_reference="attempt-1",
        description="Gift gift-1",
    )


def add(
    world: World,
    tenant_id: TenantId,
    *,
    processor: ProcessorName = ProcessorName.FAKE,
    mode: ProviderMode = ProviderMode.TEST,
    key: str = KEY,
    secret: str | None = SECRET,
) -> ProviderAccountId:
    with tenant_tx(world.pool, tenant_id) as conn:
        return world.accounts.add_account(
            conn,
            processor=processor,
            mode=mode,
            api_key=key,
            webhook_secret=secret,
            at=world.clock.now(),
        )


def row(world: World, tenant_id: TenantId, account_id: ProviderAccountId) -> dict[str, Any]:
    with tenant_tx(world.pool, tenant_id) as conn:
        cur = conn.execute("select * from provider_accounts where id = %s", (account_id,))
        found = cur.fetchone()
        assert found is not None
        assert cur.description is not None
        return {col.name: value for col, value in zip(cur.description, found, strict=True)}


def activate(world: World, tenant_id: TenantId, account_id: ProviderAccountId) -> Capabilities:
    """Probe (no transaction open, R5), then store and activate in the church's transaction."""
    probed = world.accounts.probe(world.pool, tenant_id, account_id)
    with tenant_tx(world.pool, tenant_id) as conn:
        return world.accounts.activate_probed(conn, probed, at=world.clock.now())


def audit_rows(world: World, tenant_id: TenantId) -> list[dict[str, Any]]:
    """The church's audit log as the real writer stored it."""
    with tenant_tx(world.pool, tenant_id) as conn:
        rows = conn.execute(
            "select action, actor_kind, actor_id, subject_kind, subject_id, data"
            " from audit_log order by seq"
        ).fetchall()
    keys = ("action", "actor_kind", "actor_id", "subject_kind", "subject_id", "data")
    return [dict(zip(keys, (*r[:5], json.loads(r[5])), strict=True)) for r in rows]


def key_openings(world: World, tenant_id: TenantId) -> list[dict[str, Any]]:
    return [r for r in audit_rows(world, tenant_id) if r["action"] == KEY_OPENED]


def fake_of(world: World, tenant_id: TenantId, account_id: ProviderAccountId) -> FakeProvider:
    return world.stack.fakes.provider(
        tenant_id, account_id, webhook_secret=SECRET, account_ref=None
    )


def same_account(
    world: World, tenant_id: TenantId, new: ProviderAccountId, old: ProviderAccountId
) -> None:
    """The fake processor answers ``new``'s key as the processor account ``old`` is (a new
    key for the same account): only such a replacement is made at once since hardening fix
    A; a different account waits for the change rules (``tests/web/test_account_change.py``)."""
    world.stack.fakes.provider(
        tenant_id,
        new,
        webhook_secret=SECRET,
        account_ref=fake_of(world, tenant_id, old).account_ref,
    )


# --- Adding an account ---------------------------------------------------------------------------


def test_an_added_account_is_pending_with_its_key_and_secret_sealed(world: World) -> None:
    tenant_id = new_church(world)
    account_id = add(world, tenant_id)
    stored = row(world, tenant_id, account_id)
    assert (stored["status"], stored["processor"], stored["mode"]) == ("pending", "fake", "test")
    assert stored["capabilities"] == {}
    assert stored["capabilities_probed_at"] is None
    assert stored["credential_version"] == 1
    assert KEY.encode() not in bytes(stored["key_sealed"])
    assert SECRET.encode() not in bytes(stored["webhook_secret_sealed"])
    with tenant_tx(world.pool, tenant_id) as conn:
        opened = open_sealed(
            Sealed.decode(bytes(stored["key_sealed"])),
            tenant_id=tenant_id,
            purpose=SealPurpose.PROVIDER_API_KEY,
            vault=world.stack.vault,
            conn=conn,
            bind=place(SealPurpose.PROVIDER_API_KEY, account_id),
        )
    assert opened == KEY.encode()
    assert key_openings(world, tenant_id) == []  # adding opens nothing


@pytest.mark.parametrize(
    ("processor", "mode", "key"),
    [
        (ProcessorName.STRIPE, ProviderMode.TEST, "sk_test_FAKE001"),
        (ProcessorName.STRIPE, ProviderMode.LIVE, "sk_live_FAKE001"),
        (ProcessorName.STRIPE, ProviderMode.TEST, "pk_test_FAKE001"),
        (ProcessorName.STRIPE, ProviderMode.LIVE, restricted_key(1)),  # test key, live account
        (ProcessorName.FAKE, ProviderMode.LIVE, restricted_key(1, live=True)),  # fake is test only
    ],
)
def test_an_unsafe_or_mismatched_key_is_never_stored(
    world: World, processor: ProcessorName, mode: ProviderMode, key: str
) -> None:
    tenant_id = new_church(world)
    with pytest.raises(InvalidInput) as raised:
        add(world, tenant_id, processor=processor, mode=mode, key=key)
    assert key not in str(raised.value)
    with tenant_tx(world.pool, tenant_id) as conn:
        assert conn.execute("select count(*) from provider_accounts").fetchone() == (0,)


def test_a_malformed_webhook_secret_is_refused(world: World) -> None:
    tenant_id = new_church(world)
    with pytest.raises(InvalidInput):
        add(world, tenant_id, secret="FAKE")


def test_accounts_are_managed_only_inside_one_churchs_transaction(world: World) -> None:
    new_church(world)
    new_church(world)
    with service_tx(world.pool) as conn:
        with pytest.raises(InvalidInput, match="one church"):
            church_of(conn)
        with pytest.raises(InvalidInput, match="one church"):
            world.accounts.add_account(
                conn,
                processor=ProcessorName.FAKE,
                mode=ProviderMode.TEST,
                api_key=KEY,
                webhook_secret=SECRET,
                at=world.clock.now(),
            )


# --- The webhook secret comes later (contract-gaps 14) -------------------------------------------


def test_an_account_can_be_added_before_its_webhook_secret_exists(world: World) -> None:
    tenant_id = new_church(world)
    account_id = add(world, tenant_id, secret=None)
    assert row(world, tenant_id, account_id)["webhook_secret_sealed"] is None
    with pytest.raises(Conflict, match="webhook signing secret"):
        activate(world, tenant_id, account_id)
    assert key_openings(world, tenant_id) == []  # nothing was opened or probed
    with tenant_tx(world.pool, tenant_id) as conn:
        world.accounts.set_webhook_secret(conn, account_id, SECRET, at=world.clock.now())
    assert activate(world, tenant_id, account_id).is_usable()
    assert row(world, tenant_id, account_id)["status"] == "active"


def test_the_secret_is_sealed_and_then_checks_signatures(world: World) -> None:
    tenant_id = new_church(world)
    account_id = add(world, tenant_id, secret=None)
    with tenant_tx(world.pool, tenant_id) as conn:  # opened once before the secret exists
        world.factory.provider_for_account(tenant_id, conn, account_id)
    with tenant_tx(world.pool, tenant_id) as conn:
        world.accounts.set_webhook_secret(conn, account_id, SECRET, at=world.clock.now())
    stored = row(world, tenant_id, account_id)
    assert SECRET.encode() not in bytes(stored["webhook_secret_sealed"])
    with tenant_tx(world.pool, tenant_id) as conn:
        provider = world.factory.provider_for_account(tenant_id, conn, account_id).provider
    assert isinstance(provider, FakeProvider)
    provider.charge_saved(a_charge(), idempotency_key="k1")
    [delivery] = provider.take_events()
    assert provider.verify_webhook(delivery.body, delivery.headers).type
    with tenant_tx(world.pool, tenant_id) as conn:
        verifier = world.factory.verifier_for_account(tenant_id, conn, account_id)
    assert verifier.verify_webhook(delivery.body, delivery.headers).type


def test_the_secret_is_set_once_and_only_while_pending(world: World) -> None:
    tenant_id = new_church(world)
    account_id = add(world, tenant_id, secret=None)
    with tenant_tx(world.pool, tenant_id) as conn:
        world.accounts.set_webhook_secret(conn, account_id, SECRET, at=world.clock.now())
    with tenant_tx(world.pool, tenant_id) as conn, pytest.raises(Conflict):
        world.accounts.set_webhook_secret(conn, account_id, webhook_secret(2), at=world.clock.now())
    activated = add(world, tenant_id, secret=None)
    with tenant_tx(world.pool, tenant_id) as conn:
        world.accounts.set_webhook_secret(conn, activated, SECRET, at=world.clock.now())
    activate(world, tenant_id, activated)
    with tenant_tx(world.pool, tenant_id) as conn, pytest.raises(Conflict):
        world.accounts.set_webhook_secret(conn, activated, SECRET, at=world.clock.now())


def test_a_bad_secret_or_another_churchs_account_is_refused(world: World) -> None:
    mine, theirs = new_church(world), new_church(world)
    their_account = add(world, theirs, secret=None)
    with tenant_tx(world.pool, mine) as conn, pytest.raises(NotFound):
        world.accounts.set_webhook_secret(conn, their_account, SECRET, at=world.clock.now())
    with tenant_tx(world.pool, theirs) as conn, pytest.raises(InvalidInput):
        world.accounts.set_webhook_secret(conn, their_account, "FAKE", at=world.clock.now())
    assert row(world, theirs, their_account)["webhook_secret_sealed"] is None


def test_the_database_refuses_an_active_account_without_a_secret(world: World) -> None:
    """The protection behind the Conflict above (migration 0002)."""
    tenant_id = new_church(world)
    account_id = add(world, tenant_id, secret=None)
    # Since migration 0009 only the owner may make an account active at all; the CHECK is
    # proved as the owner.
    with pytest.raises(psycopg.errors.CheckViolation), owner_tx(tenant_id) as conn:
        conn.execute(
            "update provider_accounts set status = 'active', capabilities = %s,"
            " capabilities_probed_at = now() where id = %s",
            (json.dumps(safe_capabilities().to_json()), account_id),
        )


# --- Probing and activating ----------------------------------------------------------------------


def test_a_safe_account_is_probed_activated_and_the_opening_logged_by_the_real_writer(
    world: World,
) -> None:
    """Review P04-3: the entry names the account, key version and purpose, and P10's real
    ``AuditWriter`` accepts it."""
    tenant_id = new_church(world)
    account_id = add(world, tenant_id)
    world.clock.advance(timedelta(minutes=1))
    caps = activate(world, tenant_id, account_id)
    assert caps == safe_capabilities()
    stored = row(world, tenant_id, account_id)
    assert stored["status"] == "active"
    assert Capabilities.from_json(stored["capabilities"]) == caps
    assert stored["capabilities_probed_at"] == world.clock.now()
    assert stored["updated_at"] == world.clock.now()
    [entry] = key_openings(world, tenant_id)
    assert (entry["subject_kind"], entry["subject_id"]) == ("provider_account", str(account_id))
    assert (entry["actor_kind"], entry["actor_id"]) == (PrincipalKind.SYSTEM.value, "providers")
    assert entry["data"] == {
        "provider_account_id": str(account_id),
        "processor": "fake",
        "mode": "test",
        "key_version": Sealed.decode(bytes(stored["key_sealed"])).key_version,
        "purpose": "provider.api_key",
    }
    assert world.stack.fakes.get(tenant_id, account_id).calls == ["probe_capabilities"]


def test_the_probed_account_id_is_stored(world: World) -> None:
    """Contract-gaps 72."""
    tenant_id = new_church(world)
    account_id = add(world, tenant_id)
    activate(world, tenant_id, account_id)
    expected = world.stack.fakes.get(tenant_id, account_id).account_ref
    assert row(world, tenant_id, account_id)["account_ref"] == expected


def _open_transactions(world: World) -> int:
    """How many of the program's connections sit inside a transaction right now."""
    with world.pool.connection() as other:
        row = other.execute(
            "select count(*) from pg_stat_activity where datname = current_database()"
            " and usename = 'giving_app' and state like 'idle in transaction%'"
        ).fetchone()
    assert row is not None
    return int(row[0])


def test_no_transaction_is_open_while_the_key_is_probed(world: World) -> None:
    """R5 (review P04-16): the key is opened in a committed transaction of its own, the
    processor is asked with none open, and the answer is stored afterwards."""
    tenant_id = new_church(world)
    account_id = add(world, tenant_id)
    fake = fake_of(world, tenant_id, account_id)
    probe = fake.probe_capabilities
    seen: list[int] = []

    def probe_and_look() -> Capabilities:
        seen.append(_open_transactions(world))
        return probe()

    fake.probe_capabilities = probe_and_look  # type: ignore[method-assign]
    activate(world, tenant_id, account_id)
    assert seen == [0]
    assert len(key_openings(world, tenant_id)) == 1  # committed before the probe


def test_no_transaction_is_open_while_a_key_is_probed_again(world: World) -> None:
    church = ready_church(world.stack)
    fake = world.stack.fakes.get(church.tenant_id, church.account_id)
    probe = fake.probe_capabilities
    seen: list[int] = []

    def probe_and_look() -> Capabilities:
        seen.append(_open_transactions(world))
        return probe()

    fake.probe_capabilities = probe_and_look  # type: ignore[method-assign]
    world.accounts.reprobe(world.pool, church.tenant_id, church.account_id, at=world.clock.now())
    assert seen == [0]


def test_only_a_probe_made_by_the_package_activates(world: World) -> None:
    """A hand-made "safe" result, or one probed for another church, is refused."""
    tenant_id = new_church(world)
    account_id = add(world, tenant_id)
    forged = ProbedAccount(tenant_id, account_id, safe_capabilities(), None)
    with tenant_tx(world.pool, tenant_id) as conn, pytest.raises(InvalidInput):
        world.accounts.activate_probed(conn, forged, at=world.clock.now())
    probed = world.accounts.probe(world.pool, tenant_id, account_id)
    other = new_church(world)
    with tenant_tx(world.pool, other) as conn, pytest.raises(InvalidInput):
        world.accounts.activate_probed(conn, probed, at=world.clock.now())
    assert row(world, tenant_id, account_id)["status"] == "pending"


def test_an_account_changed_while_it_was_probed_is_not_activated(world: World) -> None:
    """The row is re-checked under its lock after the probe (no transaction was open)."""
    tenant_id = new_church(world)
    account_id = add(world, tenant_id)
    probed = world.accounts.probe(world.pool, tenant_id, account_id)
    with tenant_tx(world.pool, tenant_id) as conn:
        world.accounts.disable_account(conn, account_id, at=world.clock.now())
    with tenant_tx(world.pool, tenant_id) as conn, pytest.raises(Conflict):
        world.accounts.activate_probed(conn, probed, at=world.clock.now())
    assert row(world, tenant_id, account_id)["status"] == "disabled"


def test_the_probe_runs_with_the_account_row_unlocked(world: World) -> None:
    """Review P04-16: the probe's network calls happen before the row is locked (the lock is
    taken afterwards, and the status checked again under it)."""
    tenant_id = new_church(world)
    account_id = add(world, tenant_id)
    fake = fake_of(world, tenant_id, account_id)
    probe = fake.probe_capabilities
    seen: list[bool] = []

    def probe_while_trying_the_lock() -> Capabilities:
        with world.pool.connection() as other, other.transaction():
            other.execute(
                "select set_config('app.tenant_id', %s, true),"
                " set_config('app.scope', 'tenant', true)",
                (str(tenant_id),),
            )
            try:
                other.execute(
                    "select 1 from provider_accounts where id = %s for update nowait",
                    (account_id,),
                )
                seen.append(True)
            except psycopg.errors.LockNotAvailable:
                seen.append(False)
        return probe()

    fake.probe_capabilities = probe_while_trying_the_lock  # type: ignore[method-assign]
    activate(world, tenant_id, account_id)
    assert seen == [True]


@pytest.mark.parametrize("power", ["can_refund", "can_payout", "can_transfer", "can_edit_bank"])
def test_an_account_whose_key_can_move_money_stays_pending(world: World, power: str) -> None:
    tenant_id = new_church(world)
    account_id = add(world, tenant_id)
    unsafe = replace(safe_capabilities(), **{power: True})
    fake_of(world, tenant_id, account_id).set_capabilities(unsafe)
    assert activate(world, tenant_id, account_id) == unsafe
    stored = row(world, tenant_id, account_id)
    assert stored["status"] == "pending"
    assert stored["capabilities"][power] is True  # what was found is kept for the officer


@pytest.mark.parametrize(
    "caps",
    [
        replace(safe_capabilities(), can_create_payments=False),  # cannot take gifts
        replace(safe_capabilities(), livemode=True),  # probed as live
        replace(safe_capabilities(), key_kind=KeyKind.UNRESTRICTED),
        replace(safe_capabilities(), refused_routes=frozenset()),  # decision 29
    ],
)
def test_an_account_that_cannot_take_gifts_or_is_of_the_wrong_mode_stays_pending(
    world: World, caps: Capabilities
) -> None:
    tenant_id = new_church(world)
    account_id = add(world, tenant_id)
    fake_of(world, tenant_id, account_id).set_capabilities(caps)
    activate(world, tenant_id, account_id)
    assert row(world, tenant_id, account_id)["status"] == "pending"


def test_activating_a_new_key_for_the_same_account_disables_the_old_one(world: World) -> None:
    tenant_id = new_church(world)
    first = add(world, tenant_id)
    activate(world, tenant_id, first)
    second = add(world, tenant_id)
    same_account(world, tenant_id, second, first)
    activate(world, tenant_id, second)
    assert row(world, tenant_id, first)["status"] == "disabled"
    assert row(world, tenant_id, second)["status"] == "active"


def test_a_key_for_another_account_is_stored_but_not_made_active(world: World) -> None:
    """Hardening fix A item 1: where the money goes changes only by the change rules."""
    tenant_id = new_church(world)
    first = add(world, tenant_id)
    activate(world, tenant_id, first)
    second = add(world, tenant_id)
    caps = activate(world, tenant_id, second)
    assert caps.is_usable()
    assert row(world, tenant_id, first)["status"] == "active"
    stored = row(world, tenant_id, second)
    assert (stored["status"], stored["capabilities_probed_at"]) == ("pending", world.clock.now())


def test_activating_leaves_another_churchs_active_account_alone(world: World) -> None:
    mine, theirs = new_church(world), new_church(world)
    their_account = add(world, theirs)
    activate(world, theirs, their_account)
    activate(world, mine, add(world, mine))
    assert row(world, theirs, their_account)["status"] == "active"


def test_only_a_pending_account_is_probed(world: World) -> None:
    tenant_id = new_church(world)
    account_id = add(world, tenant_id)
    activate(world, tenant_id, account_id)
    with pytest.raises(Conflict):
        activate(world, tenant_id, account_id)
    with tenant_tx(world.pool, tenant_id) as conn:
        world.accounts.disable_account(conn, account_id, at=world.clock.now())
    with pytest.raises(Conflict):
        activate(world, tenant_id, account_id)


def test_another_churchs_account_cannot_be_probed_or_disabled(world: World) -> None:
    mine, theirs = new_church(world), new_church(world)
    their_account = add(world, theirs)
    with pytest.raises(NotFound):
        activate(world, mine, their_account)
    with tenant_tx(world.pool, mine) as conn, pytest.raises(NotFound):
        world.accounts.disable_account(conn, their_account, at=world.clock.now())
    assert row(world, theirs, their_account)["status"] == "pending"


def stripe_safe_answers(account: str) -> list[tuple[str, Any, int]]:
    """What a correctly made restricted key gets from Stripe (``probe.ROUTE_PROBES``)."""
    message = f"The provided key does not have the required permissions on account '{account}'."
    denied = error(403, "invalid_request_error", message=message)
    answers: list[tuple[str, Any, int]] = [
        (f"post {path.replace('{own}', account)}", denied, 403)
        for requests in ROUTE_PROBES.values()
        for path, _params in requests
    ]
    incomplete = error(400, "invalid_request_error", "parameter_missing")
    return [
        *answers,
        ("get /v1/account", {"id": account, "object": "account"}, 200),
        ("post /v1/payment_intents", incomplete, 400),
        ("post /v1/checkout/sessions", incomplete, 400),
    ]


def church_status(world: World, tenant_id: TenantId) -> TenantStatus:
    with service_tx(world.pool) as conn:
        found = conn.execute("select status from tenants where id = %s", (tenant_id,)).fetchone()
    assert found is not None
    return TenantStatus(found[0])


def test_a_safe_stripe_key_is_activated_and_its_account_id_kept(world: World) -> None:
    """The whole Stripe path against the real schema: every money route refused (decision
    29, which migration 0002 also demands), the account id from the probe stored."""
    tenant_id = new_church(world)
    account_id = add(world, tenant_id, processor=ProcessorName.STRIPE)

    def scripted(api_key: str) -> LibraryStripeApi:
        stub = StubHttp()
        for route, body, status in stripe_safe_answers("acct_FAKE009"):
            stub.on(route, body, status)
        world.stubs[api_key] = stub
        return LibraryStripeApi.for_key(api_key, http_client=stub)

    world.factory._stripe_api_for = scripted
    caps = activate(world, tenant_id, account_id)
    assert caps.is_usable()
    stored = row(world, tenant_id, account_id)
    assert (stored["status"], stored["account_ref"]) == ("active", "acct_FAKE009")


# --- Probing again (review P04-6) -------------------------------------------------------------


def test_a_reprobe_of_a_still_safe_key_changes_nothing_but_the_record(world: World) -> None:
    church = ready_church(world.stack)
    world.clock.advance(timedelta(days=1))
    with tenant_tx(world.pool, church.tenant_id) as conn:
        before = conn.execute("select count(*) from outbox_emails").fetchone()
    caps = world.accounts.reprobe(
        world.pool, church.tenant_id, church.account_id, at=world.clock.now()
    )
    assert caps.is_usable()
    stored = row(world, church.tenant_id, church.account_id)
    assert (stored["status"], stored["capabilities_probed_at"]) == ("active", world.clock.now())
    assert church_status(world, church.tenant_id) is TenantStatus.ACTIVE
    with tenant_tx(world.pool, church.tenant_id) as conn:
        assert conn.execute("select count(*) from outbox_emails").fetchone() == before


def test_a_reprobe_that_finds_a_key_grown_unsafe_stops_the_church_and_alerts(
    world: World,
) -> None:
    church = ready_church(world.stack)
    fake = world.stack.fakes.get(church.tenant_id, church.account_id)
    fake.set_capabilities(replace(safe_capabilities(), can_refund=True))
    caps = world.accounts.reprobe(
        world.pool, church.tenant_id, church.account_id, at=world.clock.now()
    )
    assert caps.can_refund
    stored = row(world, church.tenant_id, church.account_id)
    assert stored["status"] == "pending"
    assert stored["capabilities"]["can_refund"] is True
    assert church_status(world, church.tenant_id) is TenantStatus.PENDING
    with tenant_tx(world.pool, church.tenant_id) as conn:
        alerts = conn.execute(
            "select dedupe_key from outbox_emails where kind = 'officer_alert'"
            " and dedupe_key not like 'officer_alert:account_connected:%%'"
        ).fetchall()
    assert alerts
    assert all(f"provider_key_unsafe:{church.account_id}" in a[0] for a in alerts)
    with tenant_tx(world.pool, church.tenant_id) as conn, pytest.raises(SwitchedOff):
        world.factory.provider_for(church.tenant_id, conn)  # nothing new is started


def test_a_reprobe_of_a_pending_church_leaves_its_status(world: World) -> None:
    tenant_id = new_church(world)
    account_id = add(world, tenant_id)
    activate(world, tenant_id, account_id)  # the account is active; the church still pending
    fake_of(world, tenant_id, account_id).set_capabilities(
        replace(safe_capabilities(), refused_routes=frozenset())
    )
    world.accounts.reprobe(world.pool, tenant_id, account_id, at=world.clock.now())
    assert row(world, tenant_id, account_id)["status"] == "pending"


def test_only_an_active_account_is_reprobed(world: World) -> None:
    tenant_id = new_church(world)
    account_id = add(world, tenant_id)
    with pytest.raises(Conflict):
        world.accounts.reprobe(world.pool, tenant_id, account_id, at=world.clock.now())


def test_a_reprobe_needs_the_tenancy_and_email_packages(world: World) -> None:
    church = ready_church(world.stack)
    bare = ProviderAccounts(vault=world.stack.vault, seal=seal, factory=world.factory)
    with pytest.raises(ConfigError):
        bare.reprobe(world.pool, church.tenant_id, church.account_id, at=world.clock.now())


# --- Disabling -----------------------------------------------------------------------------------


def test_disabling_twice_is_not_an_error(world: World) -> None:
    tenant_id = new_church(world)
    account_id = add(world, tenant_id)
    for _ in range(2):
        with tenant_tx(world.pool, tenant_id) as conn:
            world.accounts.disable_account(conn, account_id, at=world.clock.now())
    assert row(world, tenant_id, account_id)["status"] == "disabled"


def test_an_active_church_cannot_lose_its_only_active_account(world: World) -> None:
    tenant_id = new_church(world)
    account_id = add(world, tenant_id)
    activate(world, tenant_id, account_id)
    with tenant_tx(world.pool, tenant_id) as conn:
        prepare_for_activation(conn, tenant_id, world.clock)
        # Its officer, written by the factory as the program would: signed.
        resigned_state(conn, tenant_id, vault=world.stack.vault, at=world.clock.now())
    with service_tx(world.pool) as conn:
        conn.execute("select set_tenant_status(%s, 'active', %s)", (tenant_id, world.clock.now()))
    with (
        pytest.raises(psycopg.errors.RaiseException),
        tenant_tx(world.pool, tenant_id) as conn,
    ):
        world.accounts.disable_account(conn, account_id, at=world.clock.now())
    assert row(world, tenant_id, account_id)["status"] == "active"
    # Replacing it in one transaction is fine (a new key for the same account, fix A).
    replacement = add(world, tenant_id)
    same_account(world, tenant_id, replacement, account_id)
    activate(world, tenant_id, replacement)
    assert row(world, tenant_id, account_id)["status"] == "disabled"


# --- The factory ---------------------------------------------------------------------------------


def test_the_active_account_is_served_and_the_same_fake_each_time(world: World) -> None:
    tenant_id = new_church(world)
    with tenant_tx(world.pool, tenant_id) as conn, pytest.raises(SwitchedOff):
        world.factory.provider_for(tenant_id, conn)
    account_id = add(world, tenant_id)
    activate(world, tenant_id, account_id)
    with tenant_tx(world.pool, tenant_id) as conn:
        bound = world.factory.provider_for(tenant_id, conn)
        again = world.factory.provider_for_account(tenant_id, conn, account_id)
    assert (bound.account_id, bound.processor, bound.mode) == (
        account_id,
        ProcessorName.FAKE,
        ProviderMode.TEST,
    )
    assert bound.provider is again.provider is world.stack.fakes.get(tenant_id, account_id)
    assert len(key_openings(world, tenant_id)) == 3  # probe, provider_for, provider_for_account


def test_events_signed_by_the_fake_verify_with_the_stored_secret(world: World) -> None:
    tenant_id = new_church(world)
    account_id = add(world, tenant_id)
    activate(world, tenant_id, account_id)
    fake = world.stack.fakes.get(tenant_id, account_id)  # the instance the program uses
    fake.charge_saved(a_charge(), idempotency_key="k1")
    [delivery] = fake.take_events()
    with tenant_tx(world.pool, tenant_id) as conn:
        provider = world.factory.provider_for_account(tenant_id, conn, account_id).provider
    assert (
        provider.verify_webhook(delivery.body, delivery.headers).type == "payment_intent.succeeded"
    )


def test_another_churchs_account_is_not_found(world: World) -> None:
    mine, theirs = new_church(world), new_church(world)
    their_account = add(world, theirs)
    with tenant_tx(world.pool, mine) as conn:
        with pytest.raises(NotFound):
            world.factory.provider_for_account(mine, conn, their_account)
        with pytest.raises(NotFound):  # even naming their church inside mine
            world.factory.provider_for_account(theirs, conn, their_account)
        with pytest.raises(NotFound):
            world.factory.provider_for_account(mine, conn, ProviderAccountId(new_uuid()))
        with pytest.raises(NotFound):
            world.factory.verifier_for_account(mine, conn, their_account)
    assert key_openings(world, mine) == []
    assert key_openings(world, theirs) == []


def test_a_church_id_that_is_not_the_transactions_finds_nothing(world: World) -> None:
    """Row security alone would serve my row; the factory's own church filter refuses to
    open my key under another church's name (and audit it there)."""
    mine, theirs = new_church(world), new_church(world)
    my_account = add(world, mine)
    activate(world, mine, my_account)
    before = len(audit_rows(world, mine))
    with tenant_tx(world.pool, mine) as conn:
        with pytest.raises(NotFound):
            world.factory.provider_for_account(theirs, conn, my_account)
        with pytest.raises(SwitchedOff):
            world.factory.provider_for(theirs, conn)
        with pytest.raises(NotFound):
            world.factory.verifier_for_account(theirs, conn, my_account)
    assert len(audit_rows(world, mine)) == before


def test_a_stripe_account_becomes_a_stripe_provider_with_its_own_key(world: World) -> None:
    tenant_id = new_church(world)
    account_id = add(world, tenant_id, processor=ProcessorName.STRIPE)
    with tenant_tx(world.pool, tenant_id) as conn:
        bound = world.factory.provider_for_account(tenant_id, conn, account_id)
    assert isinstance(bound.provider, StripeProvider)
    assert list(world.stubs) == [KEY]
    assert KEY not in repr(bound)
    assert SECRET not in repr(bound)


# --- Checking a signature opens no key and logs nothing (decision 32) ---------------------------


def test_the_verifier_checks_signatures_without_opening_the_key_or_logging(world: World) -> None:
    tenant_id = new_church(world)
    account_id = add(world, tenant_id, processor=ProcessorName.STRIPE)
    sender = FakeProvider(world.clock, account_ref="acct_FAKE1", webhook_secret=SECRET)
    sender.charge_saved(a_charge(), idempotency_key="k")
    [delivery] = sender.take_events()
    before = audit_rows(world, tenant_id)
    with tenant_tx(world.pool, tenant_id) as conn:
        verifier = world.factory.verifier_for_account(tenant_id, conn, account_id)
    assert isinstance(verifier, SignatureVerifier)
    assert verifier.verify_webhook(delivery.body, delivery.headers).type == (
        "payment_intent.succeeded"
    )
    assert audit_rows(world, tenant_id) == before  # nothing audited
    assert world.stubs == {}  # no API client, so no key opened
    assert SECRET not in repr(verifier)
    forged = FakeProvider(world.clock, account_ref="acct_FAKE1", webhook_secret=webhook_secret(9))
    forged.charge_saved(a_charge(), idempotency_key="k")
    [bad] = forged.take_events()
    with pytest.raises(WebhookRejected):
        verifier.verify_webhook(bad.body, bad.headers)


def test_the_verifier_follows_the_accounts_mode_and_secret(world: World) -> None:
    """A live row can no longer be added (fix B item 2); one that reached the database some
    other way still verifies only live events (and is refused when its key is opened:
    ``test_a_live_account_in_the_database_is_refused_when_opened``)."""
    tenant_id = new_church(world)
    live = insert_raw(world, tenant_id, restricted_key(1, live=True), SECRET, mode="live")
    unsigned = add(world, tenant_id, secret=None)
    sender = FakeProvider(world.clock, account_ref="a", webhook_secret=SECRET, livemode=True)
    sender.charge_saved(a_charge(), idempotency_key="k")
    [delivery] = sender.take_events()
    with tenant_tx(world.pool, tenant_id) as conn:
        assert (
            world.factory.verifier_for_account(tenant_id, conn, live)
            .verify_webhook(delivery.body, delivery.headers)
            .livemode
        )
        no_secret = world.factory.verifier_for_account(tenant_id, conn, unsigned)
    with pytest.raises(WebhookRejected):
        no_secret.verify_webhook(delivery.body, delivery.headers)


# --- Which accounts the jobs visit (contract-gaps 37) -------------------------------------------


def test_every_account_but_a_pending_one_is_visited(world: World) -> None:
    tenant_id, other = new_church(world), new_church(world)
    first = add(world, tenant_id)
    activate(world, tenant_id, first)
    world.clock.advance(timedelta(seconds=1))
    second = add(world, tenant_id)
    same_account(world, tenant_id, second, first)
    activate(world, tenant_id, second)  # first is now disabled
    world.clock.advance(timedelta(seconds=1))
    add(world, tenant_id)  # pending
    activate(world, other, add(world, other))
    with tenant_tx(world.pool, tenant_id) as conn:
        assert world.factory.accounts_to_visit(conn) == [first, second]


# --- Keys that reached the database by another road ---------------------------------------------


def insert_raw(
    world: World,
    tenant_id: TenantId,
    key: str,
    secret: str | None,
    processor: str = "stripe",
    mode: str = "test",
) -> ProviderAccountId:
    """A row written round ``add_account``, as a bug or an intruder might."""
    account_id = ProviderAccountId(new_uuid())
    now = world.clock.now()
    vault = world.stack.vault
    with tenant_tx(world.pool, tenant_id) as conn:
        sealed_key = seal(
            key.encode(), tenant_id=tenant_id, purpose=SealPurpose.PROVIDER_API_KEY, vault=vault,
            conn=conn, bind=place(SealPurpose.PROVIDER_API_KEY, account_id),
        )  # fmt: skip
        sealed_secret = (
            None
            if secret is None
            else seal(
                secret.encode(),
                tenant_id=tenant_id,
                purpose=SealPurpose.PROVIDER_WEBHOOK_SIGNING_KEY,
                vault=vault,
                conn=conn,
                bind=place(SealPurpose.PROVIDER_WEBHOOK_SIGNING_KEY, account_id),
            ).encode()
        )
        conn.execute(
            "insert into provider_accounts (id, tenant_id, processor, mode, key_sealed,"
            " webhook_secret_sealed, status, created_at, updated_at)"
            " values (%s, %s, %s, %s, %s, %s, 'pending', %s, %s)",
            (account_id, tenant_id, processor, mode, sealed_key.encode(), sealed_secret, now, now),
        )
    return account_id


@pytest.mark.parametrize(
    "key", ["sk_test_FAKE001", restricted_key(1, live=True), "pk_test_FAKE001"]
)
def test_a_key_that_slipped_into_the_database_is_refused_when_opened(
    world: World, key: str
) -> None:
    tenant_id = new_church(world)
    account_id = insert_raw(world, tenant_id, key, SECRET)
    with tenant_tx(world.pool, tenant_id) as conn, pytest.raises(InvalidInput):
        world.factory.provider_for_account(tenant_id, conn, account_id)
    assert world.stubs == {}  # no client was ever built with it


@pytest.mark.parametrize("key", [restricted_key(1, live=True), "sk_live_FAKE001"])
def test_a_live_account_in_the_database_is_refused_when_opened(world: World, key: str) -> None:
    """Fix B item 2: no live key is ever loaded, even from a row written round the checks."""
    tenant_id = new_church(world)
    account_id = insert_raw(world, tenant_id, key, SECRET, processor="stripe", mode="live")
    with tenant_tx(world.pool, tenant_id) as conn, pytest.raises(LiveKeyRefused) as raised:
        world.factory.provider_for_account(tenant_id, conn, account_id)
    assert str(raised.value) == NOT_FOR_REAL_MONEY
    assert world.stubs == {}


@pytest.mark.parametrize(
    ("processor", "mode", "key"),
    [
        (ProcessorName.STRIPE, ProviderMode.LIVE, restricted_key(1, live=True)),
        (ProcessorName.STRIPE, ProviderMode.LIVE, "sk_live_FAKE001"),
        (ProcessorName.STRIPE, ProviderMode.TEST, restricted_key(1, live=True)),
        (ProcessorName.STRIPE, ProviderMode.LIVE, restricted_key(1)),
    ],
)
def test_no_live_key_or_live_account_is_ever_added(
    world: World, processor: ProcessorName, mode: ProviderMode, key: str
) -> None:
    """Fix B item 2 (R4 finding 4): refused with the Gate A message, nothing stored. Removal
    proof (fix-B.md): without ``refuse_live`` in ``check_api_key`` the first case is stored
    as a pending live account."""
    tenant_id = new_church(world)
    with pytest.raises(LiveKeyRefused) as raised:
        add(world, tenant_id, processor=processor, mode=mode, key=key)
    assert str(raised.value) == NOT_FOR_REAL_MONEY
    with tenant_tx(world.pool, tenant_id) as conn:
        assert conn.execute("select count(*) from provider_accounts").fetchone() == (0,)


def test_an_account_without_a_webhook_secret_refuses_every_event(world: World) -> None:
    tenant_id = new_church(world)
    account_id = insert_raw(world, tenant_id, KEY, None, processor="fake")
    with tenant_tx(world.pool, tenant_id) as conn:
        bound = world.factory.provider_for_account(tenant_id, conn, account_id)
    other = FakeProvider(world.clock, account_ref="a", webhook_secret=SECRET)
    other.charge_saved(a_charge(), idempotency_key="k")
    [delivery] = other.take_events()
    with pytest.raises(WebhookRejected):
        bound.provider.verify_webhook(delivery.body, delivery.headers)


def test_a_credential_that_is_not_text_is_refused(world: World) -> None:
    tenant_id = new_church(world)
    account_id = insert_raw(world, tenant_id, "é", SECRET)
    with (
        tenant_tx(world.pool, tenant_id) as conn,
        pytest.raises(InvalidInput, match="not text"),
    ):
        world.factory.provider_for_account(tenant_id, conn, account_id)


def test_without_a_registry_fake_accounts_are_refused(world: World) -> None:
    tenant_id = new_church(world)
    account_id = add(world, tenant_id)
    production = DefaultProviderFactory(
        vault=world.stack.vault,
        open_sealed=open_sealed,
        audit=world.stack.audit,
        clock=world.clock,
    )
    with tenant_tx(world.pool, tenant_id) as conn, pytest.raises(ConfigError):
        production.provider_for_account(tenant_id, conn, account_id)


def test_a_missing_sealed_value_is_refused(world: World) -> None:
    tenant_id = new_church(world)
    with tenant_tx(world.pool, tenant_id) as conn:
        with pytest.raises(InvalidInput, match="missing"):
            world.factory._open_text(
                tenant_id, conn, ProviderAccountId(new_uuid()), None, SealPurpose.PROVIDER_API_KEY
            )
        with pytest.raises(InvalidInput, match="missing"):
            world.factory._key_version(None)


# --- Key rotation (integration: vault.rotation lists both columns) ---------------------------


def test_an_accounts_key_and_secret_are_resealed_under_a_new_seal_key(world: World) -> None:
    """Without P04's resealers the church's old seal key could never be retired while it had
    a processor account. After the re-seal both values are under the new key, the key still
    opens for the factory and the secret still checks a signature; a value that will not
    open is skipped once and the run ends."""
    church = ready_church(world.stack)
    other = add(world, church.tenant_id, secret=None)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        conn.execute(
            "update provider_accounts set key_sealed = %s where id = %s",
            (b"FAKE-not-sealed", other),
        )
        new = rotate_seal_key(conn, church.tenant_id, vault=world.stack.vault, at=world.clock.now())
    resealers = provider_resealers(seal=seal, open_sealed=open_sealed)
    reseal_all(world.pool, church.tenant_id, vault=world.stack.vault, resealers=resealers)
    stored = row(world, church.tenant_id, church.account_id)
    versions = {
        Sealed.decode(bytes(stored[c])).key_version for c in ("key_sealed", "webhook_secret_sealed")
    }
    assert versions == {new}
    assert [r.name for r in resealers] == [
        "provider_accounts.key_sealed",
        "provider_accounts.webhook_secret_sealed",
    ]
    assert resealers[0].skipped == {church.tenant_id: {other}}
    with tenant_tx(world.pool, church.tenant_id) as conn:
        bound = world.factory.provider_for(church.tenant_id, conn)
        verifier = world.factory.verifier_for_account(church.tenant_id, conn, church.account_id)
    assert bound.account_id == church.account_id
    assert verifier is not None
