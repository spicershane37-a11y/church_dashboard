# SPDX-License-Identifier: AGPL-3.0-or-later
"""Processor accounts and the factory, against the real schema as ``giving_app``.

P02's vault and P10's audit writer are not merged yet, so this file uses small in-test
stand-ins with the contracts' signatures: an AES-GCM ``seal``/``open_sealed`` bound to the
church and purpose (as the contract demands), and an audit writer that records its calls.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any

import psycopg
import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from giving.contracts.audit import JsonValue, SubjectRef
from giving.contracts.authz import Principal, PrincipalKind
from giving.contracts.provider import (
    Capabilities,
    KeyKind,
    MethodKind,
    SavedChargeRequest,
    WebhookRejected,
)
from giving.contracts.states import ProcessorName, ProviderMode
from giving.contracts.vault import KeyVault, Sealed, SealPurpose, WrappedKey, aad_for
from giving.core.clock import FakeClock
from giving.core.errors import ConfigError, Conflict, InvalidInput, NotFound, SwitchedOff
from giving.core.ids import ProviderAccountId, TenantId, new_uuid
from giving.core.money import Cents
from giving.db.pool import Conn, Pool
from giving.db.tx import service_tx, tenant_tx
from giving.providers.accounts import ProviderAccounts, church_of
from giving.providers.factory import KEY_OPENED, DefaultProviderFactory, FakeProviderRegistry
from giving.providers.fake import FakeProvider, safe_capabilities
from giving.providers.stripe_provider import StripeProvider
from tests.fixtures.factories import (
    make_church,
    prepare_for_activation,
    restricted_key,
    webhook_secret,
)
from tests.unit.providers.stub_http import StubHttp

pytestmark = pytest.mark.db

KEY = restricted_key(1)
SECRET = webhook_secret(1)


# --- Stand-ins for P02 and P10 -----------------------------------------------------------------


class NoVault:
    """The functions below never ask the vault for anything; it is only passed along."""

    def wrap(self, data_key: bytes, tenant_id: TenantId) -> WrappedKey:  # pragma: no cover
        raise AssertionError

    def unwrap(self, wrapped: WrappedKey, tenant_id: TenantId) -> bytes:  # pragma: no cover
        raise AssertionError

    def service_mac(self, message: bytes) -> bytes:  # pragma: no cover
        raise AssertionError


def _key(tenant_id: TenantId) -> bytes:
    return hashlib.sha256(b"FAKE-test-seal-key|" + tenant_id.bytes).digest()


def seal(
    plaintext: bytes, *, tenant_id: TenantId, purpose: SealPurpose, vault: KeyVault, conn: Conn
) -> Sealed:
    nonce = hashlib.sha256(plaintext + purpose.value.encode()).digest()[:12]
    data = AESGCM(_key(tenant_id)).encrypt(nonce, plaintext, aad_for(tenant_id, purpose, 1))
    return Sealed(key_version=1, nonce=nonce, ciphertext=data)


def open_sealed(
    sealed: Sealed, *, tenant_id: TenantId, purpose: SealPurpose, vault: KeyVault, conn: Conn
) -> bytes:
    return AESGCM(_key(tenant_id)).decrypt(
        sealed.nonce, sealed.ciphertext, aad_for(tenant_id, purpose, sealed.key_version)
    )


@dataclass
class AuditLog:
    entries: list[dict[str, Any]] = field(default_factory=list)

    def __call__(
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
        self.entries.append(
            {
                "actor": actor,
                "action": action,
                "subject": subject,
                "data": dict(data),
                "at": occurred_at,
            }
        )
        return len(self.entries)


@dataclass
class World:
    pool: Pool
    clock: FakeClock
    audit: AuditLog
    fakes: FakeProviderRegistry
    factory: DefaultProviderFactory
    accounts: ProviderAccounts
    stubs: dict[str, StubHttp]


@pytest.fixture
def world(app_pool: Pool, clock: FakeClock) -> World:
    from giving.providers.stripe_api import LibraryStripeApi

    audit = AuditLog()
    fakes = FakeProviderRegistry(clock)
    stubs: dict[str, StubHttp] = {}

    def stripe_api_for(api_key: str) -> LibraryStripeApi:
        stubs[api_key] = StubHttp()
        return LibraryStripeApi.for_key(api_key, http_client=stubs[api_key])

    factory = DefaultProviderFactory(
        vault=NoVault(),
        open_sealed=open_sealed,
        audit=audit,
        clock=clock,
        fakes=fakes,
        stripe_api_for=stripe_api_for,
    )
    accounts = ProviderAccounts(vault=NoVault(), seal=seal, factory=factory)
    return World(app_pool, clock, audit, fakes, factory, accounts, stubs)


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
) -> ProviderAccountId:
    with tenant_tx(world.pool, tenant_id) as conn:
        return world.accounts.add_account(
            conn,
            processor=processor,
            mode=mode,
            api_key=key,
            webhook_secret=SECRET,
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
    with tenant_tx(world.pool, tenant_id) as conn:
        return world.accounts.probe_and_activate(conn, account_id, at=world.clock.now())


# --- Adding an account ---------------------------------------------------------------------------


def test_an_added_account_is_pending_with_its_key_and_secret_sealed(world: World) -> None:
    church = make_church(world.pool, world.clock)
    account_id = add(world, church.tenant_id)
    stored = row(world, church.tenant_id, account_id)
    assert (stored["status"], stored["processor"], stored["mode"]) == ("pending", "fake", "test")
    assert stored["capabilities"] == {}
    assert stored["capabilities_probed_at"] is None
    assert stored["credential_version"] == 1
    assert KEY.encode() not in bytes(stored["key_sealed"])
    assert SECRET.encode() not in bytes(stored["webhook_secret_sealed"])
    opened = open_sealed(
        Sealed.decode(bytes(stored["key_sealed"])),
        tenant_id=church.tenant_id,
        purpose=SealPurpose.PROVIDER_API_KEY,
        vault=NoVault(),
        conn=None,
    )  # type: ignore[arg-type]
    assert opened == KEY.encode()
    assert world.audit.entries == []  # adding opens nothing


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
    church = make_church(world.pool, world.clock)
    with pytest.raises(InvalidInput) as raised:
        add(world, church.tenant_id, processor=processor, mode=mode, key=key)
    assert key not in str(raised.value)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        assert conn.execute("select count(*) from provider_accounts").fetchone() == (0,)


def test_a_malformed_webhook_secret_is_refused(world: World) -> None:
    church = make_church(world.pool, world.clock)
    with tenant_tx(world.pool, church.tenant_id) as conn, pytest.raises(InvalidInput):
        world.accounts.add_account(
            conn,
            processor=ProcessorName.FAKE,
            mode=ProviderMode.TEST,
            api_key=KEY,
            webhook_secret="FAKE",
            at=world.clock.now(),
        )


def test_accounts_are_managed_only_inside_one_churchs_transaction(world: World) -> None:
    make_church(world.pool, world.clock)
    make_church(world.pool, world.clock)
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


# --- Probing and activating ----------------------------------------------------------------------


def test_a_safe_account_is_probed_activated_and_the_opening_logged(world: World) -> None:
    church = make_church(world.pool, world.clock)
    account_id = add(world, church.tenant_id)
    world.clock.advance(timedelta(minutes=1))
    caps = activate(world, church.tenant_id, account_id)
    assert caps == safe_capabilities()
    stored = row(world, church.tenant_id, account_id)
    assert stored["status"] == "active"
    assert Capabilities.from_json(stored["capabilities"]) == caps
    assert stored["capabilities_probed_at"] == world.clock.now()
    assert stored["updated_at"] == world.clock.now()
    [entry] = world.audit.entries
    assert entry["action"] == KEY_OPENED == "provider.key_opened"
    assert entry["subject"] == SubjectRef("provider_account", str(account_id))
    assert entry["actor"].kind is PrincipalKind.SYSTEM
    assert entry["actor"].tenant_id == church.tenant_id
    assert entry["data"] == {"processor": "fake", "mode": "test"}
    assert world.fakes.get(church.tenant_id, account_id).calls == ["probe_capabilities"]


@pytest.mark.parametrize("power", ["can_refund", "can_payout", "can_transfer", "can_edit_bank"])
def test_an_account_whose_key_can_move_money_stays_pending(world: World, power: str) -> None:
    church = make_church(world.pool, world.clock)
    account_id = add(world, church.tenant_id)
    unsafe = replace(safe_capabilities(), **{power: True})
    world.fakes.provider(
        church.tenant_id, account_id, webhook_secret=SECRET, account_ref=None
    ).set_capabilities(unsafe)
    assert activate(world, church.tenant_id, account_id) == unsafe
    stored = row(world, church.tenant_id, account_id)
    assert stored["status"] == "pending"
    assert stored["capabilities"][power] is True  # what was found is kept for the officer


@pytest.mark.parametrize(
    "caps",
    [
        Capabilities(
            False, False, False, False, False, KeyKind.RESTRICTED, False
        ),  # cannot take gifts
        Capabilities(False, False, False, False, True, KeyKind.RESTRICTED, True),  # probed as live
        Capabilities(False, False, False, False, True, KeyKind.UNRESTRICTED, False),
    ],
)
def test_an_account_that_cannot_take_gifts_or_is_of_the_wrong_mode_stays_pending(
    world: World, caps: Capabilities
) -> None:
    church = make_church(world.pool, world.clock)
    account_id = add(world, church.tenant_id)
    world.fakes.provider(
        church.tenant_id, account_id, webhook_secret=SECRET, account_ref=None
    ).set_capabilities(caps)
    activate(world, church.tenant_id, account_id)
    assert row(world, church.tenant_id, account_id)["status"] == "pending"


def test_activating_a_new_account_disables_the_old_one(world: World) -> None:
    church = make_church(world.pool, world.clock)
    first = add(world, church.tenant_id)
    activate(world, church.tenant_id, first)
    second = add(world, church.tenant_id)
    activate(world, church.tenant_id, second)
    assert row(world, church.tenant_id, first)["status"] == "disabled"
    assert row(world, church.tenant_id, second)["status"] == "active"


def test_only_a_pending_account_is_probed(world: World) -> None:
    church = make_church(world.pool, world.clock)
    account_id = add(world, church.tenant_id)
    activate(world, church.tenant_id, account_id)
    with pytest.raises(Conflict):
        activate(world, church.tenant_id, account_id)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        world.accounts.disable_account(conn, account_id, at=world.clock.now())
    with pytest.raises(Conflict):
        activate(world, church.tenant_id, account_id)


def test_another_churchs_account_cannot_be_probed_or_disabled(world: World) -> None:
    mine, theirs = make_church(world.pool, world.clock), make_church(world.pool, world.clock)
    their_account = add(world, theirs.tenant_id)
    with pytest.raises(NotFound):
        activate(world, mine.tenant_id, their_account)
    with tenant_tx(world.pool, mine.tenant_id) as conn, pytest.raises(NotFound):
        world.accounts.disable_account(conn, their_account, at=world.clock.now())
    assert row(world, theirs.tenant_id, their_account)["status"] == "pending"


# --- Disabling -----------------------------------------------------------------------------------


def test_disabling_twice_is_not_an_error(world: World) -> None:
    church = make_church(world.pool, world.clock)
    account_id = add(world, church.tenant_id)
    for _ in range(2):
        with tenant_tx(world.pool, church.tenant_id) as conn:
            world.accounts.disable_account(conn, account_id, at=world.clock.now())
    assert row(world, church.tenant_id, account_id)["status"] == "disabled"


def test_an_active_church_cannot_lose_its_only_active_account(world: World) -> None:
    church = make_church(world.pool, world.clock)
    account_id = add(world, church.tenant_id)
    activate(world, church.tenant_id, account_id)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        prepare_for_activation(conn, church.tenant_id, world.clock)
    with service_tx(world.pool) as conn:
        conn.execute(
            "select set_tenant_status(%s, 'active', %s)", (church.tenant_id, world.clock.now())
        )
    with (
        pytest.raises(psycopg.errors.RaiseException),
        tenant_tx(world.pool, church.tenant_id) as conn,
    ):
        world.accounts.disable_account(conn, account_id, at=world.clock.now())
    assert row(world, church.tenant_id, account_id)["status"] == "active"
    # Replacing it in one transaction is fine.
    replacement = add(world, church.tenant_id)
    activate(world, church.tenant_id, replacement)
    assert row(world, church.tenant_id, account_id)["status"] == "disabled"


# --- The factory ---------------------------------------------------------------------------------


def test_the_active_account_is_served_and_the_same_fake_each_time(world: World) -> None:
    church = make_church(world.pool, world.clock)
    with tenant_tx(world.pool, church.tenant_id) as conn, pytest.raises(SwitchedOff):
        world.factory.provider_for(church.tenant_id, conn)
    account_id = add(world, church.tenant_id)
    activate(world, church.tenant_id, account_id)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        bound = world.factory.provider_for(church.tenant_id, conn)
        again = world.factory.provider_for_account(church.tenant_id, conn, account_id)
    assert (bound.account_id, bound.processor, bound.mode) == (
        account_id,
        ProcessorName.FAKE,
        ProviderMode.TEST,
    )
    assert bound.provider is again.provider is world.fakes.get(church.tenant_id, account_id)
    assert len(world.audit.entries) == 3  # probe, provider_for, provider_for_account


def test_events_signed_by_the_fake_verify_with_the_stored_secret(world: World) -> None:
    church = make_church(world.pool, world.clock)
    account_id = add(world, church.tenant_id)
    activate(world, church.tenant_id, account_id)
    fake = world.fakes.get(church.tenant_id, account_id)  # the instance the program uses
    fake.charge_saved(a_charge(), idempotency_key="k1")
    [delivery] = fake.take_events()
    with tenant_tx(world.pool, church.tenant_id) as conn:
        provider = world.factory.provider_for_account(church.tenant_id, conn, account_id).provider
    assert (
        provider.verify_webhook(delivery.body, delivery.headers).type == "payment_intent.succeeded"
    )


def test_another_churchs_account_is_not_found(world: World) -> None:
    mine, theirs = make_church(world.pool, world.clock), make_church(world.pool, world.clock)
    their_account = add(world, theirs.tenant_id)
    with tenant_tx(world.pool, mine.tenant_id) as conn:
        with pytest.raises(NotFound):
            world.factory.provider_for_account(mine.tenant_id, conn, their_account)
        with pytest.raises(NotFound):  # even naming their church inside mine
            world.factory.provider_for_account(theirs.tenant_id, conn, their_account)
        with pytest.raises(NotFound):
            world.factory.provider_for_account(mine.tenant_id, conn, ProviderAccountId(new_uuid()))
    assert world.audit.entries == []


def test_a_church_id_that_is_not_the_transactions_finds_nothing(world: World) -> None:
    """Row security alone would serve my row; the factory's own church filter refuses to
    open my key under another church's name (and audit it there)."""
    mine, theirs = make_church(world.pool, world.clock), make_church(world.pool, world.clock)
    my_account = add(world, mine.tenant_id)
    activate(world, mine.tenant_id, my_account)
    world.audit.entries.clear()
    with tenant_tx(world.pool, mine.tenant_id) as conn:
        with pytest.raises(NotFound):
            world.factory.provider_for_account(theirs.tenant_id, conn, my_account)
        with pytest.raises(SwitchedOff):
            world.factory.provider_for(theirs.tenant_id, conn)
    assert world.audit.entries == []


def test_a_stripe_account_becomes_a_stripe_provider_with_its_own_key(world: World) -> None:
    church = make_church(world.pool, world.clock)
    account_id = add(world, church.tenant_id, processor=ProcessorName.STRIPE)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        bound = world.factory.provider_for_account(church.tenant_id, conn, account_id)
    assert isinstance(bound.provider, StripeProvider)
    assert list(world.stubs) == [KEY]
    assert KEY not in repr(bound)
    assert SECRET not in repr(bound)


def insert_raw(
    world: World, tenant_id: TenantId, key: str, secret: str | None, processor: str = "stripe"
) -> ProviderAccountId:
    """A row written round ``add_account``, as a bug or an intruder might."""
    account_id = ProviderAccountId(new_uuid())
    now = world.clock.now()
    with tenant_tx(world.pool, tenant_id) as conn:
        sealed_key = seal(
            key.encode(),
            tenant_id=tenant_id,
            purpose=SealPurpose.PROVIDER_API_KEY,
            vault=NoVault(),
            conn=conn,
        )
        sealed_secret = (
            None
            if secret is None
            else seal(
                secret.encode(),
                tenant_id=tenant_id,
                purpose=SealPurpose.PROVIDER_WEBHOOK_SIGNING_KEY,
                vault=NoVault(),
                conn=conn,
            ).encode()
        )
        conn.execute(
            "insert into provider_accounts (id, tenant_id, processor, mode, key_sealed,"
            " webhook_secret_sealed, status, created_at, updated_at)"
            " values (%s, %s, %s, 'test', %s, %s, 'pending', %s, %s)",
            (account_id, tenant_id, processor, sealed_key.encode(), sealed_secret, now, now),
        )
    return account_id


@pytest.mark.parametrize(
    "key", ["sk_test_FAKE001", restricted_key(1, live=True), "pk_test_FAKE001"]
)
def test_a_key_that_slipped_into_the_database_is_refused_when_opened(
    world: World, key: str
) -> None:
    church = make_church(world.pool, world.clock)
    account_id = insert_raw(world, church.tenant_id, key, SECRET)
    with tenant_tx(world.pool, church.tenant_id) as conn, pytest.raises(InvalidInput):
        world.factory.provider_for_account(church.tenant_id, conn, account_id)
    assert world.stubs == {}  # no client was ever built with it


def test_an_account_without_a_webhook_secret_refuses_every_event(world: World) -> None:
    church = make_church(world.pool, world.clock)
    account_id = insert_raw(world, church.tenant_id, KEY, None, processor="fake")
    with tenant_tx(world.pool, church.tenant_id) as conn:
        bound = world.factory.provider_for_account(church.tenant_id, conn, account_id)
    other = FakeProvider(world.clock, account_ref="a", webhook_secret=SECRET)
    other.charge_saved(a_charge(), idempotency_key="k")
    [delivery] = other.take_events()
    with pytest.raises(WebhookRejected):
        bound.provider.verify_webhook(delivery.body, delivery.headers)


def test_a_credential_that_is_not_text_is_refused(world: World) -> None:
    church = make_church(world.pool, world.clock)
    account_id = insert_raw(world, church.tenant_id, "é", SECRET)
    with (
        tenant_tx(world.pool, church.tenant_id) as conn,
        pytest.raises(InvalidInput, match="not text"),
    ):
        world.factory.provider_for_account(church.tenant_id, conn, account_id)


def test_without_a_registry_fake_accounts_are_refused(world: World) -> None:
    church = make_church(world.pool, world.clock)
    account_id = add(world, church.tenant_id)
    production = DefaultProviderFactory(
        vault=NoVault(), open_sealed=open_sealed, audit=world.audit, clock=world.clock
    )
    with tenant_tx(world.pool, church.tenant_id) as conn, pytest.raises(ConfigError):
        production.provider_for_account(church.tenant_id, conn, account_id)


def test_a_missing_sealed_key_is_refused(world: World) -> None:
    church = make_church(world.pool, world.clock)
    account_id = add(world, church.tenant_id)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        with pytest.raises(InvalidInput, match="missing"):
            world.factory._open_text(church.tenant_id, conn, None, SealPurpose.PROVIDER_API_KEY)
        assert world.factory.provider_for_account(church.tenant_id, conn, account_id)
    assert json.dumps(world.audit.entries[0]["data"]) == '{"processor": "fake", "mode": "test"}'
