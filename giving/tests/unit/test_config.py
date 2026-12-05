# SPDX-License-Identifier: AGPL-3.0-or-later
"""Configuration loading refuses unknown, missing and malformed settings."""

from __future__ import annotations

import pytest

from giving.core.config import KNOWN_VARIABLES, Environment, load_config
from giving.core.errors import ConfigError

BASE = {
    "GIVING_ENVIRONMENT": "test",
    "GIVING_DATABASE_URL": "postgresql://giving_app:app-pass@localhost:5432/giving",
}


def test_a_minimal_configuration_loads_with_defaults() -> None:
    config = load_config(BASE)
    assert config.environment is Environment.TEST
    assert config.owner_database_url is None
    assert (config.pool_min_size, config.pool_max_size) == (1, 10)


def test_all_settings_load() -> None:
    config = load_config(
        {
            **BASE,
            "GIVING_OWNER_DATABASE_URL": "postgres://giving_owner@localhost/giving",
            "GIVING_POOL_MIN_SIZE": "2",
            "GIVING_POOL_MAX_SIZE": "4",
            "PATH": "/usr/bin",
        }
    )
    assert config.owner_database_url == "postgres://giving_owner@localhost/giving"
    assert (config.pool_min_size, config.pool_max_size) == (2, 4)


def test_passwords_never_appear_in_the_repr() -> None:
    config = load_config(
        {**BASE, "GIVING_OWNER_DATABASE_URL": "postgresql://giving_owner:own-pass@h/giving"}
    )
    text = repr(config)
    assert "app-pass" not in text
    assert "own-pass" not in text
    assert "***" in text
    no_password = load_config({**BASE, "GIVING_DATABASE_URL": "postgresql://h/giving"})
    assert "postgresql://h/giving" in repr(no_password)


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({**BASE, "GIVING_SKIP_SIGNATURES": "1"}, "unknown setting"),
        ({**BASE, "GIVING_ENVIRONMENT": "staging"}, "GIVING_ENVIRONMENT"),
        ({"GIVING_DATABASE_URL": BASE["GIVING_DATABASE_URL"]}, "GIVING_ENVIRONMENT"),
        ({"GIVING_ENVIRONMENT": "test"}, "GIVING_DATABASE_URL is required"),
        ({**BASE, "GIVING_DATABASE_URL": "mysql://h/db"}, "postgresql://"),
        ({**BASE, "GIVING_DATABASE_URL": "postgresql://h/"}, "postgresql://"),
        ({**BASE, "GIVING_OWNER_DATABASE_URL": "http://h/db"}, "GIVING_OWNER_DATABASE_URL"),
        ({**BASE, "GIVING_POOL_MIN_SIZE": "0"}, "at least 1"),
        ({**BASE, "GIVING_POOL_MAX_SIZE": "-3"}, "at least 1"),
        ({**BASE, "GIVING_POOL_MAX_SIZE": "many"}, "at least 1"),
        ({**BASE, "GIVING_POOL_MIN_SIZE": "5", "GIVING_POOL_MAX_SIZE": "2"}, "less than"),
    ],
)
def test_bad_configurations_are_refused(env: dict[str, str], message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        load_config(env)


@pytest.mark.parametrize("word", ["SKIP", "DISABLE", "INSECURE", "BYPASS", "NO_VERIFY", "DEBUG"])
def test_no_setting_can_switch_a_check_off(word: str) -> None:
    assert not [name for name in KNOWN_VARIABLES if word in name]
