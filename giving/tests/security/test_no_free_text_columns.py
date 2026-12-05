# SPDX-License-Identifier: AGPL-3.0-or-later
"""No plain-text column may hold a name, an email, an address or free text (decision D27;
review B3, B4).

A copy of the database must show no names (ENGINEERING-STANDARDS S8), and append-only
tables can never be cleaned afterwards. So any ``text`` column whose name suggests identity
or free words fails this test, unless it is on the list below with the reason it is safe.
Identity and free words are stored sealed (``bytea``) instead; "why" is stored as a code.
"""

from __future__ import annotations

import re

import psycopg

from tests.conftest import TestDatabase
from tests.integration.test_contracts_match_schema import VOCABULARIES

SUSPICIOUS = re.compile(r"name|email|note|reason|memo|description|text|body|address")

ALLOWED: dict[tuple[str, str], str] = {
    ("tenants", "display_name"): "the church's own public name; not a person",
    ("funds", "name"): "a fund's label, such as General Fund, shown to every giver",
    ("funds", "description"): "public words about a fund, shown to every giver; church-level",
    ("schema_migrations", "name"): "the file name of a migration",
}
"""Each entry: why this column cannot hold a person's identity or private words. Other
columns pass only when their CHECK constraint is a fixed list that equals a ``contracts``
enumeration (``VOCABULARIES``), such as every ``*reason_code``."""


def test_no_text_column_holds_identity_or_free_words(test_db: TestDatabase) -> None:
    with psycopg.Connection.connect(test_db.owner_url) as conn:
        columns = conn.execute(
            "select table_name, column_name from information_schema.columns"
            " where table_schema = 'public' and data_type in ('text', 'character varying',"
            " 'character', 'json', 'jsonb')"
        ).fetchall()
    offenders = []
    for table, column in columns:
        if not SUSPICIOUS.search(column) or (table, column) in ALLOWED:
            continue
        if (table, column) in VOCABULARIES:  # a CHECK list equal to a contracts enumeration
            continue
        offenders.append(f"{table}.{column}")
    assert offenders == []


def test_the_allow_list_names_real_columns(test_db: TestDatabase) -> None:
    with psycopg.Connection.connect(test_db.owner_url) as conn:
        real = set(
            conn.execute(
                "select table_name, column_name from information_schema.columns"
                " where table_schema = 'public'"
            ).fetchall()
        )
    assert set(ALLOWED) <= real
