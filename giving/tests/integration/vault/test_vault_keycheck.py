# SPDX-License-Identifier: AGPL-3.0-or-later
"""The master keys are checked against the database before anything is done (fix B item 4;
R4 finding 6), and data keys wrapped before fix B move to the derived wrapping key."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from psycopg import errors

from giving.contracts.states import DataKeyKind
from giving.contracts.vault import SealPurpose, bind
from giving.core.clock import FakeClock
from giving.core.ids import TenantId
from giving.db.migrate import migrate
from giving.db.pool import Pool, make_pool
from giving.db.tx import service_tx, tenant_tx
from giving.vault import ensure_church_keys, keycheck, open_sealed, rewrap_church_keys, seal
from giving.vault.keycheck import WrongMasterKey, check_master_keys
from giving.vault.keys import list_keys, load_key
from giving.vault.local import LEGACY_KEK_ID, LOCAL_KEK_ID, LocalKeyVault
from tests.conftest import EPOCH, TestDatabase
from tests.fixtures.factories import make_church

pytestmark = pytest.mark.db


ROW = bind("payment_methods", "bank_name_sealed", "11111111-1111-4111-8111-111111111111")
"""Where a value sealed only to be opened again here is said to live."""


@pytest.fixture
def pool(empty_database: TestDatabase) -> Iterator[Pool]:
    """A database of its own: the checks are for the whole database."""
    migrate(empty_database.owner_url, FakeClock(EPOCH))
    pool = make_pool(empty_database.app_url, min_size=1, max_size=4)
    try:
        yield pool
    finally:
        pool.close()


def _church(pool: Pool, clock: FakeClock, vault: LocalKeyVault) -> TenantId:
    tenant = make_church(pool, clock).tenant_id
    with tenant_tx(pool, tenant) as conn:
        ensure_church_keys(conn, tenant, vault=vault, at=clock.now())
    return tenant


def _checks(pool: Pool) -> list[tuple[int, bytes]]:
    with service_tx(pool) as conn:
        rows = conn.execute("select kek_version, check_value from master_key_checks").fetchall()
    return [(v, bytes(c)) for v, c in rows]


def _wrapped(pool: Pool, tenant: TenantId) -> list[tuple[str, int, bytes]]:
    with tenant_tx(pool, tenant) as conn:
        return [(k.kek_id, k.kek_version, k.wrapped.blob) for k in list_keys(conn, tenant)]


def test_the_first_key_is_recorded_and_a_different_key_is_refused_later(
    pool: Pool, clock: FakeClock
) -> None:
    right = LocalKeyVault.from_spec(LocalKeyVault.generate_spec())
    assert check_master_keys(pool, right, [], at=clock.now()) == (1,)
    assert _checks(pool) == [(1, right.key_check(1))]
    assert check_master_keys(pool, right, [], at=clock.now()) == ()
    wrong = LocalKeyVault.from_spec(LocalKeyVault.generate_spec())
    with pytest.raises(WrongMasterKey, match="version 1 is not the key") as caught:
        check_master_keys(pool, wrong, [], at=clock.now())
    assert LocalKeyVault.generate_spec()[2:] not in str(caught.value)
    assert _checks(pool) == [(1, right.key_check(1))]


def test_a_database_from_before_the_checks_accepts_only_the_key_that_opens_its_churches(
    pool: Pool, clock: FakeClock
) -> None:
    """R4 finding 6: a wrong key used to be accepted, and ``rotate-key`` then wrapped the new
    seal key under it. Now nothing is recorded and nothing changes."""
    right = LocalKeyVault.from_spec(LocalKeyVault.generate_spec())
    tenant = _church(pool, clock, right)
    before = _wrapped(pool, tenant)
    wrong = LocalKeyVault.from_spec(LocalKeyVault.generate_spec())
    with pytest.raises(WrongMasterKey, match="does not open this database's keys"):
        check_master_keys(pool, wrong, [tenant], at=clock.now())
    assert _checks(pool) == []
    assert _wrapped(pool, tenant) == before
    assert check_master_keys(pool, right, [tenant], at=clock.now()) == (1,)


def test_church_keys_under_a_master_key_not_given_are_refused(pool: Pool, clock: FakeClock) -> None:
    """The old master key removed before every church was re-wrapped (``keys.md`` step 3)."""
    old = LocalKeyVault.from_spec(LocalKeyVault.generate_spec(1))
    tenant = _church(pool, clock, old)
    only_new = LocalKeyVault.from_spec(LocalKeyVault.generate_spec(2))
    with pytest.raises(WrongMasterKey, match="version 1, which GIVING_MASTER_KEYS does not"):
        check_master_keys(pool, only_new, [tenant], at=clock.now())
    assert _checks(pool) == []


def test_a_new_master_version_is_recorded_only_once_the_operator_confirms_it(
    pool: Pool, clock: FakeClock
) -> None:
    """CONFIRM N13: a new version that wraps nothing yet proves nothing by opening the
    churches' keys: it is refused until confirmed by hand (``confirm-master-key``)."""
    spec1 = LocalKeyVault.generate_spec(1)
    tenant = _church(pool, clock, LocalKeyVault.from_spec(spec1))
    check_master_keys(pool, LocalKeyVault.from_spec(spec1), [tenant], at=clock.now())
    both = LocalKeyVault.from_spec(f"{LocalKeyVault.generate_spec(2)},{spec1}")
    with pytest.raises(WrongMasterKey, match="confirm-master-key 2"):
        check_master_keys(pool, both, [tenant], at=clock.now())
    assert [v for v, _ in _checks(pool)] == [1]
    assert check_master_keys(pool, both, [tenant], at=clock.now(), confirmed=frozenset({2})) == (2,)
    assert [v for v, _ in _checks(pool)] == [1, 2]
    assert check_master_keys(pool, both, [tenant], at=clock.now()) == ()  # known from now on


def test_two_programs_recording_different_new_keys_at_once_the_second_is_refused(
    pool: Pool, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    mine = LocalKeyVault.from_spec(LocalKeyVault.generate_spec())
    theirs = LocalKeyVault.from_spec(LocalKeyVault.generate_spec())
    real = keycheck._stored
    reads = iter([{}])

    def stored(p: Pool) -> dict[int, bytes]:
        first = next(reads, None)
        if first is not None:  # our first read saw nothing; then the other program wrote
            check_master_keys(p, theirs, [], at=clock.now())
            return first
        return real(p)

    monkeypatch.setattr(keycheck, "_stored", stored)
    with pytest.raises(WrongMasterKey, match="just recorded with another key"):
        check_master_keys(pool, mine, [], at=clock.now())


def test_the_check_table_is_service_scope_and_never_changes(pool: Pool, clock: FakeClock) -> None:
    vault = LocalKeyVault.from_spec(LocalKeyVault.generate_spec())
    tenant = _church(pool, clock, vault)
    check_master_keys(pool, vault, [tenant], at=clock.now())
    with tenant_tx(pool, tenant) as conn:
        assert conn.execute("select count(*) from master_key_checks").fetchone() == (0,)
    for statement in (
        "update master_key_checks set check_value = check_value",
        "delete from master_key_checks",
    ):
        with pytest.raises(errors.InsufficientPrivilege), service_tx(pool) as conn:
            conn.execute(statement)


def test_keys_wrapped_before_fix_b_open_and_rewrap_moves_them_to_the_derived_key(
    pool: Pool, clock: FakeClock
) -> None:
    """The migration path of fix B item 4: a church whose data keys were wrapped under the
    master key itself (``kek_id`` ``local``) still seals and opens; ``rewrap_church_keys``
    (``rewrap-keys``) re-wraps them as ``local-v2``; everything sealed still opens."""
    master = bytes(range(1, 33))
    vault = LocalKeyVault({1: master})
    tenant = _church(pool, clock, vault)
    with tenant_tx(pool, tenant) as conn:
        sealed = seal(b"Test Giver 001", tenant_id=tenant, purpose=SealPurpose.GIVER_IDENTITY,
                      vault=vault, conn=conn, bind=ROW)  # fmt: skip
        for info in list_keys(conn, tenant):
            raw = load_key(conn, tenant, info.kind, info.version, vault=vault)
            nonce = bytes(12)
            aad = f"giving-wrap-v1|{LEGACY_KEK_ID}|1|{tenant}".encode()
            conn.execute(
                "update tenant_keys set wrapped_key = %s, kek_id = %s"
                " where tenant_id = %s and kind = %s and version = %s",
                (nonce + AESGCM(master).encrypt(nonce, raw, aad), LEGACY_KEK_ID, tenant,
                 info.kind.value, info.version),
            )  # fmt: skip
    assert {kek for kek, _, _ in _wrapped(pool, tenant)} == {LEGACY_KEK_ID}
    assert check_master_keys(pool, vault, [tenant], at=clock.now()) == (1,)
    with tenant_tx(pool, tenant) as conn:
        assert load_key(conn, tenant, DataKeyKind.SEAL, 1, vault=vault)
        assert rewrap_church_keys(conn, tenant, vault=vault, at=clock.now()) == 2
        assert rewrap_church_keys(conn, tenant, vault=vault, at=clock.now()) == 0
        opened = open_sealed(sealed, tenant_id=tenant, purpose=SealPurpose.GIVER_IDENTITY,
                             vault=vault, conn=conn, bind=ROW)  # fmt: skip
    assert opened == b"Test Giver 001"
    assert {kek for kek, _, _ in _wrapped(pool, tenant)} == {LOCAL_KEK_ID}
