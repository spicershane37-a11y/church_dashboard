# SPDX-License-Identifier: AGPL-3.0-or-later
"""The web application's own settings, read once at start-up.

``core.config.load_config`` refuses every ``GIVING_*`` variable it does not know, so a typo
cannot leave a default in place. The web app's variables are listed here (``WEB_VARIABLES``)
and taken out before the rest is handed to ``load_config``, so both lists stay strict. (They
belong in ``core.config`` once the operations builder's variables land there too: see the
hand-back note ``docs/build-notes/i1-web.md``.)

There is deliberately no setting that turns a protection off (BUILD.md 2.1 rule 6).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Final
from urllib.parse import urlsplit

from giving.core.config import Config, load_config
from giving.core.errors import ConfigError

WEB_VARIABLES: Final = frozenset(
    {
        "GIVING_PUBLIC_BASE_URL",  # https://giving.example.org, no trailing slash
        "GIVING_MASTER_KEYS",  # the key vault's master keys, "<version>:<base64>,..."
        "GIVING_WEB_THREADS",  # requests handled at once (sizes the pool, R5 / decision 15)
        "GIVING_JOB_WORKERS",  # job workers sharing the pool
    }
)

DEFAULT_WEB_THREADS: Final = 40
"""The thread pool that runs FastAPI's plain (``def``) handlers holds 40 threads by default."""


@dataclass(frozen=True, slots=True)
class WebSettings:
    """``public_base_url``: where people reach the site (``https://``, no trailing slash); the
    origin every form must come from and the base of every address an email carries.
    ``web_threads`` and ``job_workers`` size the database pool (``db.pool.pool_size_for``)."""

    public_base_url: str
    web_threads: int = DEFAULT_WEB_THREADS
    job_workers: int = 0
    master_keys: str = field(default="", repr=False)

    def __post_init__(self) -> None:
        parts = urlsplit(self.public_base_url)
        if (
            parts.scheme != "https"
            or not parts.hostname
            or parts.path
            or parts.query
            or parts.fragment
            or parts.username is not None
        ):
            raise ConfigError("GIVING_PUBLIC_BASE_URL must be https://host with no path")
        if self.web_threads < 1 or self.job_workers < 0:
            raise ConfigError("GIVING_WEB_THREADS is at least 1, GIVING_JOB_WORKERS at least 0")

    @property
    def origin(self) -> str:
        """The scheme and host (and port) of ``public_base_url``: what a browser sends as
        ``Origin`` with a form from our own pages."""
        return self.public_base_url.lower()


def _count(env: Mapping[str, str], name: str, default: int) -> int:
    raw = env.get(name)
    if raw is None:
        return default
    if not raw.isdigit():
        raise ConfigError(f"{name} must be a whole number")
    return int(raw)


def load_web_settings(env: Mapping[str, str]) -> tuple[Config, WebSettings]:
    """The program's ``Config`` and the web app's ``WebSettings`` from ``env``."""
    rest = {name: value for name, value in env.items() if name not in WEB_VARIABLES}
    config = load_config(rest)
    base = env.get("GIVING_PUBLIC_BASE_URL")
    keys = env.get("GIVING_MASTER_KEYS")
    if base is None or keys is None:
        raise ConfigError("GIVING_PUBLIC_BASE_URL and GIVING_MASTER_KEYS are required")
    return config, WebSettings(
        public_base_url=base,
        web_threads=_count(env, "GIVING_WEB_THREADS", DEFAULT_WEB_THREADS),
        job_workers=_count(env, "GIVING_JOB_WORKERS", 0),
        master_keys=keys,
    )
