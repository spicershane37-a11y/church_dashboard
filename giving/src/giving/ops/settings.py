# SPDX-License-Identifier: AGPL-3.0-or-later
"""The program's settings, read once from the environment and checked before anything starts.

``load_settings(env)`` takes ``core.config.load_config``'s settings (the database logins and
the pool) and adds what the running program needs on top:

* ``GIVING_MASTER_KEYS``: the key vault's master keys, ``<version>:<base64 key>`` items
  separated by commas (``vault.LocalKeyVault.from_spec``). Required. Losing them makes every
  church's sealed data unreadable (ENGINEERING-STANDARDS S27): ``docs/self-host/keys.md``.
* ``GIVING_PUBLIC_BASE_URL``: the address givers and officers use, ``https://`` and a host
  with no path and no trailing slash (links in emails, the processor's return pages, and the
  origin every form of the web app must come from). Required.
* ``GIVING_WEB_THREADS``: requests the web process handles at once (default 40, FastAPI's
  thread pool); ``GIVING_JOB_WORKERS``: jobs sharing that process's pool (default 0). They
  size the web process's database pool (``db.pool.pool_size_for``: two connections per
  request, decision 15). The job runner and the command line use one job worker.
* ``GIVING_MAIL_FILE``: the file the console mail sender appends each email to (decision
  D21: in this build no email leaves the machine). Optional; without it emails are recorded
  as sent and their text is discarded. Never the program's log and never standard output:
  an email's text can hold a giver's name or a sign-in link. The program creates it
  readable and writable by its own account only (``0600``) and refuses to write to one that
  others can read.
* ``GIVING_BACKUP_DATABASE_URL``: the read-only backup login (``giving_backup``), read by
  ``setup-database`` (which makes the role) and ``backup``. Optional; never set it in the
  running program's environment. ``GIVING_PG_BIN``: the folder holding ``pg_dump`` and
  ``pg_restore`` when they are not on the ``PATH``.

Nothing secret is ever printed: ``Settings`` hides the master keys and the database passwords
from ``repr``, and every error names the setting, never its value. Unknown ``GIVING_*``
variables are refused (``core.config``), so a misspelt name cannot leave a default in place.
There is no setting that turns a check off (BUILD.md 2.1 rule 6).
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TextIO
from urllib.parse import unquote, urlsplit

from giving.contracts.states import ProcessorName
from giving.core.config import Config, Environment, load_config
from giving.core.errors import ConfigError, InvalidInput
from giving.vault import LocalKeyVault

MASTER_KEYS: str = "GIVING_MASTER_KEYS"
PUBLIC_BASE_URL: str = "GIVING_PUBLIC_BASE_URL"
MAIL_FILE: str = "GIVING_MAIL_FILE"
WEB_THREADS: str = "GIVING_WEB_THREADS"
JOB_WORKERS: str = "GIVING_JOB_WORKERS"
BACKUP_DATABASE_URL: str = "GIVING_BACKUP_DATABASE_URL"
PG_BIN: str = "GIVING_PG_BIN"
OPERATOR_EMAIL: str = "GIVING_OPERATOR_EMAIL"
BACKUP_ROLE: str = "giving_backup"

DEFAULT_WEB_THREADS: int = 40
"""The thread pool that runs FastAPI's plain (``def``) handlers holds 40 threads by default."""


@dataclass(frozen=True, slots=True)
class Settings:
    """Everything the program reads from its environment. ``repr`` shows no secret."""

    config: Config
    master_keys: str = field(repr=False)
    public_base_url: str
    mail_file: str | None = None
    web_threads: int = DEFAULT_WEB_THREADS
    job_workers: int = 0
    backup_database_url: str | None = field(default=None, repr=False)
    pg_bin: str | None = None
    operator_email: str | None = field(default=None, repr=False)
    """``GIVING_OPERATOR_EMAIL``: the operator's own address. ``create-church`` refuses it as a
    church's contact address (CONFIRM N6) and refuses to run without it."""

    @property
    def trial(self) -> bool:
        """Practice mode (``GIVING_ENVIRONMENT=trial``): the pretend processor, pretend money
        (``ops.trial``). Never true in production: they are two values of one setting."""
        return self.config.environment is Environment.TRIAL

    @property
    def processors_allowed(self) -> frozenset[ProcessorName]:
        """Which processor an officer may connect: the pretend one alone in practice mode,
        a real one alone in development and production, either in the test suite (whose
        processor is always ``FakeProvider``)."""
        if self.trial:
            return frozenset({ProcessorName.FAKE})
        if self.config.environment is Environment.TEST:
            return frozenset({ProcessorName.FAKE, ProcessorName.STRIPE})
        return frozenset({ProcessorName.STRIPE})

    @property
    def origin(self) -> str:
        """The scheme and host (and port) of ``public_base_url``, lower case: what a browser
        sends as ``Origin`` with a form from our own pages."""
        return self.public_base_url.lower()

    def vault(self) -> LocalKeyVault:
        """The key vault these settings describe (checked already by ``load_settings``)."""
        return LocalKeyVault.from_spec(self.master_keys)


def _base_url(value: str | None) -> str:
    if not value:
        raise ConfigError(f"{PUBLIC_BASE_URL} is required")
    parts = urlsplit(value)
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.path
        or parts.query
        or parts.fragment
        or value.endswith("/")
        or any(ch.isspace() for ch in value)
    ):
        raise ConfigError(f"{PUBLIC_BASE_URL} must be a plain https:// address with no path or /")
    return value


def _backup_url(value: str | None) -> str | None:
    if not value:
        return None
    parts = urlsplit(value)
    if parts.scheme not in {"postgresql", "postgres"} or not parts.path.strip("/"):
        raise ConfigError(f"{BACKUP_DATABASE_URL} must be a postgresql:// URL naming a database")
    if unquote(parts.username or "") != BACKUP_ROLE:
        raise ConfigError(f"{BACKUP_DATABASE_URL} must log in as {BACKUP_ROLE}")
    return value


def _count(env: Mapping[str, str], name: str, default: int, least: int) -> int:
    raw = env.get(name)
    if raw is None:
        return default
    if not raw.isdigit() or int(raw) < least:
        raise ConfigError(f"{name} must be a whole number of at least {least}")
    return int(raw)


def open_mail_file(path: str | None) -> TextIO:
    """``GIVING_MAIL_FILE`` for appending, created readable and writable by this account only
    (``0600``): it holds sign-in links and receipts (R4 finding 11). A file that others can
    read or write is refused (``ConfigError``) rather than written to. No file: nowhere."""
    if path is None:
        return open(os.devnull, "a", encoding="utf-8")
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    if os.fstat(fd).st_mode & 0o077:
        os.close(fd)
        raise ConfigError(
            f"{MAIL_FILE} can be read by other accounts: make it readable by this account only"
            " (chmod 600)"
        )
    return open(fd, "a", encoding="utf-8")


def load_settings(env: Mapping[str, str]) -> Settings:
    """Build and check the settings from ``env`` (normally ``os.environ``), or raise
    ``ConfigError`` naming the setting at fault (never its value)."""
    config = load_config(env)
    keys = env.get(MASTER_KEYS)
    if not keys:
        raise ConfigError(f"{MASTER_KEYS} is required")
    try:
        LocalKeyVault.from_spec(keys)
    except (ConfigError, InvalidInput) as exc:
        raise ConfigError(f"{MASTER_KEYS} is not a valid set of master keys") from exc
    mail_file = env.get(MAIL_FILE) or None
    if mail_file is not None and not mail_file.startswith("/"):
        raise ConfigError(f"{MAIL_FILE} must be an absolute path")
    pg_bin = env.get(PG_BIN) or None
    if pg_bin is not None and not pg_bin.startswith("/"):
        raise ConfigError(f"{PG_BIN} must be an absolute path")
    return Settings(
        config=config,
        master_keys=keys,
        public_base_url=_base_url(env.get(PUBLIC_BASE_URL)),
        mail_file=mail_file,
        web_threads=_count(env, WEB_THREADS, DEFAULT_WEB_THREADS, 1),
        job_workers=_count(env, JOB_WORKERS, 0, 0),
        backup_database_url=_backup_url(env.get(BACKUP_DATABASE_URL)),
        pg_bin=pg_bin,
        operator_email=env.get(OPERATOR_EMAIL) or None,
    )
