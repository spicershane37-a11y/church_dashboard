# SPDX-License-Identifier: AGPL-3.0-or-later
"""No name, email, bank name or key ever reaches a log or an error message (BUILD.md P02,
ENGINEERING-STANDARDS S10): every logger is captured at DEBUG through a full round trip of
the vault and givers packages, including key rotation, refusals and erasure, and searched
for every secret in every encoding it could plausibly be written in."""

from __future__ import annotations

import base64
import logging
import secrets
from collections.abc import Iterator

import pytest

from giving.contracts.authz import Decision, DenyReason, Effect
from giving.contracts.states import DataKeyKind
from giving.contracts.vault import Sealed, SealPurpose, bind
from giving.core.clock import FakeClock
from giving.core.errors import GivingError
from giving.db.pool import Pool
from giving.db.tx import tenant_tx
from giving.givers import GIVER_REINDEXERS, GIVER_RESEALERS, Givers
from giving.vault import (
    LocalKeyVault,
    ensure_church_keys,
    open_sealed,
    reseal_all,
    rotate_index_key,
    rotate_seal_key,
    seal,
)
from giving.vault.keys import list_keys, load_key
from tests.fixtures.factories import make_church, restricted_key
from tests.integration.vault.support import bank_state, card_state, send_to

ROW = bind("provider_accounts", "key_sealed", "11111111-1111-4111-8111-111111111111")


def _forms(secret: bytes) -> Iterator[str]:
    yield secret.hex()
    yield base64.b64encode(secret).decode()
    yield base64.urlsafe_b64encode(secret).decode()
    yield repr(secret)[2:-1]
    if secret.isascii() and secret.decode().isprintable():
        yield secret.decode()


def test_no_identity_or_key_reaches_a_log_or_an_error(
    app_pool: Pool, clock: FakeClock, caplog: pytest.LogCaptureFixture
) -> None:
    master = secrets.token_bytes(32)
    vault = LocalKeyVault({1: master})
    api = Givers()
    name, email, bank = "Test Giver 4242", "giver4242@example.test", "FAKE Test Bank 4242"
    api_key = restricted_key(4242)
    errors: list[str] = []

    caplog.set_level(logging.DEBUG)  # every logger, psycopg's included
    tenant = make_church(app_pool, clock).tenant_id
    with tenant_tx(app_pool, tenant) as conn:
        ensure_church_keys(conn, tenant, vault=vault, at=clock.now())
        giver = api.find_or_create_by_email(
            conn, email=email, name=name, vault=vault, at=clock.now()
        )
        api.find_or_create_by_email(conn, email=email, name=name, vault=vault, at=clock.now())
        assert api.find_by_email(conn, email=email.upper(), vault=vault) == giver
        api.set_customer_ref(conn, giver.id, "cus_FAKE4242")
        api.save_payment_method(conn, giver.id, bank_state(bank=bank), vault=vault, at=clock.now())
        api.save_payment_method(conn, giver.id, card_state(), vault=vault, at=clock.now())
        sealed_key = seal(
            api_key.encode(),
            tenant_id=tenant,
            purpose=SealPurpose.PROVIDER_API_KEY,
            vault=vault,
            conn=conn,
            bind=ROW,
        )
        identity = api.read_identity(
            conn, giver.id, decision=send_to(tenant, giver.id), vault=vault
        )
        assert identity.email == email
        logging.getLogger("test").info("read %r and %r", identity, sealed_key)
        # Every refusal, with the secrets in hand.
        attempts = [
            lambda: api.read_identity(
                conn,
                giver.id,
                decision=Decision(effect=Effect.DENY, deny_reason=DenyReason.NOT_PERMITTED),
                vault=vault,
            ),
            lambda: api.find_or_create_by_email(
                conn, email=f"{email} {name}", name=name, vault=vault, at=clock.now()
            ),
            lambda: api.find_or_create_by_email(
                conn, email=email, name=f"{name}\x00", vault=vault, at=clock.now()
            ),
            lambda: api.set_customer_ref(conn, giver.id, "cus_FAKE9999"),
            lambda: open_sealed(
                sealed_key,
                tenant_id=tenant,
                purpose=SealPurpose.GIVER_IDENTITY,
                vault=vault,
                conn=conn,
                bind=ROW,
            ),
            lambda: LocalKeyVault.from_spec(f"1:{base64.b64encode(master[:16]).decode()}"),
        ]
        for attempt in attempts:
            with pytest.raises(GivingError) as info:
                attempt()
            errors.append(f"{info.value!s} {info.value!r}")
        data_keys = [
            load_key(conn, tenant, k.kind, k.version, vault=vault) for k in list_keys(conn, tenant)
        ]
    with tenant_tx(app_pool, tenant) as conn:
        rotate_seal_key(conn, tenant, vault=vault, at=clock.now())
    reseal_all(app_pool, tenant, vault=vault, resealers=GIVER_RESEALERS, limit=1)
    with tenant_tx(app_pool, tenant) as conn:
        rotate_index_key(conn, tenant, vault=vault, reindexers=GIVER_REINDEXERS, at=clock.now())
        data_keys += [
            load_key(conn, tenant, k.kind, k.version, vault=vault)
            for k in list_keys(conn, tenant)
            if k.version == 2
        ]
        # The audit key is made by the first MAC'd entry (fix A item 7); none is written here.
        assert {k.kind for k in list_keys(conn, tenant)} == set(DataKeyKind) - {DataKeyKind.AUDIT}
        reopened = open_sealed(
            Sealed.decode(sealed_key.encode()),
            tenant_id=tenant,
            purpose=SealPurpose.PROVIDER_API_KEY,
            vault=vault,
            conn=conn,
            bind=ROW,
        )
        assert reopened == api_key.encode()
        api.erase(conn, giver.id, vault=vault, at=clock.now())

    logged = caplog.text + "\n".join(
        f"{r.getMessage()} {r.args!r} {r.__dict__!r}" for r in caplog.records
    )
    assert "re-sealed" in logged  # the capture works and the package does log
    assert str(giver.id) in logged  # ids, which are not secrets, are logged
    haystack = logged + "\n".join(errors) + repr(vault)
    secrets_to_find = [name, email, email.split("@")[0], bank, api_key, "Test Giver", "4242@"]
    for secret in secrets_to_find:
        assert secret.lower() not in haystack.lower(), secret
    for key in [master, *data_keys]:
        for form in _forms(key):
            assert form not in haystack
