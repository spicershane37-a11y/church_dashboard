# SPDX-License-Identifier: AGPL-3.0-or-later
"""Creating the roles and databases (giving.db.bootstrap)."""

from __future__ import annotations

import pytest

from giving.core.errors import DatabaseError
from giving.db.bootstrap import create_database, drop_database, ensure_roles
from tests.conftest import admin_connect


def test_ensuring_the_roles_twice_is_harmless(
    admin_url: str, role_passwords: tuple[str, str]
) -> None:
    with admin_connect(admin_url) as admin:
        ensure_roles(admin, owner_password=role_passwords[0], app_password=role_passwords[1])
        ensure_roles(admin, owner_password=role_passwords[0], app_password=role_passwords[1])
        row = admin.execute(
            "select count(*) from pg_roles where rolname in ('giving_owner', 'giving_app')"
            " and not rolsuper and not rolbypassrls and rolcanlogin and not rolinherit"
        ).fetchone()
        assert row == (2,)


def test_a_role_needs_a_password(admin_url: str, role_passwords: tuple[str, str]) -> None:
    with admin_connect(admin_url) as admin, pytest.raises(DatabaseError, match="password"):
        ensure_roles(admin, owner_password=role_passwords[0], app_password="")


@pytest.mark.parametrize("name", ["Giving", "giving-test", "1giving", "giving; drop", ""])
def test_database_names_are_plain(admin_url: str, name: str) -> None:
    with admin_connect(admin_url) as admin:
        with pytest.raises(DatabaseError):
            create_database(admin, name)
        with pytest.raises(DatabaseError):
            drop_database(admin, name)
