# SPDX-License-Identifier: AGPL-3.0-or-later
"""``vault.integrity.row_mac`` (fix-integrity item 1): one MAC per row, bound to its purpose,
its church, its table, its row's key and every field, under a key per church and purpose;
and the canonical encoding it is computed over."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from giving.contracts.vault import encode_fields
from giving.core.clock import FakeClock
from giving.core.errors import InvalidInput
from giving.db.pool import Pool
from giving.db.tx import tenant_tx
from giving.vault import LocalKeyVault
from giving.vault.integrity import RowPurpose, row_mac, row_mac_checks
from tests.fixtures.factories import make_church

pytestmark = pytest.mark.db

VAULT = LocalKeyVault.from_spec(LocalKeyVault.generate_spec())
WHEN = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
ROW = uuid.UUID("11111111-1111-4111-8111-111111111111")


def test_the_encoding_tells_every_list_of_fields_apart() -> None:
    assert encode_fields("a|b") != encode_fields("a", "b")
    assert encode_fields("1") != encode_fields(1) != encode_fields(True)
    assert encode_fields(None) != encode_fields("")
    assert encode_fields(b"x") != encode_fields("x")
    assert encode_fields(ROW) != encode_fields(str(ROW))
    assert encode_fields(WHEN) == encode_fields(WHEN.astimezone(UTC) + timedelta(0))
    with pytest.raises(InvalidInput):
        encode_fields(datetime(2026, 12, 1))  # noqa: DTZ001 - the point: no zone is refused
    with pytest.raises(InvalidInput):
        encode_fields(1.5)


def test_a_row_mac_checks_only_for_exactly_what_it_was_made_for(
    app_pool: Pool, clock: FakeClock
) -> None:
    a, b = make_church(app_pool, clock).tenant_id, make_church(app_pool, clock).tenant_id
    with tenant_tx(app_pool, a) as conn:
        mac = row_mac(conn, a, RowPurpose.SESSION, "sessions", ROW, "x", WHEN, vault=VAULT,
                      at=WHEN)  # fmt: skip
        assert len(mac) == 37
        assert mac[0] == 2

        def ok(*args: object, stored: bytes = mac, tenant: object = a) -> bool:
            purpose, table, row, *fields = args
            return row_mac_checks(conn, tenant, purpose, table, row, *fields, stored=stored,  # type: ignore[arg-type]
                                  vault=VAULT)  # fmt: skip

        assert ok(RowPurpose.SESSION, "sessions", ROW, "x", WHEN)
        assert not ok(RowPurpose.LOGIN_TOKEN, "sessions", ROW, "x", WHEN)  # another purpose
        assert not ok(RowPurpose.SESSION, "login_tokens", ROW, "x", WHEN)  # another table
        assert not ok(RowPurpose.SESSION, "sessions", uuid.uuid4(), "x", WHEN)  # another row
        assert not ok(RowPurpose.SESSION, "sessions", ROW, "y", WHEN)  # another field
        assert not ok(RowPurpose.SESSION, "sessions", ROW, "x", WHEN + timedelta(microseconds=1))
        assert not ok(RowPurpose.SESSION, "sessions", ROW, "x")  # a field left out
        assert not ok(RowPurpose.SESSION, "sessions", ROW, "x", WHEN, stored=None)  # type: ignore[arg-type]
        assert not ok(RowPurpose.SESSION, "sessions", ROW, "x", WHEN, stored=mac[:36])
        assert not ok(RowPurpose.SESSION, "sessions", ROW, "x", WHEN, stored=b"\x01" + mac[1:])
        unknown = mac[:1] + (99).to_bytes(4, "big") + mac[5:]  # a key version never made
        assert not ok(RowPurpose.SESSION, "sessions", ROW, "x", WHEN, stored=unknown)
        tampered = mac[:-1] + bytes([mac[-1] ^ 1])
        assert not ok(RowPurpose.SESSION, "sessions", ROW, "x", WHEN, stored=tampered)
    with tenant_tx(app_pool, b) as conn:
        assert not row_mac_checks(conn, b, RowPurpose.SESSION, "sessions", ROW, "x", WHEN,
                                  stored=mac, vault=VAULT)  # fmt: skip


def test_a_key_put_in_the_database_by_someone_else_checks_nothing(
    app_pool: Pool, clock: FakeClock
) -> None:
    """A key version written straight into ``tenant_keys`` (the program's login may insert
    one) cannot be opened, so a MAC naming it never checks; nothing is made under it."""
    tenant = make_church(app_pool, clock).tenant_id
    with tenant_tx(app_pool, tenant) as conn:
        mac = row_mac(conn, tenant, RowPurpose.USER, "users", ROW, "active", vault=VAULT, at=WHEN)
        conn.execute(
            "insert into tenant_keys (tenant_id, kind, version, kek_id, kek_version, wrapped_key,"
            " created_at) values (%s, 'audit', 2, 'local-v2', 1, %s, %s)",
            (tenant, bytes(60), WHEN),
        )
        forged = mac[:1] + (2).to_bytes(4, "big") + mac[5:]
        assert not row_mac_checks(conn, tenant, RowPurpose.USER, "users", ROW, "active",
                                  stored=forged, vault=VAULT)  # fmt: skip
