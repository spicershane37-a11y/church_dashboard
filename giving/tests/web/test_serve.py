# SPDX-License-Identifier: AGPL-3.0-or-later
"""The web process never writes a request's address to a log (I2-D4, S10; ``web.serve``).

Was ``tests/e2e/defects_found/defect_access_log.py``: the documented command
(``uvicorn 'giving.web.app:main' --factory ...``) left uvicorn's access log on, which wrote
every sign-in link's token and the processor's return reference. Now:

* every documented command starts the process with ``python -m giving serve``, which runs
  uvicorn with the access log off and our own request log on;
* whatever starts the app (a bare uvicorn with its access log left on, a test server), the
  app's start-up switches the access log off and refuses to run if any access logger is
  still active.

Both are checked with a real uvicorn server on a real socket.
"""

from __future__ import annotations

import logging
import re
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
import uvicorn

from giving.core.errors import ConfigError
from giving.web import app as web_app
from giving.web.serve import (
    access_log_active,
    require_no_access_log,
    server_config,
    silence_access_log,
)
from tests.fixtures.client import TestClient
from tests.fixtures.real_stack import RealStack
from tests.web.support import make_site

pytestmark = pytest.mark.db

GIVING = Path(__file__).resolve().parents[2]
DOCS = ("docs/self-host/run.md", "docs/self-host/install.md", "docs/dev/setup.md")
TOKEN = "Z" * 43
RETURN_REF = "cs_FAKE_secret_ref"
_NAMES = (None, "giving", "giving.web", "uvicorn", "uvicorn.error", "uvicorn.access")


class Kept(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(f"{record.name} {record.getMessage()}")


@pytest.fixture(autouse=True)
def _logging_restored() -> Iterator[None]:
    yield from logging_restored()


def logging_restored() -> Iterator[None]:
    """uvicorn applies its logging configuration to the whole process: put every logger it
    touches back as it was, so the rest of the session's log captures still work."""
    kept = {}
    for name in _NAMES:
        logger = logging.getLogger(name)
        kept[name] = (list(logger.handlers), logger.level, logger.propagate, logger.disabled)
    yield
    for name, (handlers, level, propagate, disabled) in kept.items():
        logger = logging.getLogger(name)
        logger.handlers = handlers
        logger.setLevel(level)
        logger.propagate = propagate
        logger.disabled = disabled


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


# --- The documents --------------------------------------------------------------------------


def test_every_documented_command_starts_the_web_process_with_serve() -> None:
    run = (GIVING / "docs/self-host/run.md").read_text()
    assert "python -m giving serve" in run
    for doc in DOCS:
        text = (GIVING / doc).read_text()
        assert not re.search(r"uvicorn\s+['\"]?giving", text), doc
        assert "--no-access-log" not in text, doc  # not needed: serve never has one
    services = list(GIVING.rglob("*.service")) + list(GIVING.parent.rglob("giving*.service"))
    assert services == []  # a service file would have to use serve too


# --- A real server --------------------------------------------------------------------------


def _run_and_ask(config: uvicorn.Config, slug: str, port: int) -> list[str]:
    """Start ``config`` on a real socket, ask for a sign-in link's address and a return
    address, stop; every line every logger wrote meanwhile."""
    kept = Kept()
    for name in _NAMES:
        logging.getLogger(name).addHandler(kept)
    logging.getLogger("giving").setLevel(logging.INFO)
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    assert server.started
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}") as client:
            client.get(f"/c/{slug}/sign-in/giver/{TOKEN}")
            client.get(f"/c/{slug}/give/return/x?session_id={RETURN_REF}")
    finally:
        server.should_exit = True
        thread.join(timeout=10)
    return [line for line in kept.lines if not line.startswith(("httpx", "httpcore"))]


@pytest.mark.parametrize("how", ["serve", "bare uvicorn, access log left on"])
def test_a_real_server_writes_no_sign_in_token_or_return_reference_to_any_log(
    real_stack: RealStack, how: str
) -> None:
    site = make_site(real_stack)
    port = free_port()
    if how == "serve":
        config = server_config(
            site.app, host="127.0.0.1", port=port, forwarded_allow_ips="127.0.0.1", factory=False
        )
    else:  # what the old documented command did: uvicorn's own logging, access log on
        config = uvicorn.Config(site.app, host="127.0.0.1", port=port, access_log=True,
                                proxy_headers=True)  # fmt: skip
        assert access_log_active()  # until the app starts
    lines = _run_and_ask(config, site.church.slug, port)
    logged = "\n".join(lines)
    assert "/c/{slug}/sign-in/{kind}/{token}" in logged  # the program's own line is there
    assert TOKEN not in logged
    assert RETURN_REF not in logged
    assert not any(line.startswith("uvicorn.access") for line in lines)


# --- The start-up check ---------------------------------------------------------------------


def test_the_start_up_check_refuses_an_active_access_log() -> None:
    access = logging.getLogger("uvicorn.access")
    access.disabled = False
    access.setLevel(logging.INFO)
    access.addHandler(logging.NullHandler())
    assert access_log_active()
    with pytest.raises(ConfigError):
        require_no_access_log()
    silence_access_log()
    assert not access_log_active()
    require_no_access_log()
    # Propagating to a handler higher up counts too.
    access.disabled = False
    access.propagate = True
    logging.getLogger("uvicorn").addHandler(logging.NullHandler())
    logging.getLogger("uvicorn").propagate = False
    assert access_log_active()
    # Switched off by its level alone counts as off.
    access.setLevel(logging.CRITICAL)
    assert not access_log_active()


def test_the_app_will_not_start_while_an_access_log_is_active(
    real_stack: RealStack, monkeypatch: pytest.MonkeyPatch
) -> None:
    site = make_site(real_stack)
    access = logging.getLogger("uvicorn.access")
    access.disabled = False
    access.setLevel(logging.INFO)
    access.addHandler(logging.NullHandler())
    with TestClient(site.app):  # start-up silences it
        assert not access_log_active()
    access.disabled = False
    access.addHandler(logging.NullHandler())
    monkeypatch.setattr(web_app, "silence_access_log", lambda: None)
    with pytest.raises(ConfigError), TestClient(site.app):
        pass
