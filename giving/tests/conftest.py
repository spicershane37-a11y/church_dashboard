# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shared test set-up: Hypothesis profiles and the PostgreSQL test database.

PostgreSQL: if ``GIVING_TEST_DATABASE_URL`` is set (a superuser URL, as in the GitHub
workflow), the tests use that server. Otherwise they start a throwaway local cluster with
``scripts/dev-postgres.sh`` and remove it at the end. Either way they create the two roles,
a fresh database for the session, apply the migrations, and drop the database afterwards.

If no PostgreSQL can be found the database tests **fail**; they are never skipped, because
a skipped separation test is a separation check switched off (BUILD.md 2.1 rule 6).
"""

from __future__ import annotations

import os
import secrets
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from hypothesis import HealthCheck, settings
from psycopg.conninfo import make_conninfo

from giving.core.clock import FakeClock
from giving.db.bootstrap import (
    APP_ROLE,
    OWNER_ROLE,
    create_database,
    drop_database,
    ensure_roles,
    harden_database,
)
from giving.db.migrate import migrate
from giving.db.pool import Conn, Pool, make_pool

GIVING_ROOT = Path(__file__).resolve().parents[1]

settings.register_profile("dev", max_examples=200)
settings.register_profile(
    "ci",
    max_examples=2000,
    derandomize=True,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "dev"))

EPOCH = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


@dataclass(frozen=True)
class TestDatabase:
    """The session's migrated database and the three logins to it."""

    __test__ = False  # not a test class, despite the name

    name: str
    admin_url: str
    owner_url: str
    app_url: str


def _start_local_cluster(state_file: Path) -> str:
    env = {**os.environ, "GIVING_PG_STATE_FILE": str(state_file)}
    result = subprocess.run(
        [str(GIVING_ROOT / "scripts" / "dev-postgres.sh"), "start"],
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip().split("=", 1)[1]


@pytest.fixture(scope="session")
def admin_url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """A superuser URL for a PostgreSQL 16 server used only by tests."""
    given = os.environ.get("GIVING_TEST_DATABASE_URL")
    if given:
        yield given
        return
    state_file = tmp_path_factory.mktemp("pg") / "state"
    try:
        url = _start_local_cluster(state_file)
    except (OSError, subprocess.CalledProcessError) as exc:  # pragma: no cover - set-up only
        pytest.fail(
            "No PostgreSQL for the tests: set GIVING_TEST_DATABASE_URL or install PostgreSQL 16"
            f" (see docs/dev/setup.md). {exc}"
        )
    try:
        yield url
    finally:
        subprocess.run(
            [str(GIVING_ROOT / "scripts" / "dev-postgres.sh"), "stop"],
            env={**os.environ, "GIVING_PG_STATE_FILE": str(state_file)},
            check=False,
            capture_output=True,
        )


def admin_connect(admin_url: str) -> Conn:
    return psycopg.Connection.connect(admin_url, autocommit=True)


@pytest.fixture(scope="session")
def role_passwords(admin_url: str) -> tuple[str, str]:
    owner_password, app_password = secrets.token_hex(16), secrets.token_hex(16)
    with admin_connect(admin_url) as admin:
        ensure_roles(admin, owner_password=owner_password, app_password=app_password)
    return owner_password, app_password


def database_urls(admin_url: str, name: str, passwords: tuple[str, str]) -> TestDatabase:
    return TestDatabase(
        name=name,
        admin_url=make_conninfo(admin_url, dbname=name),
        owner_url=make_conninfo(admin_url, dbname=name, user=OWNER_ROLE, password=passwords[0]),
        app_url=make_conninfo(admin_url, dbname=name, user=APP_ROLE, password=passwords[1]),
    )


@pytest.fixture
def empty_database(admin_url: str, role_passwords: tuple[str, str]) -> Iterator[TestDatabase]:
    """A new, empty database owned by giving_owner, dropped after the test."""
    name = f"giving_test_{secrets.token_hex(6)}"
    with admin_connect(admin_url) as admin:
        create_database(admin, name)
    db = database_urls(admin_url, name, role_passwords)
    with admin_connect(db.admin_url) as admin:
        harden_database(admin)
    try:
        yield db
    finally:
        stop_test_clock(db.admin_url)
        with admin_connect(admin_url) as admin:
            drop_database(admin, name)


SESSION_DB: dict[str, str] = {}
"""The session database's owner URL, for the few set-ups that stand in for a step the
program's own login may no longer take alone (``tests.fixtures.factories.agreed_policy``)."""

FAKE_CLOCK_ALLOWANCE = "100 years"
"""Migration 0009 refuses an audit entry dated more than ``audit_future_allowance()`` (5
minutes) after the database's own clock. The tests' clocks are fake and run years ahead of
it, so a test database widens the allowance (as its owner may: the function is the
setting). ``strict_audit_clock`` puts the real one back for the tests of that rule."""


def relax_audit_clock(admin_url: str) -> None:
    """Widen the future allowance of one migrated test database (see above), and make its
    ``db_now()`` follow the tests' fake clocks (``use_test_clock``)."""
    with admin_connect(admin_url) as admin:
        set_audit_allowance(admin, FAKE_CLOCK_ALLOWANCE)
    use_test_clock(admin_url)


# --- The database's clock in tests (migration 0012, CONFIRM N11) ----------------------------
#
# Migration 0012 counts every wait on a sensitive change with the database's own clock,
# ``db_now()``, not with a time the program passes in. The tests' clocks are fake: a test
# database replaces ``db_now()`` (as its owner may, as for the allowance above) with one that
# reads ``test_support.clock``, and every ``FakeClock`` writes its time there whenever it is made or
# moved. With no fake time written (a test using the system clock), ``db_now()`` is the
# server's own clock, as in production.

_SYNCED: dict[str, Conn] = {}
"""Admin connections to every test database whose ``db_now()`` follows the fake clocks."""
_LAST_FAKE_TIME: list[datetime] = []


def use_test_clock(admin_url: str) -> None:
    """Make ``db_now()`` of one migrated test database follow the fake clocks."""
    if admin_url in _SYNCED:
        return
    conn = admin_connect(admin_url)
    conn.execute("create schema if not exists test_support")
    conn.execute(
        "create table if not exists test_support.clock"
        " (at timestamptz, shift interval not null default interval '0')"
    )
    conn.execute("delete from test_support.clock")
    conn.execute("insert into test_support.clock (at) values (null)")
    conn.execute("grant usage on schema test_support to public")
    conn.execute("grant select on test_support.clock to public")
    # A fixed time while a fake clock is in use; otherwise the database's own clock moved by
    # ``shift`` (the real-clock tier, ``tests.fixtures.real_clock``: both clocks tick on
    # their own, read at their own moments, as on a server).
    conn.execute(
        "create or replace function public.db_now() returns timestamptz"
        " language sql volatile as"
        " $$ select coalesce((select at from test_support.clock limit 1),"
        " clock_timestamp() + (select shift from test_support.clock limit 1)) $$"
    )
    _SYNCED[admin_url] = conn
    if _LAST_FAKE_TIME:
        conn.execute("update test_support.clock set at = %s", (_LAST_FAKE_TIME[-1],))


def stop_test_clock(admin_url: str) -> None:
    """Close the clock connection to a test database that is about to be dropped."""
    conn = _SYNCED.pop(admin_url, None)
    if conn is not None:
        conn.close()


def push_fake_time(instant: datetime | None) -> None:
    """Write ``instant`` as every synced test database's ``db_now()`` (``None``: the server's
    own clock again, unshifted)."""
    _LAST_FAKE_TIME[:] = [] if instant is None else [instant]
    for conn in _SYNCED.values():
        conn.execute("update test_support.clock set at = %s, shift = interval '0'", (instant,))


def push_shift(shift: timedelta) -> None:
    """The real-clock tier: every synced test database's ``db_now()`` is its own clock plus
    ``shift`` (no fixed time)."""
    _LAST_FAKE_TIME[:] = []
    for conn in _SYNCED.values():
        conn.execute("update test_support.clock set at = null, shift = %s", (shift,))


_fake_init, _fake_advance, _fake_set = FakeClock.__init__, FakeClock.advance, FakeClock.set


def _synced_init(self: FakeClock, start: datetime) -> None:
    _fake_init(self, start)
    push_fake_time(self.now())


def _synced_advance(self: FakeClock, delta: timedelta) -> datetime:
    moved = _fake_advance(self, delta)
    push_fake_time(moved)
    return moved


def _synced_set(self: FakeClock, instant: datetime) -> None:
    _fake_set(self, instant)
    push_fake_time(self.now())


FakeClock.__init__ = _synced_init  # type: ignore[method-assign]
FakeClock.advance = _synced_advance  # type: ignore[method-assign]
FakeClock.set = _synced_set  # type: ignore[method-assign]


@pytest.fixture(autouse=True)
def _server_clock_first() -> None:
    """Each test starts on the server's clock until it makes a fake one."""
    push_fake_time(None)


def set_audit_allowance(conn: Conn, allowance: str) -> None:
    conn.execute(
        "create or replace function audit_future_allowance() returns interval"
        f" language sql immutable parallel safe as $$ select interval '{allowance}' $$"
    )


@pytest.fixture
def strict_audit_clock(test_db: TestDatabase) -> Iterator[None]:
    """The production allowance (5 minutes) for one test, then the tests' own again."""
    with admin_connect(test_db.admin_url) as admin:
        set_audit_allowance(admin, "5 minutes")
    try:
        yield
    finally:
        relax_audit_clock(test_db.admin_url)


@pytest.fixture(scope="session")
def test_db(admin_url: str, role_passwords: tuple[str, str]) -> Iterator[TestDatabase]:
    """The session's database, with every migration applied."""
    name = f"giving_test_{secrets.token_hex(6)}"
    with admin_connect(admin_url) as admin:
        create_database(admin, name)
    db = database_urls(admin_url, name, role_passwords)
    with admin_connect(db.admin_url) as admin:
        harden_database(admin)
    try:
        migrate(db.owner_url, FakeClock(EPOCH))
        relax_audit_clock(db.admin_url)
        SESSION_DB["owner_url"] = db.owner_url
        yield db
    finally:
        stop_test_clock(db.admin_url)
        with admin_connect(admin_url) as admin:
            drop_database(admin, name)


@pytest.fixture(scope="session")
def app_pool(test_db: TestDatabase) -> Iterator[Pool]:
    """A pool logged in as giving_app, as the program uses."""
    pool = make_pool(test_db.app_url, min_size=1, max_size=4)
    try:
        yield pool
    finally:
        pool.close()


@pytest.fixture
def owner_conn(test_db: TestDatabase) -> Iterator[Conn]:
    """A giving_owner connection, for proving that triggers hold even for the owner."""
    with psycopg.Connection.connect(test_db.owner_url, autocommit=True) as conn:
        yield conn


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(EPOCH)


@pytest.fixture
def real_stack(app_pool: Pool, clock: FakeClock) -> object:
    """Every package's real implementation wired on FakeProvider (``tests/fixtures/real_stack``;
    DECISIONS-AFTER-REVIEW R6). Typed ``object`` here to keep this file free of package
    imports; annotate the parameter as ``RealStack`` in the test."""
    from tests.fixtures.real_stack import build_real_stack

    return build_real_stack(app_pool, clock)
