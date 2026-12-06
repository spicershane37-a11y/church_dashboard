# SPDX-License-Identifier: AGPL-3.0-or-later
"""Data keys in the database, and sealing through them: a value sealed for church A will
not open as church B, nor under another purpose, nor after tampering (BUILD.md P02)."""

from __future__ import annotations

import threading
from datetime import timedelta

import pytest
from psycopg import errors

from giving.contracts.states import DataKeyKind
from giving.contracts.vault import IndexPurpose, Sealed, SealPurpose, bind
from giving.core.clock import FakeClock
from giving.core.errors import InvalidInput
from giving.db.pool import Pool
from giving.db.tx import tenant_tx
from giving.vault import (
    NoDataKey,
    SealedValueDoesNotOpen,
    WrappedKeyDoesNotOpen,
    blind_index,
    ensure_church_keys,
    open_sealed,
    seal,
)
from giving.vault.keys import (
    add_key_version,
    current_key,
    current_version,
    list_keys,
    load_key,
)
from tests.conftest import TestDatabase, admin_connect
from tests.fixtures.factories import make_church
from tests.integration.vault.support import new_vault

ROW = bind("payment_methods", "bank_name_sealed", "11111111-1111-4111-8111-111111111111")
"""Where a value sealed only to be opened again here is said to live."""

VAULT = new_vault()


def _church_with_keys(pool: Pool, clock: FakeClock):  # type: ignore[no-untyped-def]
    church = make_church(pool, clock)
    with tenant_tx(pool, church.tenant_id) as conn:
        ensure_church_keys(conn, church.tenant_id, vault=VAULT, at=clock.now())
    return church.tenant_id


def test_a_new_church_gets_one_key_of_each_family_once(app_pool: Pool, clock: FakeClock) -> None:
    tenant = make_church(app_pool, clock).tenant_id
    with tenant_tx(app_pool, tenant) as conn:
        assert current_version(conn, tenant, DataKeyKind.SEAL) is None
        ensure_church_keys(conn, tenant, vault=VAULT, at=clock.now())
        ensure_church_keys(conn, tenant, vault=VAULT, at=clock.now())
    with tenant_tx(app_pool, tenant) as conn:
        ensure_church_keys(conn, tenant, vault=VAULT, at=clock.now())
        keys = list_keys(conn, tenant)
        stored = conn.execute(
            "select wrapped_key from tenant_keys where tenant_id = %s", (tenant,)
        ).fetchall()
    assert [(k.kind, k.version, k.retired_at) for k in keys] == [
        (DataKeyKind.INDEX, 1, None),
        (DataKeyKind.SEAL, 1, None),
    ]
    assert all(k.created_at == clock.now() and k.kek_id == "local-v2" for k in keys)
    # Stored only wrapped: the raw key is not in the row.
    with tenant_tx(app_pool, tenant) as conn:
        raw = load_key(conn, tenant, DataKeyKind.SEAL, 1, vault=VAULT)
    assert all(raw not in bytes(row[0]) for row in stored)
    assert "blob" not in repr(keys[0]) or "hidden" in repr(keys[0])


def test_sealing_round_trips_through_the_database(app_pool: Pool, clock: FakeClock) -> None:
    tenant = _church_with_keys(app_pool, clock)
    with tenant_tx(app_pool, tenant) as conn:
        sealed = seal(
            b"FAKE secret",
            tenant_id=tenant,
            purpose=SealPurpose.BANK_NAME,
            vault=VAULT,
            conn=conn,
            bind=ROW,
        )
        again = Sealed.decode(sealed.encode())
        opened = open_sealed(
            again, tenant_id=tenant, purpose=SealPurpose.BANK_NAME, vault=VAULT, conn=conn, bind=ROW
        )
    assert opened == b"FAKE secret"
    assert sealed.key_version == 1


def test_a_value_sealed_for_one_church_will_not_open_for_another(
    app_pool: Pool, clock: FakeClock
) -> None:
    a, b = _church_with_keys(app_pool, clock), _church_with_keys(app_pool, clock)
    with tenant_tx(app_pool, a) as conn:
        sealed = seal(
            b"Test Giver 001",
            tenant_id=a,
            purpose=SealPurpose.GIVER_IDENTITY,
            vault=VAULT,
            conn=conn,
            bind=ROW,
        )
    # Copied into church B and opened there as B's: B's key version 1 does not open it.
    with tenant_tx(app_pool, b) as conn, pytest.raises(SealedValueDoesNotOpen):
        open_sealed(
            sealed,
            tenant_id=b,
            purpose=SealPurpose.GIVER_IDENTITY,
            vault=VAULT,
            conn=conn,
            bind=ROW,
        )
    # Opened as A's from inside B's transaction: A's key is invisible there.
    with tenant_tx(app_pool, b) as conn, pytest.raises(SealedValueDoesNotOpen):
        open_sealed(
            sealed,
            tenant_id=a,
            purpose=SealPurpose.GIVER_IDENTITY,
            vault=VAULT,
            conn=conn,
            bind=ROW,
        )
    # And B cannot seal as A either.
    with tenant_tx(app_pool, b) as conn, pytest.raises(NoDataKey):
        seal(
            b"x", tenant_id=a, purpose=SealPurpose.GIVER_IDENTITY, vault=VAULT, conn=conn, bind=ROW
        )


def test_a_church_key_copied_into_another_church_will_not_unwrap(
    app_pool: Pool, test_db: TestDatabase, clock: FakeClock
) -> None:
    a, b = _church_with_keys(app_pool, clock), _church_with_keys(app_pool, clock)
    # Someone with a superuser login copies A's wrapped seal key over B's.
    with admin_connect(test_db.admin_url) as admin:
        admin.execute(
            "update tenant_keys set wrapped_key = (select wrapped_key from tenant_keys"
            " where tenant_id = %s and kind = 'seal' and version = 1)"
            " where tenant_id = %s and kind = 'seal' and version = 1",
            (a, b),
        )
    with tenant_tx(app_pool, b) as conn, pytest.raises(WrappedKeyDoesNotOpen):
        seal(b"x", tenant_id=b, purpose=SealPurpose.BANK_NAME, vault=VAULT, conn=conn, bind=ROW)


def test_a_value_will_not_open_under_another_purpose(app_pool: Pool, clock: FakeClock) -> None:
    tenant = _church_with_keys(app_pool, clock)
    with tenant_tx(app_pool, tenant) as conn:
        sealed = seal(
            b"rk_test_FAKE001",
            tenant_id=tenant,
            purpose=SealPurpose.PROVIDER_API_KEY,
            vault=VAULT,
            conn=conn,
            bind=ROW,
        )
        for other in set(SealPurpose) - {SealPurpose.PROVIDER_API_KEY}:
            with pytest.raises(SealedValueDoesNotOpen):
                open_sealed(
                    sealed, tenant_id=tenant, purpose=other, vault=VAULT, conn=conn, bind=ROW
                )


def test_a_tampered_value_will_not_open(app_pool: Pool, clock: FakeClock) -> None:
    tenant = _church_with_keys(app_pool, clock)
    with tenant_tx(app_pool, tenant) as conn:
        encoded = seal(
            b"FAKE",
            tenant_id=tenant,
            purpose=SealPurpose.BANK_NAME,
            vault=VAULT,
            conn=conn,
            bind=ROW,
        ).encode()
        for position in range(len(encoded)):
            changed = bytearray(encoded)
            changed[position] ^= 0x01
            with pytest.raises(InvalidInput):
                open_sealed(
                    Sealed.decode(bytes(changed)),
                    tenant_id=tenant,
                    purpose=SealPurpose.BANK_NAME,
                    vault=VAULT,
                    conn=conn,
                    bind=ROW,
                )


def test_nothing_is_sealed_or_indexed_before_the_church_has_keys(
    app_pool: Pool, clock: FakeClock
) -> None:
    tenant = make_church(app_pool, clock).tenant_id
    with tenant_tx(app_pool, tenant) as conn:
        with pytest.raises(NoDataKey):
            seal(
                b"x",
                tenant_id=tenant,
                purpose=SealPurpose.BANK_NAME,
                vault=VAULT,
                conn=conn,
                bind=ROW,
            )
        with pytest.raises(NoDataKey):
            blind_index(
                "giver001@example.test",
                tenant_id=tenant,
                purpose=IndexPurpose.GIVER_EMAIL,
                vault=VAULT,
                conn=conn,
            )
        with pytest.raises(NoDataKey):
            current_key(conn, tenant, DataKeyKind.INDEX, vault=VAULT)


def test_blind_indexes_are_per_church(app_pool: Pool, clock: FakeClock) -> None:
    a, b = _church_with_keys(app_pool, clock), _church_with_keys(app_pool, clock)
    found = []
    for tenant in (a, b):
        with tenant_tx(app_pool, tenant) as conn:
            found.append(
                blind_index(
                    " Giver001@Example.TEST",
                    tenant_id=tenant,
                    purpose=IndexPurpose.GIVER_EMAIL,
                    vault=VAULT,
                    conn=conn,
                )
            )
            assert found[-1] == blind_index(
                "giver001@example.test",
                tenant_id=tenant,
                purpose=IndexPurpose.GIVER_EMAIL,
                vault=VAULT,
                conn=conn,
            )
    assert found[0] != found[1]


def test_a_new_key_version_retires_the_old_which_still_opens(
    app_pool: Pool, clock: FakeClock
) -> None:
    tenant = _church_with_keys(app_pool, clock)
    with tenant_tx(app_pool, tenant) as conn:
        old = seal(
            b"old",
            tenant_id=tenant,
            purpose=SealPurpose.BANK_NAME,
            vault=VAULT,
            conn=conn,
            bind=ROW,
        )
    clock.advance(timedelta(days=1))
    with tenant_tx(app_pool, tenant) as conn:
        assert add_key_version(conn, tenant, DataKeyKind.SEAL, vault=VAULT, at=clock.now()) == 2
        new = seal(
            b"new",
            tenant_id=tenant,
            purpose=SealPurpose.BANK_NAME,
            vault=VAULT,
            conn=conn,
            bind=ROW,
        )
        assert new.key_version == 2
        assert (
            open_sealed(
                old,
                tenant_id=tenant,
                purpose=SealPurpose.BANK_NAME,
                vault=VAULT,
                conn=conn,
                bind=ROW,
            )
            == b"old"
        )
        keys = {(k.kind, k.version): k for k in list_keys(conn, tenant)}
    assert keys[(DataKeyKind.SEAL, 1)].retired_at == clock.now()
    assert keys[(DataKeyKind.SEAL, 2)].retired_at is None
    assert keys[(DataKeyKind.INDEX, 1)].retired_at is None


def test_a_value_naming_a_key_version_the_church_lacks_is_refused(
    app_pool: Pool, clock: FakeClock
) -> None:
    tenant = _church_with_keys(app_pool, clock)
    with tenant_tx(app_pool, tenant) as conn:
        sealed = seal(
            b"x", tenant_id=tenant, purpose=SealPurpose.BANK_NAME, vault=VAULT, conn=conn, bind=ROW
        )
        relabelled = Sealed(key_version=9, nonce=sealed.nonce, ciphertext=sealed.ciphertext)
        with pytest.raises(SealedValueDoesNotOpen):
            open_sealed(
                relabelled,
                tenant_id=tenant,
                purpose=SealPurpose.BANK_NAME,
                vault=VAULT,
                conn=conn,
                bind=ROW,
            )


def _in_parallel_with_first_holding(pool: Pool, tenant, first, second) -> list[BaseException]:  # type: ignore[no-untyped-def]
    """Run ``first`` in a transaction that stays open while ``second`` starts in another
    thread, then commit ``first``. Returns the errors ``second`` raised."""
    problems: list[BaseException] = []
    started = threading.Event()

    def other() -> None:
        try:
            with tenant_tx(pool, tenant) as conn:
                started.set()
                second(conn)
        except BaseException as exc:  # noqa: BLE001 - reported to the test
            problems.append(exc)

    with tenant_tx(pool, tenant) as conn:
        first(conn)
        thread = threading.Thread(target=other)
        thread.start()
        started.wait(5)
        thread.join(0.5)  # give it time to reach the lock (or the unique index)
    thread.join(10)
    return problems


def test_two_workers_making_a_churchs_first_keys_do_not_collide(
    app_pool: Pool, clock: FakeClock
) -> None:
    tenant = make_church(app_pool, clock).tenant_id

    def make(conn):  # type: ignore[no-untyped-def]
        ensure_church_keys(conn, tenant, vault=VAULT, at=clock.now())

    assert _in_parallel_with_first_holding(app_pool, tenant, make, make) == []
    with tenant_tx(app_pool, tenant) as conn:
        assert len(list_keys(conn, tenant)) == 2


def test_two_workers_adding_a_key_version_do_not_collide(app_pool: Pool, clock: FakeClock) -> None:
    tenant = _church_with_keys(app_pool, clock)

    def add(conn):  # type: ignore[no-untyped-def]
        add_key_version(conn, tenant, DataKeyKind.SEAL, vault=VAULT, at=clock.now())

    assert _in_parallel_with_first_holding(app_pool, tenant, add, add) == []
    with tenant_tx(app_pool, tenant) as conn:
        assert current_version(conn, tenant, DataKeyKind.SEAL) == 3
        unretired = [
            k for k in list_keys(conn, tenant) if k.kind is DataKeyKind.SEAL and not k.retired_at
        ]
    assert [k.version for k in unretired] == [3]


def test_the_program_cannot_rewrite_or_delete_a_wrapped_key(
    app_pool: Pool, clock: FakeClock
) -> None:
    tenant = _church_with_keys(app_pool, clock)
    with tenant_tx(app_pool, tenant) as conn, pytest.raises(errors.InsufficientPrivilege):
        conn.execute("delete from tenant_keys")
    with tenant_tx(app_pool, tenant) as conn, pytest.raises(errors.InsufficientPrivilege):
        conn.execute("update tenant_keys set version = version + 10")
    # Migration 0002 (contract-gaps 61): a key may be re-wrapped under a new master key, and
    # its guard refuses every other change.
    with (
        tenant_tx(app_pool, tenant) as conn,
        pytest.raises(errors.RaiseException, match="newest data key"),
    ):
        conn.execute("update tenant_keys set retired_at = %s", (clock.now(),))
    with tenant_tx(app_pool, tenant) as conn:
        assert conn.execute("update tenant_keys set kek_version = kek_version").rowcount == 2
