# SPDX-License-Identifier: AGPL-3.0-or-later
"""The program's settings, read once from the environment and checked before anything starts.

``load_settings(env)`` takes ``core.config.load_config``'s settings (the database logins and
the pool) and adds what the running program needs on top:

* ``GIVING_MASTER_KEYS``: the key vault's master keys, ``<version>:<base64 key>`` items
  separated by commas (``vault.LocalKeyVault.from_spec``). Required. Losing them makes every
  church's sealed data unreadable (ENGINEERING-STANDARDS S27): ``docs/self-host/keys.md``.
* ``GIVING_PUBLIC_BASE_URL``: the address givers and officers use, ``https://`` with no
  trailing slash (links in emails, the processor's return pages). Required.
* ``GIVING_MAIL_FILE``: the file the console mail sender appends each email to (decision
  D21: in this build no email leaves the machine). Optional; without it emails are recorded
  as sent and their text is discarded. Never the program's log and never standard output:
  an email's text can hold a giver's name or a sign-in link. Protect the file like the
  database.

Nothing secret is ever printed: ``Settings`` hides the master keys and the database passwords
from ``repr``, and every error names the setting, never its value. Unknown ``GIVING_*``
variables are refused (``core.config``), so a misspelt name cannot leave a default in place.
There is no setting that turns a check off (BUILD.md 2.1 rule 6).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from giving.core.config import Config, load_config
from giving.core.errors import ConfigError, InvalidInput
from giving.vault import LocalKeyVault

MASTER_KEYS: str = "GIVING_MASTER_KEYS"
PUBLIC_BASE_URL: str = "GIVING_PUBLIC_BASE_URL"
MAIL_FILE: str = "GIVING_MAIL_FILE"


@dataclass(frozen=True, slots=True)
class Settings:
    """Everything the program reads from its environment. ``repr`` shows no secret."""

    config: Config
    master_keys: str = field(repr=False)
    public_base_url: str
    mail_file: str | None = None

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
        or parts.query
        or parts.fragment
        or value.endswith("/")
        or any(ch.isspace() for ch in value)
    ):
        raise ConfigError(f"{PUBLIC_BASE_URL} must be a plain https:// address with no trailing /")
    return value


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
    return Settings(
        config=config,
        master_keys=keys,
        public_base_url=_base_url(env.get(PUBLIC_BASE_URL)),
        mail_file=mail_file,
    )
