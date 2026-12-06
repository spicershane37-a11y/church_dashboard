# SPDX-License-Identifier: AGPL-3.0-or-later
"""Running the web process: ``python -m giving serve`` (I2-D4, ENGINEERING-STANDARDS S10).

uvicorn's own **access log** writes one line per request with the client's address and the
**full path and query**. Our addresses carry secrets: the emailed sign-in link
(``/c/<slug>/sign-in/<kind>/<token>``: whoever reads the log within the link's lifetime can
use it) and the processor's return address (``?session_id=cs_...``). So the access log must
never run, whoever starts the process and however:

1. **Our own command** (``serve``) builds uvicorn's configuration here: ``access_log=False``
   and our logging configuration (``LOG_CONFIG``), in which ``uvicorn.access`` has no
   handler, does not propagate and is switched off. The program's own request line
   (``web.middleware``: method, the route's *pattern*, status, time, request id) is the
   only line per request. Every documented command uses ``serve``.
2. **Whatever starts the app** (a bare ``uvicorn 'giving.web.app:main' --factory`` with the
   access log left on, a service file someone wrote, a test server): the app's start-up
   (``create_app``'s lifespan) silences ``uvicorn.access`` (``silence_access_log``) before
   the first connection is accepted, then **refuses to start** if any access logger would
   still write (``require_no_access_log``). uvicorn decides per connection, when it is
   made, whether to write access lines (``hasHandlers()`` of ``uvicorn.access``), so after
   start-up none does.

The tokens stay in the link's address (a fragment would need a script, which the content
policy forbids; a typed code would change the sign-in design): opening the link only shows a
button, and the token is used by the form it posts (``web.routes.signin``). The pages send
``Referrer-Policy: no-referrer`` and ``Cache-Control: no-store`` (``web.middleware``), so the
address leaves neither in a referrer nor in a cache.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any, Final

import uvicorn

from giving.core.errors import ConfigError

if TYPE_CHECKING:
    from fastapi import FastAPI

ACCESS_LOGGERS: Final = ("uvicorn.access",)
"""Loggers that write a request's address: never on (module docstring)."""

LOG_CONFIG: Final[dict[str, Any]] = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "plain": {"format": "%(asctime)s %(levelname)s %(name)s %(message)s"},
    },
    "handlers": {
        "stderr": {
            "class": "logging.StreamHandler",
            "formatter": "plain",
            "stream": "ext://sys.stderr",
        },
    },
    "loggers": {
        "giving": {"handlers": ["stderr"], "level": "INFO", "propagate": False},
        "uvicorn": {"handlers": ["stderr"], "level": "INFO", "propagate": False},
        "uvicorn.error": {"level": "INFO"},
        "uvicorn.access": {"handlers": [], "level": "CRITICAL", "propagate": False},
    },
}
# No "root" entry: the root logger is left as the command line set it (warnings to standard
# error), and its handlers are never replaced.
"""The web process's logging (module docstring, point 1): our own lines and uvicorn's start
and stop lines to standard error; uvicorn's access log nowhere."""


def silence_access_log() -> None:
    """Switch every access logger off: no handler, no propagation, disabled."""
    for name in ACCESS_LOGGERS:
        logger = logging.getLogger(name)
        logger.handlers = []
        logger.propagate = False
        logger.disabled = True


def access_log_active() -> bool:
    """Whether any access logger would write a line now."""
    for name in ACCESS_LOGGERS:
        logger = logging.getLogger(name)
        if not logger.disabled and logger.isEnabledFor(logging.INFO) and logger.hasHandlers():
            return True
    return False


def require_no_access_log() -> None:
    """The start-up check: refuse to run while an access logger is active."""
    if access_log_active():
        raise ConfigError(
            "uvicorn's access log is on: it would write sign-in links to the log;"
            " start the web process with 'python -m giving serve'"
        )


def server_config(
    app: FastAPI | Callable[[], FastAPI],
    *,
    host: str,
    port: int,
    forwarded_allow_ips: str,
    factory: bool,
) -> uvicorn.Config:
    """uvicorn's configuration for the web process (module docstring, point 1). The client
    address comes from the proxy's ``X-Forwarded-For`` only when the proxy is one of
    ``forwarded_allow_ips`` (the per-address limits need it)."""
    return uvicorn.Config(
        app,
        factory=factory,
        host=host,
        port=port,
        proxy_headers=True,
        forwarded_allow_ips=forwarded_allow_ips,
        access_log=False,
        log_config=LOG_CONFIG,
        server_header=False,
    )


def serve_config(
    env: Mapping[str, str], *, host: str, port: int, forwarded_allow_ips: str
) -> uvicorn.Config:
    """The configuration ``python -m giving serve`` runs: the app built from ``env``
    (``create_app_from_env``) when the server starts."""
    from giving.web.app import create_app_from_env

    return server_config(
        lambda: create_app_from_env(env),
        host=host,
        port=port,
        forwarded_allow_ips=forwarded_allow_ips,
        factory=True,
    )


def run_server(config: uvicorn.Config) -> None:  # pragma: no cover - runs until stopped
    uvicorn.Server(config).run()


__all__ = [
    "ACCESS_LOGGERS",
    "LOG_CONFIG",
    "access_log_active",
    "require_no_access_log",
    "run_server",
    "serve_config",
    "server_config",
    "silence_access_log",
]
