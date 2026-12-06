# SPDX-License-Identifier: AGPL-3.0-or-later
"""Key rotation: interrupted at any point it can be resumed with nothing lost; index
rotation is all or nothing; every sealed column is accounted for (BUILD.md P02)."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import timedelta

import pytest

from giving.contracts.states import DataKeyKind
from giving.contracts.vault import KeyVault, Sealed, SealPurpose, WrappedKey, place
from giving.core.clock import FakeClock
from giving.core.errors import Conflict, NotFound
from giving.core.ids import GiverId, PaymentMethodId, TenantId
from giving.db.pool import Pool
from giving.db.tx import tenant_tx
from giving.givers import GIVER_REINDEXERS, GIVER_RESEALERS, Givers
from giving.givers.api import church_of
from giving.vault import (
    ensure_church_keys,
    open_sealed,
    reseal_all,
    reseal_step,
    rotate_index_key,
    rotate_seal_key,
    rotation_status,
)
from giving.vault.keys import current_version, list_keys
from giving.vault.rotation import INDEXED_COLUMNS, SEALED_COLUMNS, ColumnStatus
from tests.fixtures.factories import giver_email, giver_name, insert_user, make_church
from tests.integration.vault.support import FailingVault, bank_state, new_vault, send_to

VAULT = new_vault()
API = Givers()
_people = iter(range(10_000, 20_000))


@dataclass
class Church:
    tenant: TenantId
    people: dict[GiverId, tuple[str, str]]
    banks: dict[PaymentMethodId, str]


def _church(pool: Pool, clock: FakeClock, *, givers: int = 3, banks: int = 2) -> Church:
    tenant = make_church(pool, clock).tenant_id
    people: dict[GiverId, tuple[str, str]] = {}
    bank_names: dict[PaymentMethodId, str] = {}
    with tenant_tx(pool, tenant) as conn:
        for i in range(givers):
            n = next(_people)
            made = API.find_or_create_by_email(
                conn, email=giver_email(n), name=giver_name(n), vault=VAULT, at=clock.now()
            )
            people[made.id] = (giver_name(n), giver_email(n))
            if i < banks:
                name = f"FAKE Test Bank {n:03d}"
                method = API.save_payment_method(
                    conn, made.id, bank_state(bank=name), vault=VAULT, at=clock.now()
                )
                bank_names[method.id] = name
    return Church(tenant, people, bank_names)


def _status(pool: Pool, tenant: TenantId) -> dict[str, dict[int, int]]:
    with tenant_tx(pool, tenant) as conn:
        return {f"{s.table}.{s.column}": s.by_version for s in rotation_status(conn, tenant)}


def _assert_nothing_lost(pool: Pool, church: Church) -> None:
    """Every name, email and bank name still opens to what it was, and every giver is
    still found by email."""
    with tenant_tx(pool, church.tenant) as conn:
        for giver_id, (name, email) in church.people.items():
            identity = API.read_identity(
                conn, giver_id, decision=send_to(church.tenant, giver_id), vault=VAULT
            )
            assert (identity.name, identity.email) == (name, email)
            found = API.find_by_email(conn, email=email, vault=VAULT)
            assert found is not None
            assert found.id == giver_id
        for method_id, bank in church.banks.items():
            row = conn.execute(
                "select bank_name_sealed from payment_methods where id = %s", (method_id,)
            ).fetchone()
            assert row is not None
            opened = open_sealed(
                Sealed.decode(bytes(row[0])),
                tenant_id=church.tenant,
                purpose=SealPurpose.BANK_NAME,
                vault=VAULT,
                conn=conn,
                bind=place(SealPurpose.BANK_NAME, method_id),
            )
            assert opened == bank.encode()


# --- The list of sealed columns -----------------------------------------------------------


def test_every_sealed_and_indexed_column_is_listed(app_pool: Pool, clock: FakeClock) -> None:
    tenant = make_church(app_pool, clock).tenant_id
    with tenant_tx(app_pool, tenant) as conn:
        sealed = conn.execute(
            "select table_name, column_name from information_schema.columns"
            " where table_schema = 'public' and data_type = 'bytea'"
            " and column_name like '%%\\_sealed'"
        ).fetchall()
        indexed = conn.execute(
            "select table_name, column_name from information_schema.columns"
            " where table_schema = 'public' and column_name like '%%\\_bidx\\_key\\_version'"
        ).fetchall()
    assert set(sealed) == set(SEALED_COLUMNS)
    assert set(indexed) == set(INDEXED_COLUMNS)
    assert len(sealed) == len(SEALED_COLUMNS)


def test_the_status_counts_values_by_key_version(app_pool: Pool, clock: FakeClock) -> None:
    church = _church(app_pool, clock, givers=3, banks=2)
    status = _status(app_pool, church.tenant)
    assert status["givers.identity_sealed"] == {1: 3}
    assert status["payment_methods.bank_name_sealed"] == {1: 2}
    assert status["givers.email_bidx_key_version"] == {1: 3}
    assert status["audit_log.reason_sealed"] == {}
    with tenant_tx(app_pool, church.tenant) as conn:
        assert all(isinstance(s, ColumnStatus) for s in rotation_status(conn, church.tenant))


# --- Seal keys ----------------------------------------------------------------------------


def test_a_seal_key_rotation_reseals_everything_and_loses_nothing(
    app_pool: Pool, clock: FakeClock
) -> None:
    church = _church(app_pool, clock, givers=5, banks=3)
    clock.advance(timedelta(days=1))
    with tenant_tx(app_pool, church.tenant) as conn:
        assert rotate_seal_key(conn, church.tenant, vault=VAULT, at=clock.now()) == 2
    # Something new sealed between the stages goes straight under version 2.
    with tenant_tx(app_pool, church.tenant) as conn:
        n = next(_people)
        made = API.find_or_create_by_email(
            conn, email=giver_email(n), name=giver_name(n), vault=VAULT, at=clock.now()
        )
        church.people[made.id] = (giver_name(n), giver_email(n))
    assert _status(app_pool, church.tenant)["givers.identity_sealed"] == {1: 5, 2: 1}
    final = reseal_all(app_pool, church.tenant, vault=VAULT, resealers=GIVER_RESEALERS, limit=2)
    by_name = {f"{s.table}.{s.column}": s.by_version for s in final}
    assert by_name["givers.identity_sealed"] == {2: 6}
    assert by_name["payment_methods.bank_name_sealed"] == {2: 3}
    _assert_nothing_lost(app_pool, church)
    with tenant_tx(app_pool, church.tenant) as conn:
        seal_keys = [k for k in list_keys(conn, church.tenant) if k.kind is DataKeyKind.SEAL]
    assert [(k.version, k.retired_at is not None) for k in seal_keys] == [(1, True), (2, False)]


def test_a_reseal_interrupted_at_any_point_resumes_with_nothing_lost(
    app_pool: Pool, clock: FakeClock
) -> None:
    """Crash after 0, 1, 2 ... key unwraps (every read and every write of a value needs
    one), then run again with a working vault. Ends once a run gets through uncrashed."""
    crash_after = 0
    while True:
        church = _church(app_pool, clock, givers=3, banks=2)
        with tenant_tx(app_pool, church.tenant) as conn:
            rotate_seal_key(conn, church.tenant, vault=VAULT, at=clock.now())
        failing = FailingVault(VAULT, crash_after)
        try:
            reseal_all(app_pool, church.tenant, vault=failing, resealers=GIVER_RESEALERS, limit=2)
        except RuntimeError:
            crashed = True
        else:
            crashed = False
        _assert_nothing_lost(app_pool, church)  # even mid-way, everything opens
        reseal_all(app_pool, church.tenant, vault=VAULT, resealers=GIVER_RESEALERS, limit=2)
        status = _status(app_pool, church.tenant)
        assert status["givers.identity_sealed"] == {2: 3}
        assert status["payment_methods.bank_name_sealed"] == {2: 2}
        _assert_nothing_lost(app_pool, church)
        if not crashed:
            break
        crash_after += 1
    # Each batch that finds work unwraps the old and the new key once (review F7): givers
    # 2 + 1 values and banks 2, at 2 a batch, make three such batches.
    assert crash_after == 6


def test_a_rotation_twice_before_resealing_ends_on_the_newest_key(
    app_pool: Pool, clock: FakeClock
) -> None:
    church = _church(app_pool, clock)
    for expected in (2, 3):
        with tenant_tx(app_pool, church.tenant) as conn:
            assert rotate_seal_key(conn, church.tenant, vault=VAULT, at=clock.now()) == expected
    reseal_all(app_pool, church.tenant, vault=VAULT, resealers=GIVER_RESEALERS)
    assert _status(app_pool, church.tenant)["givers.identity_sealed"] == {3: 3}
    _assert_nothing_lost(app_pool, church)


def test_resealing_a_church_without_keys_does_nothing(app_pool: Pool, clock: FakeClock) -> None:
    tenant = make_church(app_pool, clock).tenant_id
    with tenant_tx(app_pool, tenant) as conn:
        assert reseal_step(conn, tenant, vault=VAULT, resealers=GIVER_RESEALERS) == 0


@dataclass
class EraseDuringUnwrap:
    """A vault that, on its first unwrap, starts an erasure of ``giver`` in another thread
    and gives it time to run: an erasure racing a re-seal batch between its read and its
    write."""

    inner: KeyVault
    pool: Pool
    tenant: TenantId
    giver: GiverId
    clock: FakeClock
    thread: threading.Thread | None = None

    def _erase(self) -> None:
        with tenant_tx(self.pool, self.tenant) as conn:
            API.erase(conn, self.giver, vault=self.inner, at=self.clock.now())

    def wrap(self, data_key: bytes, tenant_id: TenantId) -> WrappedKey:
        return self.inner.wrap(data_key, tenant_id)

    def unwrap(self, wrapped: WrappedKey, tenant_id: TenantId) -> bytes:
        if self.thread is None:
            self.thread = threading.Thread(target=self._erase)
            self.thread.start()
            self.thread.join(1.0)  # with the lock it waits; without it, it commits now
        return self.inner.unwrap(wrapped, tenant_id)

    def service_mac(self, message: bytes) -> bytes:
        return self.inner.service_mac(message)


def test_an_erasure_during_a_reseal_batch_is_not_undone(app_pool: Pool, clock: FakeClock) -> None:
    church = _church(app_pool, clock, givers=1, banks=0)
    (giver_id,) = church.people
    with tenant_tx(app_pool, church.tenant) as conn:
        rotate_seal_key(conn, church.tenant, vault=VAULT, at=clock.now())
    racing = EraseDuringUnwrap(VAULT, app_pool, church.tenant, giver_id, clock)
    reseal_all(app_pool, church.tenant, vault=racing, resealers=GIVER_RESEALERS)
    assert racing.thread is not None
    racing.thread.join(10)
    with tenant_tx(app_pool, church.tenant) as conn, pytest.raises(NotFound):
        API.read_identity(conn, giver_id, decision=send_to(church.tenant, giver_id), vault=VAULT)


# --- Index keys ---------------------------------------------------------------------------


def test_an_index_key_rotation_reindexes_every_giver_in_one_go(
    app_pool: Pool, clock: FakeClock
) -> None:
    church = _church(app_pool, clock, givers=4, banks=0)
    erased = next(iter(church.people))
    with tenant_tx(app_pool, church.tenant) as conn:
        API.erase(conn, erased, vault=VAULT, at=clock.now())
        before = dict(conn.execute("select id, email_bidx from givers").fetchall())
    del church.people[erased]
    clock.advance(timedelta(days=1))
    with tenant_tx(app_pool, church.tenant) as conn:
        version = rotate_index_key(
            conn, church.tenant, vault=VAULT, reindexers=GIVER_REINDEXERS, at=clock.now()
        )
        after = dict(conn.execute("select id, email_bidx from givers").fetchall())
        assert current_version(conn, church.tenant, DataKeyKind.INDEX) == 2
    assert version == 2
    assert all(before[g] != after[g] for g in before)
    assert _status(app_pool, church.tenant)["givers.email_bidx_key_version"] == {2: 4}
    _assert_nothing_lost(app_pool, church)


def test_an_index_rotation_that_crashes_changes_nothing(app_pool: Pool, clock: FakeClock) -> None:
    church = _church(app_pool, clock, givers=3, banks=0)
    with pytest.raises(RuntimeError), tenant_tx(app_pool, church.tenant) as conn:
        rotate_index_key(
            conn,
            church.tenant,
            vault=FailingVault(VAULT, 1),
            reindexers=GIVER_REINDEXERS,
            at=clock.now(),
        )
    with tenant_tx(app_pool, church.tenant) as conn:
        assert current_version(conn, church.tenant, DataKeyKind.INDEX) == 1
    _assert_nothing_lost(app_pool, church)


def test_an_index_rotation_refuses_to_leave_any_row_unfindable(
    app_pool: Pool, clock: FakeClock
) -> None:
    """``users`` (P09) also holds email indexes; with no reindexer for it, the rotation
    must refuse rather than lock every church user out."""
    church = _church(app_pool, clock, givers=2, banks=0)
    with tenant_tx(app_pool, church.tenant) as conn:
        insert_user(conn, church.tenant, clock)
    with pytest.raises(Conflict), tenant_tx(app_pool, church.tenant) as conn:
        rotate_index_key(
            conn, church.tenant, vault=VAULT, reindexers=GIVER_REINDEXERS, at=clock.now()
        )
    with tenant_tx(app_pool, church.tenant) as conn:
        assert current_version(conn, church.tenant, DataKeyKind.INDEX) == 1
    _assert_nothing_lost(app_pool, church)


def test_a_giver_made_during_an_index_rotation_is_still_found(
    app_pool: Pool, clock: FakeClock
) -> None:
    """The rotation holds the church's key lock; a new giver waits for it and is then
    indexed under the new key, not the retired one."""
    church = _church(app_pool, clock, givers=1, banks=0)
    n = next(_people)
    made: list[GiverId] = []

    def new_giver() -> None:
        with tenant_tx(app_pool, church.tenant) as conn:
            made.append(
                API.find_or_create_by_email(
                    conn, email=giver_email(n), name=giver_name(n), vault=VAULT, at=clock.now()
                ).id
            )

    with tenant_tx(app_pool, church.tenant) as conn:
        rotate_index_key(
            conn, church.tenant, vault=VAULT, reindexers=GIVER_REINDEXERS, at=clock.now()
        )
        thread = threading.Thread(target=new_giver)
        thread.start()
        thread.join(1.0)
    thread.join(10)
    church.people[made[0]] = (giver_name(n), giver_email(n))
    _assert_nothing_lost(app_pool, church)
    assert _status(app_pool, church.tenant)["givers.email_bidx_key_version"] == {2: 2}


def test_keys_are_made_for_a_church_with_none(app_pool: Pool, clock: FakeClock) -> None:
    tenant = make_church(app_pool, clock).tenant_id
    with tenant_tx(app_pool, tenant) as conn:
        assert church_of(conn) == tenant
        ensure_church_keys(conn, tenant, vault=VAULT, at=clock.now())
        assert rotate_index_key(conn, tenant, vault=VAULT, reindexers=(), at=clock.now()) == 2
