# SPDX-License-Identifier: AGPL-3.0-or-later
"""The web app's small parts: the one money helper, the settings, the program's entry point,
the outer layer's edges, and client addresses for rate limits."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from psycopg.conninfo import conninfo_to_dict
from starlette.requests import Request

from giving.contracts.ratelimit import RATE_LIMITS, LimitPurpose
from giving.core.clock import FakeClock
from giving.core.errors import ConfigError, InvalidInput, NotFound, PermissionDenied
from giving.db.migrate import migrate
from giving.ops.compose import Services
from giving.ops.settings import load_settings
from giving.vault import LocalKeyVault
from giving.web.app import STEP_UP, _handlers, create_app_from_env, plain_page, route_table
from giving.web.context import UNKNOWN_ADDRESS, client_address, within_limits
from giving.web.errors import TooMany
from giving.web.middleware import SafeEdges
from giving.web.money import money, parse_amount, parse_percent
from tests.conftest import EPOCH, TestDatabase
from tests.web.support import Site, settings_for

BASE = "https://giving.example.test"


# --- Money -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("cents", "shown"),
    [
        (0, "$0.00"),
        (5, "$0.05"),
        (123456, "$1,234.56"),
        (-1200, "-$12.00"),
        (100_000_000, "$1,000,000.00"),
    ],
)
def test_money_is_shown_from_whole_cents(cents: int, shown: str) -> None:
    assert money(cents) == shown


@pytest.mark.parametrize("value", [True, 1.5, "100"])
def test_money_refuses_anything_but_whole_cents(value: Any) -> None:
    with pytest.raises(InvalidInput):
        money(value)


@pytest.mark.parametrize(
    ("typed", "cents"),
    [("50", 5000), ("50.5", 5050), ("$1,250.00", 125000), (" 0.07 ", 7), ("$ 12", 1200)],
)
def test_typed_dollars_become_whole_cents(typed: str, cents: int) -> None:
    assert parse_amount(typed) == cents


@pytest.mark.parametrize("typed", ["", "fifty", "1.234", "-5", "1,00", "1e3", "12,3456"])
def test_typed_dollars_that_are_not_dollars_are_refused(typed: str) -> None:
    with pytest.raises(InvalidInput):
        parse_amount(typed)


@pytest.mark.parametrize(("typed", "bp"), [("2.2", 220), ("2.9%", 290), ("3", 300), ("0.05", 5)])
def test_typed_percentages_become_basis_points(typed: str, bp: int) -> None:
    assert parse_percent(typed) == bp


@pytest.mark.parametrize("typed", ["", "two", "2.255", "100", "-1"])
def test_typed_percentages_that_are_not_are_refused(typed: str) -> None:
    with pytest.raises(InvalidInput):
        parse_percent(typed)


# --- Settings ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "base",
    [
        "http://giving.example.test",
        "https://giving.example.test/",
        "https://giving.example.test/x",
        "https://giving.example.test?x=1",
        "https://giving.example.test#x",
        "https://someone@giving.example.test",
        "https://",
    ],
)
def test_the_public_address_must_be_a_plain_https_host(base: str) -> None:
    with pytest.raises(ConfigError):
        settings_for(base)


def test_the_public_origin_and_the_counts() -> None:
    assert settings_for("https://Giving.Example.test").origin == "https://giving.example.test"
    with pytest.raises(ConfigError):
        settings_for(GIVING_WEB_THREADS="0")
    with pytest.raises(ConfigError):
        settings_for(GIVING_JOB_WORKERS="-1")
    shown = settings_for(GIVING_MASTER_KEYS=(spec := LocalKeyVault.generate_spec()))
    assert spec.split(":", 1)[1] not in repr(shown)


def env_for(url: str, **more: str) -> dict[str, str]:
    return {
        "GIVING_ENVIRONMENT": "test",
        "GIVING_DATABASE_URL": url,
        "GIVING_PUBLIC_BASE_URL": BASE,
        "GIVING_MASTER_KEYS": LocalKeyVault.generate_spec(),
        **more,
    }


def test_the_settings_are_read_from_the_environment() -> None:
    settings = load_settings(
        env_for("postgresql://h/db", GIVING_WEB_THREADS="8", GIVING_JOB_WORKERS="2")
    )
    assert settings.config.database_url == "postgresql://h/db"
    assert (settings.web_threads, settings.job_workers) == (8, 2)
    defaults = load_settings(env_for("postgresql://h/db"))
    assert (defaults.web_threads, defaults.job_workers) == (40, 0)


@pytest.mark.parametrize(
    "change",
    [
        {"GIVING_PUBLIC_BASE_URL": None},
        {"GIVING_MASTER_KEYS": None},
        {"GIVING_WEB_THREADS": "many"},
        {"GIVING_JOB_WORKERS": "1.5"},
        {"GIVING_TYPO": "1"},
    ],
)
def test_settings_that_are_missing_or_wrong_stop_the_start(change: dict[str, str | None]) -> None:
    env = env_for("postgresql://h/db")
    for name, value in change.items():
        if value is None:
            env.pop(name)
        else:
            env[name] = value
    with pytest.raises(ConfigError):
        load_settings(env)


@pytest.mark.db
def test_the_program_starts_from_its_environment(empty_database: TestDatabase) -> None:
    """On a database of its own: the start-up checks the master keys against every church's
    keys (fix B item 4), and the session database's churches were made with other keys."""
    migrate(empty_database.owner_url, FakeClock(EPOCH))
    parts = conninfo_to_dict(empty_database.app_url)
    url = (
        f"postgresql://{parts['user']}:{parts['password']}@{parts.get('host', '127.0.0.1')}"
        f":{parts.get('port', 5432)}/{parts['dbname']}"
    )
    app = create_app_from_env(
        env_for(url, GIVING_WEB_THREADS="3", GIVING_POOL_MIN_SIZE="1", GIVING_POOL_MAX_SIZE="2")
    )
    services = app.state.web.services
    assert type(services) is Services  # the program's one composition root (ops.compose)
    try:
        # Two connections per request handled at once (the read log, decision 15), whatever
        # smaller size the plain database setting asked for.
        assert services.pool.max_size == 6
        from tests.web.support import browser

        client = browser(app)
        assert client.get("/ready").text == "ready"
        assert client.get("/c/no-such-church/give").status_code == 404
        services.delivery._sender._stream.write("dropped")  # type: ignore[attr-defined]
    finally:
        services.pool.close()


# --- The outer layer ---------------------------------------------------------------------------


def run(app: Any, scope: dict[str, Any], body: bytes = b"") -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    asyncio.run(SafeEdges(app, plain_page)(scope, receive, send))
    return sent


def scope(**more: Any) -> dict[str, Any]:
    return {"type": "http", "method": "POST", "path": "/x", "headers": [], **more}


def test_a_lifespan_message_passes_untouched() -> None:
    seen: list[str] = []

    async def app(scope: Any, receive: Any, send: Any) -> None:
        seen.append(scope["type"])

    run(app, {"type": "lifespan"})
    assert seen == ["lifespan"]


def test_an_error_after_the_page_began_adds_nothing() -> None:
    async def app(scope: Any, receive: Any, send: Any) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        raise RuntimeError("half way")

    sent = run(app, scope())
    assert [m["type"] for m in sent] == ["http.response.start"]


def test_a_body_larger_than_declared_is_refused_as_it_arrives() -> None:
    async def app(scope: Any, receive: Any, send: Any) -> None:
        await receive()
        raise AssertionError("never reached")

    sent = run(app, scope(headers=[(b"content-length", b"nonsense")]), body=b"x" * 70_000)
    assert sent[0]["status"] == 413


def test_a_declared_body_too_large_is_refused_before_the_app_runs() -> None:
    called: list[bool] = []

    async def app(scope: Any, receive: Any, send: Any) -> None:
        called.append(True)
        await send({"type": "http.response.start", "status": 200})
        await send({"type": "http.response.body", "body": b""})

    sent = run(app, scope(headers=[(b"content-length", b"100000")]), body=b"small")
    assert sent[0]["status"] == 413
    assert called == []
    hook = run(app, scope(path="/hooks/a/b", headers=[(b"content-length", b"100000")]))
    assert hook[0]["status"] == 200  # the webhook address takes up to 256 KiB


def test_a_non_body_message_is_passed_on() -> None:
    async def app(scope: Any, receive: Any, send: Any) -> None:
        await receive()
        await send({"type": "http.response.start", "status": 204})
        await send({"type": "http.response.body", "body": b""})

    async def receive() -> dict[str, Any]:
        return {"type": "http.disconnect"}

    sent: list[dict[str, Any]] = []

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    asyncio.run(SafeEdges(app, plain_page)(scope(), receive, send))
    assert sent[0]["status"] == 204
    assert (b"x-frame-options", b"DENY") in sent[0]["headers"]


# --- Client addresses --------------------------------------------------------------------------


class _Client:
    def __init__(self, host: str) -> None:
        self.host = host


class _Request:
    def __init__(self, host: str | None) -> None:
        self.client = None if host is None else _Client(host)


@pytest.mark.parametrize(
    ("host", "key"),
    [
        ("203.0.113.9", "203.0.113.9"),
        ("2001:db8::1", "2001:db8::/64"),
        ("testclient", UNKNOWN_ADDRESS),
        (None, UNKNOWN_ADDRESS),
    ],
)
def test_a_client_address_is_counted_by_its_network(host: str | None, key: str) -> None:
    assert client_address(_Request(host)) == key  # type: ignore[arg-type]


def test_a_church_limit_without_a_church_is_refused() -> None:
    class _Web:
        def now(self) -> None:
            return None

        services = None

    with pytest.raises(NotFound):
        within_limits(_Web(), None, (LimitPurpose.CHECKOUT_PER_ADDRESS, "x"))  # type: ignore[arg-type]


@pytest.mark.db
def test_a_limit_across_churches_alone_needs_no_church(site: Site) -> None:
    web = site.app.state.web
    purpose = LimitPurpose.CHECKOUT_PER_ADDRESS_ALL_CHURCHES
    for _ in range(RATE_LIMITS[purpose].max_hits):
        within_limits(web, None, (purpose, "198.51.100.99"))
    with pytest.raises(TooMany):
        within_limits(web, None, (purpose, "198.51.100.99"))


def test_a_refusal_for_a_fresh_code_outside_a_church_page_is_plain() -> None:
    handler = _handlers()[PermissionDenied]
    request = Request({"type": "http", "method": "GET", "path": "/x", "path_params": {},
                       "headers": [], "query_string": b""})  # fmt: skip
    answer = asyncio.run(handler(request, PermissionDenied(STEP_UP)))
    assert answer.status_code == 403


def test_the_route_table_skips_what_is_not_a_page() -> None:
    from fastapi import FastAPI

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/elsewhere", FastAPI())

    @app.get("/here")
    def here() -> str:
        return "here"

    assert route_table(app) == [("GET", "/here")]


@pytest.mark.parametrize(
    ("value", "usable"),
    [
        ("plain words", True),
        ("a note\nover two lines\r\nwith a\ttab", True),
        ("x" * 2000, True),
        ("x" * 2001, False),
        ("nul\x00", False),
        ("bell\x07", False),
        ("escape\x1b[0m", False),
        ("delete\x7f", False),
        ("next line\x85", False),
        ("Ünïcödé ✓", True),
    ],
)
def test_every_form_field_is_checked_for_control_characters_and_length(
    value: str, usable: bool
) -> None:
    """I2-D7: the one check every form passes through (``web.forms.usable_text``)."""
    from giving.web.forms import usable_text

    assert usable_text(value) is usable


@pytest.mark.parametrize(
    ("method", "path", "status", "cache"),
    [
        ("GET", "/static/site.css", 200, "public, max-age=3600"),
        ("HEAD", "/static/site.css", 200, "public, max-age=3600"),
        ("GET", "/static/site.css", 500, "no-store"),
        ("GET", "/static/site.css", 304, "no-store"),
        ("POST", "/static/site.css", 200, "no-store"),
        ("GET", "/static/other.css", 200, "no-store"),
        ("GET", "/c/x/give", 200, "no-store"),
    ],
)
def test_only_the_stylesheets_own_answer_may_be_kept(
    method: str, path: str, status: int, cache: str
) -> None:
    """I2-D5, whatever the app behind answers: the cache line is the outer layer's, by
    method, address and status together."""
    sent: list[dict[str, Any]] = []

    async def inner(scope: Any, receive: Any, send: Any) -> None:
        await send({"type": "http.response.start", "status": status, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b""}

    async def send(message: Any) -> None:
        sent.append(message)

    scope = {"type": "http", "method": method, "path": path, "headers": []}
    asyncio.run(SafeEdges(inner, fallback=plain_page)(scope, receive, send))
    headers = dict(sent[0]["headers"])
    assert headers[b"cache-control"] == cache.encode()
