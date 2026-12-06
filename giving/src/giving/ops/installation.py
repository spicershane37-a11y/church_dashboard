# SPDX-License-Identifier: AGPL-3.0-or-later
"""Practice or real, decided once per database (hardening fix B item 3; migration 0010).

The first program to open a database records in ``installation`` whether it runs in practice
mode (``GIVING_ENVIRONMENT=trial``) or not. From then on ``check_installation`` refuses, at
the start of every command and of the web process (``ops.compose.open_services``), a
practice database opened by a real program and a real database opened in practice mode:
pretend gifts can never be mixed with real churches' records, nor real records shown with
the pretend processor. The row is never changed (append-only, service scope).
"""

from __future__ import annotations

from datetime import datetime
from typing import Final

from giving.core.errors import ConfigError
from giving.db.pool import Pool
from giving.db.tx import service_tx

TRIAL: Final = "trial"
REAL: Final = "real"


class WrongInstallation(ConfigError):  # noqa: N818 - reads as a sentence
    """The database is a practice one and the program a real one, or the reverse."""


def check_installation(pool: Pool, *, trial: bool, at: datetime) -> str:
    """Record this database's mode if it has none, else refuse a different one. Returns the
    database's mode."""
    mine = TRIAL if trial else REAL
    with service_tx(pool) as conn:
        conn.execute(
            "insert into installation (id, mode, recorded_at) values (1, %s, %s)"
            " on conflict (id) do nothing",
            (mine, at),
        )
        row = conn.execute("select mode from installation where id = 1").fetchone()
    recorded = str(row[0]) if row else mine
    if recorded != mine:
        if recorded == TRIAL:
            raise WrongInstallation(
                "this database is a practice (trial) database: it can be opened only with"
                " GIVING_ENVIRONMENT=trial, never by a real program"
            )
        raise WrongInstallation(
            "this database is a real one: practice mode (GIVING_ENVIRONMENT=trial) cannot"
            " open it; make a new database for practice"
        )
    return recorded
