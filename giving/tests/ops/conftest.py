# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fixtures for the operations tests: a database of their own (the jobs visit **every**
church, so they must not meet the session database's churches), the services built by
``ops.compose.build_services`` on ``FakeProvider``, and the environment the command line
reads."""

from __future__ import annotations

import io
from collections.abc import Iterator
from dataclasses import dataclass
from urllib.parse import quote

import pytest
from psycopg.conninfo import conninfo_to_dict

from giving.core.clock import FakeClock
from giving.db.migrate import migrate
from giving.db.pool import make_pool
from giving.ops.compose import Services, build_services
from giving.providers.factory import FakeProviderRegistry
from giving.vault import LocalKeyVault
from tests.conftest import EPOCH, TestDatabase, relax_audit_clock
from tests.fixtures.real_stack import BASE_URL

pytestmark = pytest.mark.db


@dataclass
class Ops:
    """The services under test, the fake processor, the console's buffer and the database."""

    services: Services
    fakes: FakeProviderRegistry
    sent: io.StringIO
    db: TestDatabase
    spec: str

    @property
    def clock(self) -> FakeClock:
        clock = self.services.clock
        assert isinstance(clock, FakeClock)
        return clock

    def env(self, **more: str) -> dict[str, str]:
        """The environment the command line would read for this database."""
        return {
            "GIVING_ENVIRONMENT": "test",
            "GIVING_DATABASE_URL": as_url(self.db.app_url),
            "GIVING_OWNER_DATABASE_URL": as_url(self.db.owner_url),
            "GIVING_MASTER_KEYS": self.spec,
            "GIVING_PUBLIC_BASE_URL": BASE_URL,
            **more,
        }


def as_url(conninfo: str) -> str:
    """A ``key=value`` connection string as the ``postgresql://`` URL the settings take."""
    parts = conninfo_to_dict(conninfo)
    user, password = quote(str(parts["user"])), quote(str(parts["password"]))
    return f"postgresql://{user}:{password}@{parts['host']}:{parts['port']}/{parts['dbname']}"


@pytest.fixture
def ops(empty_database: TestDatabase) -> Iterator[Ops]:
    migrate(empty_database.owner_url, FakeClock(EPOCH))
    relax_audit_clock(empty_database.admin_url)
    clock = FakeClock(EPOCH)
    pool = make_pool(empty_database.app_url, min_size=1, max_size=8)
    spec = LocalKeyVault.generate_spec()
    fakes = FakeProviderRegistry(clock)
    sent = io.StringIO()
    services = build_services(
        pool=pool,
        clock=clock,
        vault=LocalKeyVault.from_spec(spec),
        public_base_url=BASE_URL,
        mail_stream=sent,
        fakes=fakes,
    )
    try:
        yield Ops(services=services, fakes=fakes, sent=sent, db=empty_database, spec=spec)
    finally:
        pool.close()
