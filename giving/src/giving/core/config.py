# SPDX-License-Identifier: AGPL-3.0-or-later
"""Configuration, read once at start-up from environment variables.

Every setting is a ``GIVING_*`` variable. Unknown ``GIVING_*`` variables are refused, so a
mistyped name cannot silently leave a default in place. There is deliberately no setting
that turns a security check off (BUILD.md 2.1 rule 6, ENGINEERING-STANDARDS S19); a test
checks the list below for words like "skip", "disable" or "insecure".

Packages that need more settings (for example the key vault's master key) add them here in
Phase 2; until then they take their settings as arguments.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from urllib.parse import urlsplit

from giving.core.errors import ConfigError

PREFIX = "GIVING_"


class Environment(StrEnum):
    """Where the program is running."""

    DEVELOPMENT = "development"
    TEST = "test"
    PRODUCTION = "production"
    TRIAL = "trial"  # practice mode: the pretend processor only (ops.trial; fix B item 3)


KNOWN_VARIABLES: frozenset[str] = frozenset(
    {
        "GIVING_ENVIRONMENT",
        "GIVING_DATABASE_URL",
        "GIVING_OWNER_DATABASE_URL",
        "GIVING_POOL_MIN_SIZE",
        "GIVING_POOL_MAX_SIZE",
        # Read by giving.ops.settings (I1), the one settings module of the program: the key
        # vault's master keys, the public address, the file the console mail sender writes
        # to, and the web process's request threads and job workers (they size its pool).
        "GIVING_MASTER_KEYS",
        "GIVING_PUBLIC_BASE_URL",
        "GIVING_MAIL_FILE",
        "GIVING_WEB_THREADS",
        "GIVING_JOB_WORKERS",
        # Read only by the operator's one-off ``setup-database`` command and by ``restore``
        # and ``restore-check``: a superuser login.
        "GIVING_ADMIN_DATABASE_URL",
        # Read only by ``setup-database`` (to make the role) and ``backup``: the read-only
        # backup login (giving_backup), never the running program's.
        "GIVING_BACKUP_DATABASE_URL",
        # Read only by ``create-church``: the operator's own email address, which a church's
        # contact address may not be (CONFIRM N6).
        "GIVING_OPERATOR_EMAIL",
        # Read only by the test suite (tests/conftest.py), never by the program.
        "GIVING_TEST_DATABASE_URL",
        # Read by scripts/dev-postgres.sh, the test harness, and ``backup``/``restore`` (where
        # pg_dump and pg_restore are, when they are not on the PATH).
        "GIVING_PG_BIN",
        "GIVING_PG_USER",
        "GIVING_PG_STATE_FILE",
    }
)


def _redact_url(url: str) -> str:
    parts = urlsplit(url)
    if parts.password is None:
        return url
    netloc = parts.netloc.replace(f":{parts.password}@", ":***@", 1)
    return parts._replace(netloc=netloc).geturl()


@dataclass(frozen=True, slots=True)
class Config:
    """The program's settings. ``repr`` hides database passwords."""

    environment: Environment
    database_url: str = field(repr=False)
    """Login for the running program: the ``giving_app`` role."""
    owner_database_url: str | None = field(repr=False)
    """Login for migrations only: the ``giving_owner`` role. Absent in the running web app."""
    pool_min_size: int
    pool_max_size: int

    def __repr__(self) -> str:
        owner = None if self.owner_database_url is None else _redact_url(self.owner_database_url)
        return (
            f"Config(environment={self.environment.value!r}, "
            f"database_url={_redact_url(self.database_url)!r}, "
            f"owner_database_url={owner!r}, "
            f"pool_min_size={self.pool_min_size}, pool_max_size={self.pool_max_size})"
        )


def _postgres_url(value: str, name: str) -> str:
    parts = urlsplit(value)
    if parts.scheme not in {"postgresql", "postgres"} or not parts.path.strip("/"):
        raise ConfigError(f"{name} must be a postgresql:// URL naming a database")
    return value


def _positive_int(value: str, name: str) -> int:
    if not value.isdigit() or int(value) < 1:
        raise ConfigError(f"{name} must be a whole number of at least 1")
    return int(value)


def load_config(env: Mapping[str, str]) -> Config:
    """Build a ``Config`` from ``env`` (normally ``os.environ``) or raise ``ConfigError``."""
    unknown = sorted(k for k in env if k.startswith(PREFIX) and k not in KNOWN_VARIABLES)
    if unknown:
        raise ConfigError(f"unknown setting(s): {', '.join(unknown)}")

    raw_environment = env.get("GIVING_ENVIRONMENT", "")
    try:
        environment = Environment(raw_environment)
    except ValueError as exc:
        allowed = ", ".join(e.value for e in Environment)
        raise ConfigError(f"GIVING_ENVIRONMENT must be one of: {allowed}") from exc

    database_url = env.get("GIVING_DATABASE_URL")
    if database_url is None:
        raise ConfigError("GIVING_DATABASE_URL is required")
    _postgres_url(database_url, "GIVING_DATABASE_URL")

    owner_url = env.get("GIVING_OWNER_DATABASE_URL")
    if owner_url is not None:
        _postgres_url(owner_url, "GIVING_OWNER_DATABASE_URL")

    pool_min = _positive_int(env.get("GIVING_POOL_MIN_SIZE", "1"), "GIVING_POOL_MIN_SIZE")
    pool_max = _positive_int(env.get("GIVING_POOL_MAX_SIZE", "10"), "GIVING_POOL_MAX_SIZE")
    if pool_max < pool_min:
        raise ConfigError("GIVING_POOL_MAX_SIZE must not be less than GIVING_POOL_MIN_SIZE")

    return Config(
        environment=environment,
        database_url=database_url,
        owner_database_url=owner_url,
        pool_min_size=pool_min,
        pool_max_size=pool_max,
    )
