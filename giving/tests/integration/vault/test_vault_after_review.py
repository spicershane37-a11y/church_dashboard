# SPDX-License-Identifier: AGPL-3.0-or-later
"""The vault after the Phase 1 review (reviews/vault-givers.md): re-sealing never
overwrites a concurrent change (F4) and one bad value never stops it (F11); each key
version is unwrapped once per batch (F7); erased givers keep random indexes (F10); a new
master key re-wraps every data key (contract-gaps 61); a new church's first keys come from
``first_church_keys`` (decision 26); ``blind_index_versioned`` is the contract's
(contract-gaps 39)."""

from __future__ import annotations

import base64
import logging
import secrets
import threading
from dataclasses import dataclass
from typing import cast

import pytest

from giving.contracts.states import DataKeyKind
from giving.contracts.vault import (
    IndexPurpose,
    KeyVault,
    Sealed,
    SealPurpose,
    WrappedKey,
    bind,
    place,
)
from giving.core.clock import FakeClock
from giving.core.ids import GiverId, PaymentMethodId, TenantId
from giving.db.pool import Pool
from giving.db.tx import service_tx, tenant_tx
from giving.givers import GIVER_REINDEXERS, GIVER_RESEALERS, Givers
from giving.vault import (
    LocalKeyVault,
    WrappedKeyDoesNotOpen,
    blind_index,
    blind_index_versioned,
    ensure_church_keys,
    first_church_keys,
    open_sealed,
    reseal_all,
    reseal_step,
    rewrap_church_keys,
    rotate_index_key,
    rotate_seal_key,
    rotation_status,
    seal,
)
from giving.vault.crypto import index_with_key
from giving.vault.keys import KeyRing, list_keys, load_key
from tests.fixtures.factories import (
    church_name,
    church_profile,
    giver_email,
    giver_name,
    make_church,
    next_church_number,
)
from tests.fixtures.real_stack import RealStack
from tests.integration.vault.support import CountingVault, bank_state, new_vault, send_to

ROW = bind("payment_methods", "bank_name_sealed", "11111111-1111-4111-8111-111111111111")
"""Where a value sealed only to be opened again here is said to live."""

VAULT = new_vault()
API = Givers()
_people = iter(range(30_000, 40_000))
BANK_RESEALER = GIVER_RESEALERS[1]


def _givers(pool: Pool, tenant: TenantId, clock: FakeClock, count: int) -> list[GiverId]:
    made = []
    with tenant_tx(pool, tenant) as conn:
        for _ in range(count):
            n = next(_people)
            made.append(
                API.find_or_create_by_email(
                    conn, email=giver_email(n), name=giver_name(n), vault=VAULT, at=clock.now()
                ).id
            )
    return made


def _bank_name(pool: Pool, tenant: TenantId, method: PaymentMethodId) -> bytes:
    with tenant_tx(pool, tenant) as conn:
        row = conn.execute(
            "select bank_name_sealed from payment_methods where id = %s", (method,)
        ).fetchone()
        assert row is not None
        return open_sealed(
            Sealed.decode(bytes(row[0])),
            tenant_id=tenant,
            purpose=SealPurpose.BANK_NAME,
            vault=VAULT,
            conn=conn,
            bind=place(SealPurpose.BANK_NAME, method),
        )


def _status(pool: Pool, tenant: TenantId) -> dict[str, dict[int, int]]:
    with tenant_tx(pool, tenant) as conn:
        return {f"{s.table}.{s.column}": s.by_version for s in rotation_status(conn, tenant)}


# --- F4: compare and swap ----------------------------------------------------------------


@dataclass
class WriteDuringReseal:
    """A vault that, on its first unwrap (a re-seal batch has read its rows and is about to
    open the first), lets another writer change that bank name and commit. The writer holds
    no key lock, as a package that relies on its resealer's compare and swap would not."""

    inner: KeyVault
    pool: Pool
    tenant: TenantId
    method: PaymentMethodId
    new_name: bytes
    done: bool = False

    def _write(self) -> None:
        with tenant_tx(self.pool, self.tenant) as conn:
            sealed = seal(
                self.new_name,
                tenant_id=self.tenant,
                purpose=SealPurpose.BANK_NAME,
                vault=self.inner,
                conn=conn,
                bind=place(SealPurpose.BANK_NAME, self.method),
            )
            conn.execute(
                "update payment_methods set bank_name_sealed = %s where id = %s",
                (sealed.encode(), self.method),
            )

    def wrap(self, data_key: bytes, tenant_id: TenantId) -> WrappedKey:
        return self.inner.wrap(data_key, tenant_id)

    def unwrap(self, wrapped: WrappedKey, tenant_id: TenantId) -> bytes:
        if not self.done:
            self.done = True
            writer = threading.Thread(target=self._write)
            writer.start()
            writer.join(10)
        return self.inner.unwrap(wrapped, tenant_id)

    def service_mac(self, message: bytes) -> bytes:
        return self.inner.service_mac(message)


def test_a_reseal_never_overwrites_a_value_changed_after_it_was_read(
    app_pool: Pool, clock: FakeClock
) -> None:
    tenant = make_church(app_pool, clock).tenant_id
    (giver,) = _givers(app_pool, tenant, clock, 1)
    with tenant_tx(app_pool, tenant) as conn:
        method = API.save_payment_method(
            conn, giver, bank_state(bank="FAKE Test Bank 301"), vault=VAULT, at=clock.now()
        )
        rotate_seal_key(conn, tenant, vault=VAULT, at=clock.now())
    racing = WriteDuringReseal(VAULT, app_pool, tenant, method.id, b"FAKE Test Bank 302")
    with tenant_tx(app_pool, tenant) as conn:
        count = reseal_step(conn, tenant, vault=racing, resealers=(BANK_RESEALER,))
    assert racing.done
    assert count == 0  # the one value read had changed: nothing re-sealed
    assert _bank_name(app_pool, tenant, method.id) == b"FAKE Test Bank 302"
    assert _status(app_pool, tenant)["payment_methods.bank_name_sealed"] == {2: 1}


# --- F11: one bad value ------------------------------------------------------------------


def test_values_that_will_not_open_are_skipped_and_the_rest_resealed(
    app_pool: Pool, clock: FakeClock, caplog: pytest.LogCaptureFixture
) -> None:
    """The two givers first in id order get values that will not open (bytes that are not
    a sealed value; a value sealed for another purpose): with batches of one, every other
    giver is still re-sealed, the run ends, and both are reported by id only."""
    tenant = make_church(app_pool, clock).tenant_id
    givers = sorted(_givers(app_pool, tenant, clock, 4), key=str)
    garbage, wrong_purpose = givers[:2]
    with tenant_tx(app_pool, tenant) as conn:
        other = seal(
            b"FAKE not an identity",
            tenant_id=tenant,
            purpose=SealPurpose.BANK_NAME,
            vault=VAULT,
            conn=conn,
            bind=place(SealPurpose.GIVER_IDENTITY, wrong_purpose),
        )
        update = "update givers set identity_sealed = %s where id = %s"
        conn.execute(update, (b"FAKE not a sealed value", garbage))
        conn.execute(update, (other.encode(), wrong_purpose))
        rotate_seal_key(conn, tenant, vault=VAULT, at=clock.now())
    caplog.set_level(logging.WARNING, logger="giving.givers.rotation")
    for _ in range(2):  # and again: it never raises
        reseal_all(app_pool, tenant, vault=VAULT, resealers=GIVER_RESEALERS, limit=1)
    assert _status(app_pool, tenant)["givers.identity_sealed"] == {0: 1, 1: 1, 2: 2}
    with tenant_tx(app_pool, tenant) as conn:
        for good in givers[2:]:
            API.read_identity(conn, good, decision=send_to(tenant, good), vault=VAULT)
    warning = caplog.records[-1].getMessage()
    assert "skipped 2 values" in warning
    assert str(garbage) in warning
    assert str(wrong_purpose) in warning
    assert "FAKE" not in caplog.text


# --- F7: each key version unwrapped once per batch ---------------------------------------


def test_a_batch_unwraps_each_key_version_once(app_pool: Pool, clock: FakeClock) -> None:
    tenant = make_church(app_pool, clock).tenant_id
    givers = _givers(app_pool, tenant, clock, 5)
    with tenant_tx(app_pool, tenant) as conn:
        for giver in givers[:3]:
            API.save_payment_method(conn, giver, bank_state(), vault=VAULT, at=clock.now())
        rotate_seal_key(conn, tenant, vault=VAULT, at=clock.now())
    counting = CountingVault(VAULT)
    with tenant_tx(app_pool, tenant) as conn:
        assert reseal_step(conn, tenant, vault=counting, resealers=GIVER_RESEALERS) == 8
    assert counting.unwraps == 4  # old and new key, once for each of the two resealers
    counting = CountingVault(VAULT)
    with tenant_tx(app_pool, tenant) as conn:
        rotate_index_key(conn, tenant, vault=counting, reindexers=GIVER_REINDEXERS, at=clock.now())
    assert counting.unwraps == 2  # the new index key and the seal key, not 1 + 5


# --- F10: erased givers --------------------------------------------------------------------


def test_a_key_ring_never_shows_its_keys(app_pool: Pool, clock: FakeClock) -> None:
    tenant = make_church(app_pool, clock).tenant_id
    with tenant_tx(app_pool, tenant) as conn:
        ensure_church_keys(conn, tenant, vault=VAULT, at=clock.now())
        ring = KeyRing(conn, tenant, vault=VAULT)
        key = ring.key(DataKeyKind.SEAL, 1)
        assert ring.key(DataKeyKind.SEAL, 1) is key
    for form in (key.hex(), repr(key)[2:-1], base64.b64encode(key).decode()):
        assert form not in repr(ring)
    assert repr(ring) == "KeyRing(1 keys, <hidden>)"


def test_erased_givers_keep_random_indexes_through_an_index_rotation(
    app_pool: Pool, clock: FakeClock
) -> None:
    tenant = make_church(app_pool, clock).tenant_id
    erased = _givers(app_pool, tenant, clock, 3)[:2]
    with tenant_tx(app_pool, tenant) as conn:
        for giver in erased:
            API.erase(conn, giver, vault=VAULT, at=clock.now())
        version = rotate_index_key(
            conn, tenant, vault=VAULT, reindexers=GIVER_REINDEXERS, at=clock.now()
        )
        new_key = load_key(conn, tenant, DataKeyKind.INDEX, version, vault=VAULT)
        rows = conn.execute(
            "select email_bidx from givers where id = any(%s)", (list(erased),)
        ).fetchall()
    empty = index_with_key(new_key, "", purpose=IndexPurpose.GIVER_EMAIL)
    indexes = [bytes(r[0]) for r in rows]
    assert len(set(indexes)) == 2
    assert empty not in indexes


# --- Contract-gaps 61: a new master key ----------------------------------------------------


def test_a_new_master_key_rewraps_every_data_key_and_the_old_one_can_go(
    app_pool: Pool, clock: FakeClock
) -> None:
    old, new = secrets.token_bytes(32), secrets.token_bytes(32)
    before = LocalKeyVault({1: old})
    tenant = make_church(app_pool, clock).tenant_id
    with tenant_tx(app_pool, tenant) as conn:
        ensure_church_keys(conn, tenant, vault=before, at=clock.now())
        rotate_seal_key(conn, tenant, vault=before, at=clock.now())
        sealed = seal(
            b"FAKE Test Bank 303",
            tenant_id=tenant,
            purpose=SealPurpose.BANK_NAME,
            vault=before,
            conn=conn,
            bind=ROW,
        )
        index = blind_index(
            "giver303@example.test", tenant_id=tenant, purpose=IndexPurpose.GIVER_EMAIL,
            vault=before, conn=conn,
        )  # fmt: skip
    both = LocalKeyVault({1: old, 2: new})
    with tenant_tx(app_pool, tenant) as conn:
        assert rewrap_church_keys(conn, tenant, vault=both, at=clock.now()) == 3
    with tenant_tx(app_pool, tenant) as conn:
        assert rewrap_church_keys(conn, tenant, vault=both, at=clock.now()) == 0
        assert {k.kek_version for k in list_keys(conn, tenant)} == {2}
    after = LocalKeyVault({2: new})  # the old master key dropped
    with tenant_tx(app_pool, tenant) as conn:
        opened = open_sealed(
            sealed,
            tenant_id=tenant,
            purpose=SealPurpose.BANK_NAME,
            vault=after,
            conn=conn,
            bind=ROW,
        )
        again = blind_index(
            "giver303@example.test", tenant_id=tenant, purpose=IndexPurpose.GIVER_EMAIL,
            vault=after, conn=conn,
        )  # fmt: skip
        with pytest.raises(WrappedKeyDoesNotOpen):
            load_key(conn, tenant, DataKeyKind.SEAL, 1, vault=before)
    assert opened == b"FAKE Test Bank 303"
    assert again == index


# --- Decision 26: a new church's first keys ------------------------------------------------


def test_first_church_keys_are_what_the_database_stores_for_a_new_church(
    app_pool: Pool, clock: FakeClock
) -> None:
    tenant = make_church(app_pool, clock).tenant_id
    kek_id, kek_version, seal_wrapped, index_wrapped = first_church_keys(VAULT)(tenant)
    with service_tx(app_pool) as conn:
        conn.execute(
            "select add_first_church_keys(%s, %s, %s, %s, %s, %s)",
            (tenant, kek_id, kek_version, seal_wrapped, index_wrapped, clock.now()),
        )
    with tenant_tx(app_pool, tenant) as conn:
        ensure_church_keys(conn, tenant, vault=VAULT, at=clock.now())  # nothing to add
        keys = list_keys(conn, tenant)
        sealed = seal(
            b"FAKE Test Bank 304", tenant_id=tenant, purpose=SealPurpose.BANK_NAME,
            vault=VAULT, conn=conn,
            bind=ROW,
        )  # fmt: skip
        opened = open_sealed(
            sealed,
            tenant_id=tenant,
            purpose=SealPurpose.BANK_NAME,
            vault=VAULT,
            conn=conn,
            bind=ROW,
        )
        index, version = blind_index_versioned(
            "giver304@example.test", tenant_id=tenant, purpose=IndexPurpose.GIVER_EMAIL,
            vault=VAULT, conn=conn,
        )  # fmt: skip
        seal_key = load_key(conn, tenant, DataKeyKind.SEAL, 1, vault=VAULT)
        index_key = load_key(conn, tenant, DataKeyKind.INDEX, 1, vault=VAULT)
    assert [(k.kind, k.version) for k in keys] == [(DataKeyKind.INDEX, 1), (DataKeyKind.SEAL, 1)]
    assert opened == b"FAKE Test Bank 304"
    assert version == 1
    assert len(index) == 32
    assert seal_key != index_key


# --- Contract-gaps 39: the index and its version -----------------------------------------


def test_the_versioned_index_is_the_index_and_the_current_version(
    app_pool: Pool, clock: FakeClock
) -> None:
    tenant = make_church(app_pool, clock).tenant_id
    with tenant_tx(app_pool, tenant) as conn:
        ensure_church_keys(conn, tenant, vault=VAULT, at=clock.now())
        rotate_index_key(conn, tenant, vault=VAULT, reindexers=(), at=clock.now())
        email, purpose = "giver305@example.test", IndexPurpose.GIVER_EMAIL
        index, version = blind_index_versioned(
            email, tenant_id=tenant, purpose=purpose, vault=VAULT, conn=conn
        )
        assert index == blind_index(
            email, tenant_id=tenant, purpose=purpose, vault=VAULT, conn=conn
        )
        new_key = load_key(conn, tenant, DataKeyKind.INDEX, 2, vault=VAULT)
    assert version == 2
    assert index == index_with_key(
        new_key, "giver305@example.test", purpose=IndexPurpose.GIVER_EMAIL
    )


def test_the_real_create_church_makes_first_keys_the_vault_opens(real_stack: object) -> None:
    """Decision 26 with the real neighbour (R5, R6): ``Tenancy`` built with
    ``first_church_keys(vault)`` makes the keys in ``create_church``'s own transaction."""
    stack = cast(RealStack, real_stack)
    n = next_church_number()
    with service_tx(stack.pool) as conn:
        tenant = stack.tenancy.create_church(
            conn, slug=f"test-church-{n:03d}", display_name=church_name(n),
            time_zone="America/New_York", at=stack.clock.now(), profile=church_profile(n),
        )  # fmt: skip
    with tenant_tx(stack.pool, tenant) as conn:
        kinds = {k.kind for k in list_keys(conn, tenant)}
        sealed = seal(
            b"FAKE Test Bank 306", tenant_id=tenant, purpose=SealPurpose.BANK_NAME,
            vault=stack.vault, conn=conn,
            bind=ROW,
        )  # fmt: skip
    assert kinds == set(DataKeyKind) - {DataKeyKind.AUDIT}  # audit: made when first used (fix A)
    assert sealed.key_version == 1
