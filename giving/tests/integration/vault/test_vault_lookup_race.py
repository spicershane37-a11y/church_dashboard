# SPDX-License-Identifier: AGPL-3.0-or-later
"""A sign-in lookup that races an index-key rotation still finds the giver: the lookup holds
the church's key lock in shared mode from computing the index to reading the row."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field

from giving.contracts.givers import GiverRecord
from giving.contracts.vault import KeyVault, WrappedKey
from giving.core.clock import FakeClock
from giving.core.ids import TenantId
from giving.db.pool import Pool
from giving.db.tx import tenant_tx
from giving.givers import GIVER_REINDEXERS, Givers
from giving.vault import rotate_index_key
from tests.fixtures.factories import make_church
from tests.integration.vault.support import new_vault

VAULT = new_vault()
API = Givers()


@dataclass
class SlowVault:
    """Signals when the lookup has its index key, then pauses: the moment a rotation could
    slip in between computing the index and reading the row."""

    inner: KeyVault
    computing: threading.Event = field(default_factory=threading.Event)

    def wrap(self, data_key: bytes, tenant_id: TenantId) -> WrappedKey:
        return self.inner.wrap(data_key, tenant_id)

    def unwrap(self, wrapped: WrappedKey, tenant_id: TenantId) -> bytes:
        self.computing.set()
        threading.Event().wait(1.0)
        return self.inner.unwrap(wrapped, tenant_id)

    def service_mac(self, message: bytes) -> bytes:
        return self.inner.service_mac(message)


def test_a_lookup_racing_an_index_rotation_still_finds_the_giver(
    app_pool: Pool, clock: FakeClock
) -> None:
    tenant = make_church(app_pool, clock).tenant_id
    email = "giver7001@example.test"
    with tenant_tx(app_pool, tenant) as conn:
        giver = API.find_or_create_by_email(
            conn, email=email, name="Test Giver 7001", vault=VAULT, at=clock.now()
        )
    slow = SlowVault(VAULT)
    found: list[GiverRecord | None] = []

    def lookup() -> None:
        with tenant_tx(app_pool, tenant) as conn:
            found.append(API.find_by_email(conn, email=email, vault=slow))

    def rotate() -> None:
        with tenant_tx(app_pool, tenant) as conn:
            rotate_index_key(conn, tenant, vault=VAULT, reindexers=GIVER_REINDEXERS, at=clock.now())

    looking = threading.Thread(target=lookup)
    looking.start()
    assert slow.computing.wait(5)
    rotating = threading.Thread(target=rotate)
    rotating.start()
    looking.join(10)
    rotating.join(10)
    assert found == [giver]
    with tenant_tx(app_pool, tenant) as conn:
        assert API.find_by_email(conn, email=email, vault=VAULT) == giver
