# SPDX-License-Identifier: AGPL-3.0-or-later
"""``python -m giving serve`` (I2-D4): uvicorn with no access log and our own logging; the
real server is checked in ``tests/web/test_serve.py``."""

from __future__ import annotations

import io
from collections.abc import Iterator
from contextlib import ExitStack

import pytest
import uvicorn

from giving.core.clock import Clock
from giving.ops.cli import EXIT_OK, main
from giving.ops.compose import Services
from giving.ops.settings import Settings
from giving.web.serve import LOG_CONFIG, access_log_active
from tests.ops.conftest import Ops
from tests.web.test_serve import logging_restored

pytestmark = pytest.mark.db


@pytest.fixture(autouse=True)
def _logging_restored() -> Iterator[None]:
    yield from logging_restored()


def test_serve_runs_uvicorn_with_no_access_log_and_our_logging(ops: Ops) -> None:
    seen: list[uvicorn.Config] = []

    def connector(settings: Settings, clock: Clock, stack: ExitStack) -> Services:
        raise AssertionError("serve opens no services of its own")

    code = main(
        ["serve", "--port", "8123", "--forwarded-allow-ips", "10.0.0.9"],
        env=ops.env(),
        out=io.StringIO(),
        connector=connector,
        server=seen.append,
    )
    assert code == EXIT_OK
    (config,) = seen
    assert config.access_log is False
    assert config.log_config is LOG_CONFIG
    assert LOG_CONFIG["loggers"]["uvicorn.access"] == {
        "handlers": [],
        "level": "CRITICAL",
        "propagate": False,
    }
    assert (config.host, config.port) == ("127.0.0.1", 8123)
    assert config.proxy_headers is True
    assert config.forwarded_allow_ips == "10.0.0.9"
    assert config.server_header is False
    assert config.factory is True
    assert not access_log_active()  # uvicorn applied LOG_CONFIG when the config was made
    app = config.app()  # type: ignore[operator]
    try:
        assert app.state.web.settings.public_base_url == ops.env()["GIVING_PUBLIC_BASE_URL"]
    finally:
        app.state.web.services.pool.close()


def test_serve_refuses_bad_settings_before_starting(ops: Ops) -> None:
    seen: list[uvicorn.Config] = []
    out = io.StringIO()
    code = main(["serve"], env={"GIVING_ENVIRONMENT": "nonsense"}, out=out, server=seen.append)
    assert code != EXIT_OK
    assert seen == []
