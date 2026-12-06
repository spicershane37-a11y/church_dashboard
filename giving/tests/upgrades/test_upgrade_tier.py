# SPDX-License-Identifier: AGPL-3.0-or-later
"""The upgrade tier (``fix-integrity-2.md`` item 1): a database built at an earlier migration
level, a church in use written there as the program of that level wrote it
(``tests.upgrades.seed``), then, as an operator upgrades, the later migrations (some of them
first as far as an older release went) and ``giving upgrade-integrity``. Every starting level
must end in the same state, and the program must then work: the officer signs in (the old
session ends), the account in use before stays in use and a gift is taken on it, the church
counts as having had an account, the record verifies, the daily check finds nothing.

No real install exists yet: this is about every future upgrade (migration 0014's header).
"""

from __future__ import annotations

import io
import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest

from giving.contracts.vault import Sealed, SealPurpose, place
from giving.core.clock import FakeClock
from giving.core.errors import MigrationError
from giving.core.ids import FundId, ProviderAccountId, UserId
from giving.db import tenant_tx
from giving.db.pool import make_pool
from giving.integrity.sweep import sweep
from giving.ops.cli import main
from giving.providers.activation import activation_confirmed
from giving.vault import LocalKeyVault, open_sealed
from tests.conftest import TestDatabase, relax_audit_clock
from tests.fixtures.factories import (
    CREATE_TENANT,
    SAFE_CAPABILITIES,
    create_tenant_args,
    fake_sealed,
    next_church_number,
)
from tests.fixtures.real_stack import ReadyChurch, RealStack, build_real_stack
from tests.ops.conftest import as_url
from tests.upgrades.seed import HEAD, Seeded, migrate_to, seed_church
from tests.web.support import Site, app_for, browser

pytestmark = pytest.mark.db

NOW = datetime.now(UTC).replace(microsecond=0)
"""The older program ran in the past, by the server's real clock (its migrations had no
test clock); the upgrade runs now, and the program after it a day later."""
BUILT, SEEDED, OLDER, UPGRADED = (NOW - timedelta(days=30), NOW - timedelta(days=20),
                                  NOW - timedelta(days=10), NOW + timedelta(minutes=1))  # fmt: skip

# (level the church was written at, level an older release had upgraded it to before now)
PATHS = [
    (2, 2),
    (2, 12),
    (8, 8),
    (8, 12),
    (8, 13),
    (11, 11),
    (11, 12),
    (11, 13),
    (12, 12),
    (12, 13),
]


@dataclass
class Upgraded:
    db: TestDatabase
    spec: str
    stack: RealStack
    seeded: Seeded
    site: Site

    def env(self) -> dict[str, str]:
        return {
            "GIVING_ENVIRONMENT": "test",
            "GIVING_DATABASE_URL": as_url(self.db.app_url),
            "GIVING_OWNER_DATABASE_URL": as_url(self.db.owner_url),
            "GIVING_MASTER_KEYS": self.spec,
            "GIVING_PUBLIC_BASE_URL": "https://giving.example.test",
        }

    def cli(self, *argv: str) -> tuple[int, str]:
        out = io.StringIO()
        code = main(list(argv), env=self.env(), out=out, clock=self.stack.clock)
        return code, out.getvalue()

    def rows(self, sql: str, *args: object) -> list[tuple[Any, ...]]:
        with tenant_tx(self.stack.pool, self.seeded.tenant_id) as conn:
            return conn.execute(sql, args).fetchall()


def _upgrade(db: TestDatabase, written_at: int, older: int) -> Iterator[Upgraded]:
    migrate_to(db.owner_url, written_at, BUILT)
    spec = LocalKeyVault.generate_spec()
    vault = LocalKeyVault.from_spec(spec)
    seeded = seed_church(db.app_url, vault, level=written_at, at=SEEDED)
    if older > written_at:
        migrate_to(db.owner_url, older, OLDER)  # as an older release upgraded it
    migrate_to(db.owner_url, HEAD, UPGRADED)
    relax_audit_clock(db.admin_url)
    pool = make_pool(db.app_url, min_size=1, max_size=8)
    try:
        stack = build_real_stack(pool, FakeClock(NOW + timedelta(days=1)), vault=vault)
        church = ReadyChurch(
            tenant_id=seeded.tenant_id, slug=seeded.slug,
            account_id=ProviderAccountId(seeded.account_id), officer=UserId(seeded.officer),
        )  # fmt: skip
        app = app_for(stack)
        site = Site(stack=stack, church=church, fund_id=FundId(seeded.fund_id), app=app,
                    client=browser(app))  # fmt: skip
        yield Upgraded(db=db, spec=spec, stack=stack, seeded=seeded, site=site)
    finally:
        pool.close()


@pytest.fixture(params=PATHS, ids=[f"written-at-{a}-older-{b}" for a, b in PATHS])
def upgraded(request: pytest.FixtureRequest, empty_database: TestDatabase) -> Iterator[Upgraded]:
    yield from _upgrade(empty_database, *request.param)


def _state(up: Upgraded) -> dict[str, object]:
    """The rows the migrations derive for the church, with the church's own ids replaced by
    names, so that every starting level can be compared with one expected state."""
    s = up.seeded
    names = {s.account_id: "account", s.tenant_id: "church"}
    return {
        "accounts in use before 0012": [
            (names[a], ref == s.account_ref)
            for a, ref in up.rows("select account_id, account_ref from accounts_before_0012")
        ],
        "account activated": up.rows(
            "select status, activated_at is not null from provider_accounts"
        ),
        "record needs MACs from": [
            (names[t], seq - s.entries)
            for t, seq in up.rows("select tenant_id, from_seq from audit_rules_from")
        ],
        "every entry needs a MAC from": [
            (names[t], seq - s.entries)
            for t, seq in up.rows("select tenant_id, from_seq from audit_all_macs_from")
        ],
        "values sealed before 0013": up.rows(
            "select tbl, col, count(*) from sealed_before_0013 group by tbl, col order by tbl, col"
        ),
    }


EXPECTED = {
    # What 0009, 0012 and 0013 meant (each as of when it ran), whatever the starting level.
    "accounts in use before 0012": [("account", True)],
    "account activated": [("active", True)],
    "record needs MACs from": [("church", 1)],
    "every entry needs a MAC from": [("church", 1)],
    "values sealed before 0013": [
        ("givers", "identity_sealed", 1),
        ("provider_accounts", "key_sealed", 1),
        ("provider_accounts", "webhook_secret_sealed", 1),
        ("users", "identity_sealed", 1),
        ("users", "totp_secret_sealed", 1),
    ],
}


AFTER_0012 = {
    # A church made after 0012 is like a church of a fresh install: its account is confirmed
    # by the activation its program wrote, and every entry of its record is under the rules.
    **EXPECTED,
    "accounts in use before 0012": [],
    "record needs MACs from": [],
}


def test_every_earlier_level_ends_in_the_same_state_and_the_program_works(
    upgraded: Upgraded, request: pytest.FixtureRequest
) -> None:
    up, s = upgraded, upgraded.seeded
    written_at = request.node.callspec.params["upgraded"][0]
    assert _state(up) == (AFTER_0012 if written_at >= 12 else EXPECTED)
    code, said = up.cli("upgrade-integrity", s.slug)
    assert (code, "REFUSED" in said) == (0, False), said
    # The record verifies, older entries without a MAC included.
    code, said = up.cli("verify-audit", s.slug)
    assert code == 0, said
    assert f"{s.slug}: ok" in said
    # The daily check finds nothing wrong.
    with tenant_tx(up.stack.pool, s.tenant_id) as conn:
        failing: list[str] = []
        sweep(conn, s.tenant_id, vault=up.stack.vault, report=lambda c, b: failing.append(b.ref))
        assert failing == []
        # The account in use before stays in use.
        assert activation_confirmed(conn, s.tenant_id, ProviderAccountId(s.account_id),
                                    vault=up.stack.vault)  # fmt: skip
        # The session of before ends (it has no MAC); people sign in again.
        assert up.stack.auth.principal_for(conn, s.tenant_id, s.session_token,
                                           at=up.stack.clock.now()) is None  # fmt: skip
        # The giver of before is still theirs (sealed again, bound to its row).
        ((identity,),) = conn.execute(
            "select identity_sealed from givers where id = %s", (s.giver_id,)
        ).fetchall()
        sealed = Sealed.decode(bytes(identity))
        assert sealed.bound
        assert b"Test Giver" in open_sealed(
            sealed, tenant_id=s.tenant_id, purpose=SealPurpose.GIVER_IDENTITY,
            vault=up.stack.vault, conn=conn, bind=place(SealPurpose.GIVER_IDENTITY, s.giver_id),
        )  # fmt: skip
    # The officer signs in, with the authenticator of before.
    up.site.sign_in_officer()
    assert up.site.client.get(f"{up.site.base}/church").status_code == 200
    # A gift is taken on the account of before.
    gift = up.site.paid_gift(7)
    assert up.rows("select status, provider_account_id from gifts where id = %s", gift) == [
        ("succeeded", s.account_id)
    ]
    # The church has had an account: a new one never becomes active at once.
    refused = pytest.raises(psycopg.errors.InsufficientPrivilege, match="has had an account")
    with refused, tenant_tx(up.stack.pool, s.tenant_id) as conn:
        now = up.stack.clock.now()
        ((other,),) = conn.execute(
            "insert into provider_accounts (tenant_id, processor, mode, key_sealed,"
            " webhook_secret_sealed, capabilities, capabilities_probed_at, status,"
            " created_at, updated_at) values (%s, 'fake', 'test', %s, %s, %s, %s,"
            " 'pending', %s, %s) returning id",
            (s.tenant_id, fake_sealed(), fake_sealed(),
             json.dumps(SAFE_CAPABILITIES.to_json()), now, now, now),
        ).fetchall()  # fmt: skip
        conn.execute(
            "select church_change_propose('processor_account', 'first', %s, 'user', %s,"
            " %s, null, %s)",
            (s.officer, str(s.officer), other, now),
        )
    code, said = up.cli("verify-audit", s.slug)
    assert code == 0, said


def test_an_install_made_at_0001_alone_is_refused_and_left_as_it_was(
    empty_database: TestDatabase,
) -> None:
    """Migration 0002 cannot run on a database that holds a record entry (migration 0014's
    header): it stops, rolled back, and the database stays at 0001."""
    migrate_to(empty_database.owner_url, 1, BUILT)
    with psycopg.Connection.connect(empty_database.app_url) as conn, conn.transaction():
        conn.execute("select set_config('app.scope', 'service', true)")
        ((tid,),) = conn.execute(
            CREATE_TENANT, create_tenant_args(next_church_number(), "test-church-000001",
                                              "America/New_York", SEEDED),
        ).fetchall()  # fmt: skip
    with psycopg.Connection.connect(empty_database.owner_url) as owner, owner.transaction():
        owner.execute("select set_config('app.tenant_id', %s, true)", (str(tid),))
        owner.execute(
            "insert into audit_log (tenant_id, occurred_at, actor_kind, actor_id, action,"
            " subject_kind, subject_id, data) values (%s, %s, 'operator', 'operator',"
            " 'church.created', 'church', %s, '{}')",
            (tid, SEEDED, str(tid)),
        )
    with pytest.raises(MigrationError, match="0002_after_review failed"):
        migrate_to(empty_database.owner_url, HEAD, UPGRADED)
    with psycopg.Connection.connect(empty_database.owner_url) as owner:
        assert owner.execute("select max(version) from schema_migrations").fetchall() == [(1,)]
