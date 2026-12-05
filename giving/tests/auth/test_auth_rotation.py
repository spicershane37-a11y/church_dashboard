# SPDX-License-Identifier: AGPL-3.0-or-later
"""P09's re-indexer and re-sealers (decision 24; review auth H1), run by P02's real rotation:
a church with users can rotate its index key and retire an old seal key, and everyone still
signs in afterwards."""

from __future__ import annotations

import threading
from datetime import timedelta

import pytest

from giving.auth import repo
from giving.auth.rotation import UserColumnResealer, UserEmailReindexer, email_of
from giving.auth.service import _index_and_version
from giving.contracts.states import SubjectKind
from giving.contracts.vault import IndexPurpose, KeyVault, Sealed, SealPurpose
from giving.core.errors import Conflict, InvalidInput
from giving.core.ids import TenantId
from giving.db.pool import Conn
from giving.db.tx import tenant_tx
from giving.givers.rotation import GIVER_REINDEXERS, GIVER_RESEALERS
from giving.vault import reseal_all, rotate_index_key, rotate_seal_key, rotation_status
from giving.vault.keys import lock_church_keys
from tests.auth.conftest import Kit
from tests.auth.test_auth_links import wait_until_blocked
from tests.fixtures.factories import Church, fake_sealed


def _versions(kit: Kit, church: Church, table: str, column: str) -> dict[int, int]:
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        for status in rotation_status(conn, church.tenant_id):
            if (status.table, status.column) == (table, column):
                return status.by_version
    raise AssertionError("no such column")


def test_a_church_with_users_rotates_its_index_key_and_everyone_still_signs_in(
    kit: Kit,
) -> None:
    church = kit.church()
    officer = kit.signed_in_user(church)
    invited_id, invited_email = kit.invite(church)
    _, giver = kit.add_giver(church)
    kit.ask(church, giver, SubjectKind.GIVER)  # queued under the old key
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        version = rotate_index_key(
            conn,
            church.tenant_id,
            vault=kit.vault,
            reindexers=[*GIVER_REINDEXERS, *kit.auth.reindexers()],
            at=kit.now(),
        )
    assert version == 2
    assert _versions(kit, church, "users", "email_bidx_key_version") == {2: 2}
    assert _versions(kit, church, "sign_in_requests", "email_bidx_key_version") == {}
    assert [r.name for r in kit.auth.reindexers()] == [
        "users.email_bidx",
        "sign_in_requests.email_bidx",
    ]

    kit.clock.advance(timedelta(seconds=30))
    pending = kit.user_link_session(church, officer.email)
    assert kit.confirm(church, pending.token, kit.code(officer.secret)) is not None
    kit.request_user_link(church, invited_email)
    assert kit.sent[-1].address == invited_email
    kit.request_giver_link(church, giver)
    assert kit.sent[-1].address == giver
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        found = repo.user_by_id(conn, church.tenant_id, invited_id)
    assert found is not None
    # What is stored from now on names the new key's version (review auth M5).
    _, later = kit.invite(church)
    kit.ask(church, later, SubjectKind.USER)
    assert _versions(kit, church, "users", "email_bidx_key_version") == {2: 3}
    assert _versions(kit, church, "sign_in_requests", "email_bidx_key_version") == {2: 4}
    kit.process(church)
    assert kit.sent[-1].address == later


@pytest.mark.parametrize("call", ["invite", "request"])
def test_storing_an_index_waits_for_a_key_rotation_in_progress(kit: Kit, call: str) -> None:
    """Review auth M5: ``invite_user`` and ``request_link`` hold the church's key lock in
    shared mode, so an index is never stored under a key a rotation is retiring."""
    church = kit.church()
    done: list[bool] = []

    def other() -> None:
        if call == "invite":
            kit.invite(church)
        else:
            kit.ask(church, "giver9800@example.test", SubjectKind.GIVER)
        done.append(True)

    with tenant_tx(kit.pool, church.tenant_id) as conn:
        lock_church_keys(conn, church.tenant_id)
        thread = threading.Thread(target=other)
        thread.start()
        wait_until_blocked(kit)
        assert done == []
    thread.join(timeout=10)
    assert done == [True]


def test_without_p09s_reindexers_the_rotation_is_refused(kit: Kit) -> None:
    """What review auth H1 saw: P02 refuses to leave users unfindable."""
    church = kit.church()
    kit.invite(church)
    with tenant_tx(kit.pool, church.tenant_id) as conn, pytest.raises(Conflict):
        rotate_index_key(
            conn, church.tenant_id, vault=kit.vault, reindexers=GIVER_REINDEXERS, at=kit.now()
        )


def test_a_new_seal_key_reaches_every_users_sealed_column(kit: Kit) -> None:
    church = kit.church()
    officer = kit.signed_in_user(church)
    kit.invite(church)
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        assert rotate_seal_key(conn, church.tenant_id, vault=kit.vault, at=kit.now()) == 2
    reseal_all(
        kit.pool,
        church.tenant_id,
        vault=kit.vault,
        resealers=[*GIVER_RESEALERS, *kit.auth.resealers()],
        limit=1,
    )
    assert _versions(kit, church, "users", "identity_sealed") == {2: 2}
    assert _versions(kit, church, "users", "totp_secret_sealed") == {2: 1}
    assert [r.name for r in kit.auth.resealers()] == [
        "users.identity_sealed",
        "users.totp_secret_sealed",
    ]
    # The re-sealed secret and address still work.
    kit.clock.advance(timedelta(seconds=30))
    pending = kit.user_link_session(church, officer.email)
    assert kit.sent[-1].address == officer.email
    assert kit.confirm(church, pending.token, kit.code(officer.secret)) is not None


def test_a_value_that_does_not_open_is_skipped_and_the_rest_resealed(kit: Kit) -> None:
    church = kit.church()
    user_id, _ = kit.invite(church)
    kit.invite(church)
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        conn.execute(
            "insert into users (tenant_id, email_bidx, email_bidx_key_version, identity_sealed,"
            " status, created_at, updated_at) values (%s, %s, 1, %s, 'invited', %s, %s)",
            (church.tenant_id, bytes(32), fake_sealed(), kit.now(), kit.now()),
        )
        rotate_seal_key(conn, church.tenant_id, vault=kit.vault, at=kit.now())
    resealer = kit.auth.resealers()[0]
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        # One value per batch of one, whatever order the bad value comes in; then nothing.
        for expected in (1, 1, 0):
            done = resealer.reseal_batch(
                conn, church.tenant_id, vault=kit.vault, version=2, limit=1
            )
            assert done == expected
    assert _versions(kit, church, "users", "identity_sealed") == {1: 1, 2: 2}
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        assert repo.user_by_id(conn, church.tenant_id, user_id) is not None


def test_a_reseal_never_overwrites_a_value_changed_since_it_was_read(kit: Kit) -> None:
    church = kit.church()
    user_id, _ = kit.invite(church)
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        row = conn.execute("select identity_sealed from users").fetchone()
        assert row is not None
        current = bytes(row[0])
        assert not repo.replace_sealed(
            conn, church.tenant_id, "identity_sealed", user_id, b"stale", b"new"
        )
        assert repo.replace_sealed(
            conn, church.tenant_id, "identity_sealed", user_id, current, current
        )
        assert not repo.replace_email_index(
            conn, church.tenant_id, user_id, old=b"stale", new=bytes(32), version=1
        )


def test_only_users_sealed_columns_can_be_named() -> None:
    with pytest.raises(InvalidInput):
        UserColumnResealer(
            "status",
            SealPurpose.USER_IDENTITY,
            seal=_unused,
            open_sealed=_unused,  # type: ignore[arg-type]
        )
    with pytest.raises(InvalidInput):
        repo._sealed_column("status")


def _unused(*args: object, **kwargs: object) -> object:
    raise AssertionError


def test_the_reindexer_refuses_an_index_made_under_another_version(kit: Kit) -> None:
    church = kit.church()
    kit.invite(church)

    def wrong_version(
        value: str, *, tenant_id: TenantId, purpose: IndexPurpose, vault: KeyVault, conn: Conn
    ) -> tuple[bytes, int]:
        return bytes(32), 1

    reindexer = UserEmailReindexer(open_sealed=kit.auth._open, blind_index_versioned=wrong_version)
    with tenant_tx(kit.pool, church.tenant_id) as conn, pytest.raises(Conflict):
        reindexer.reindex(conn, church.tenant_id, vault=kit.vault, version=2)


def test_a_value_changed_while_it_was_being_resealed_is_left_alone(kit: Kit) -> None:
    """The re-sealer is compare and swap (contracts.vault.Resealer): here a writer changes
    the value between the read and the write, and the writer's value stays."""
    church = kit.church()
    user_id, _ = kit.invite(church)
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        rotate_seal_key(conn, church.tenant_id, vault=kit.vault, at=kit.now())
    real_seal = kit.auth._seal
    written = fake_sealed()

    def seal_while_someone_writes(plaintext: bytes, **kw: object) -> Sealed:
        conn = kw["conn"]
        conn.execute(  # type: ignore[attr-defined]
            "update users set identity_sealed = %s where id = %s", (written, user_id)
        )
        return real_seal(plaintext, **kw)  # type: ignore[arg-type]

    resealer = UserColumnResealer(
        "identity_sealed",
        SealPurpose.USER_IDENTITY,
        seal=seal_while_someone_writes,  # type: ignore[arg-type]
        open_sealed=kit.auth._open,
    )
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        assert (
            resealer.reseal_batch(conn, church.tenant_id, vault=kit.vault, version=2, limit=5) == 0
        )
        row = conn.execute("select identity_sealed from users where id = %s", (user_id,))
        assert row.fetchone() == (written,)


def test_an_index_changed_while_it_was_being_recomputed_is_left_alone(kit: Kit) -> None:
    church = kit.church()
    user_id, _ = kit.invite(church)
    changed = b"\x01" * 32

    def index_while_someone_writes(
        value: str, *, tenant_id: TenantId, purpose: IndexPurpose, vault: KeyVault, conn: Conn
    ) -> tuple[bytes, int]:
        conn.execute("update users set email_bidx = %s where id = %s", (changed, user_id))
        return bytes(32), 2

    reindexer = UserEmailReindexer(
        open_sealed=kit.auth._open, blind_index_versioned=index_while_someone_writes
    )
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        assert reindexer.reindex(conn, church.tenant_id, vault=kit.vault, version=2) == 0
        row = conn.execute("select email_bidx, email_bidx_key_version from users")
        assert row.fetchone() == (changed, 1)


@pytest.mark.parametrize("identity", [b"not json", b"[1]", b'{"name":"x"}', b'{"email":""}'])
def test_an_identity_without_an_address_is_refused(identity: bytes) -> None:
    with pytest.raises(InvalidInput):
        email_of(identity)


def test_an_identity_gives_its_address() -> None:
    assert email_of(b'{"name":"Test Officer 500","email":"officer500@example.test"}') == (
        "officer500@example.test"
    )


def test_p02s_versioned_index_is_taken_in_either_order() -> None:
    """P02's ``blind_index_versioned`` returns ``(version, index)``, the contract says
    ``(index, version)`` (hand-back, shared problems): both are read correctly."""
    assert _index_and_version(b"x" * 32, 3) == (b"x" * 32, 3)
    assert _index_and_version(3, b"x" * 32) == (b"x" * 32, 3)
    with pytest.raises(InvalidInput):
        _index_and_version("x", "y")
