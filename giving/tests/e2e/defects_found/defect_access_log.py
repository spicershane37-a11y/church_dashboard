# SPDX-License-Identifier: AGPL-3.0-or-later
"""DEFECT I2-D4 (HIGH): the web process, run as documented, logs every sign-in token.

Not collected (``defect_*.py``). Run: ``.venv/bin/pytest -q
tests/e2e/defects_found/defect_access_log.py``. It FAILS on the current code and docs.

The program's own request log names only the route's pattern (``web/middleware.py``), but
the documented command (``docs/self-host/run.md``, ``docs/dev/setup.md``) is
``uvicorn 'giving.web.app:main' --factory --host ... --proxy-headers ...`` with uvicorn's
**access log left on** (its default). uvicorn then writes one line per request to the
``uvicorn.access`` logger with the client's address and the **full path and query**:
``GET /c/<slug>/sign-in/giver/<token>`` (the emailed link: whoever reads the log within the
link's lifetime can sign in as that giver and see their gifts, or pass an officer's first
step), and ``/give/return/<gift id>?session_id=cs_...``. ENGINEERING-STANDARDS S10 ("nothing
secret or personal is written to logs") and the middleware's own promise ("never the address
itself, which can carry a sign-in token") are broken by the process as run.

Fix (owner: ``ops``/``web`` docs and entry point): run with ``--no-access-log`` in every
documented command (and in any service file), or have ``main``/a log config turn the
``uvicorn.access`` logger off; then this test passes.
"""

from __future__ import annotations

import logging
import re
import socket
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn

from tests.fixtures.real_stack import RealStack
from tests.web.support import make_site

pytestmark = pytest.mark.db

GIVING = Path(__file__).resolve().parents[3]


def documented_command() -> str:
    text = (GIVING / "docs" / "self-host" / "run.md").read_text()
    found = re.search(r"(\S*uvicorn 'giving\.web\.app:main'[^`]*?)\n```", text, re.S)
    assert found is not None
    return found.group(1).replace("\\\n", " ")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_i2_d4_the_documented_web_process_writes_no_sign_in_token_to_its_log(
    real_stack: RealStack, caplog: pytest.LogCaptureFixture
) -> None:
    command = documented_command()
    site = make_site(real_stack)
    port = free_port()
    config = uvicorn.Config(
        site.app,
        host="127.0.0.1",
        port=port,
        proxy_headers="--proxy-headers" in command,
        forwarded_allow_ips="127.0.0.1",
        access_log="--no-access-log" not in command,  # what the documented command does
        log_config=None,
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    caplog.set_level(logging.INFO)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    token = "Z" * 43
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}") as client:
            client.get(f"/c/{site.church.slug}/sign-in/giver/{token}")
            client.get(f"/c/{site.church.slug}/give/return/x?session_id=cs_FAKE_secret_ref")
    finally:
        server.should_exit = True
        thread.join(timeout=10)
    logged = "\n".join(
        r.getMessage() for r in caplog.records if not r.name.startswith(("httpx", "httpcore"))
    )  # the process's log only, not this test's own client
    assert "/c/{slug}/sign-in/{kind}/{token}" in logged  # the program's own line is there
    # Fails: uvicorn.access logs '"GET /c/<slug>/sign-in/giver/ZZZ...Z HTTP/1.1" 200'.
    assert token not in logged
    assert "cs_FAKE_secret_ref" not in logged
