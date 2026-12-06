# SPDX-License-Identifier: AGPL-3.0-or-later
"""Creating the roles and databases (giving.db.bootstrap)."""

from __future__ import annotations

import secrets

import pytest

from giving.core.errors import DatabaseError
from giving.db.bootstrap import (
    APP_ROLE,
    create_database,
    drop_database,
    ensure_backup_role,
    ensure_roles,
    restore_roles,
)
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


def test_the_backup_role_needs_a_password(admin_url: str) -> None:
    with admin_connect(admin_url) as admin, pytest.raises(DatabaseError, match="password"):
        ensure_backup_role(admin, password="")


def test_a_restore_makes_only_missing_roles_with_no_login_and_changes_none_that_exist(
    admin_url: str,
) -> None:
    """Fix B item 1 (R4 finding 2): restoring on a live server must not reset a live login.
    A missing role is made with no login and no password; an existing one is not touched."""
    name = f"giving_test_role_{secrets.token_hex(4)}"
    roles = ((APP_ROLE, False), (name, True))
    query = "select rolpassword, rolcanlogin from pg_authid where rolname = %s"
    with admin_connect(admin_url) as admin:
        before = admin.execute(query, (APP_ROLE,)).fetchone()
        try:
            assert restore_roles(admin, roles) == [name]
            assert restore_roles(admin, roles) == []
            made = admin.execute(
                "select rolcanlogin, rolpassword, rolbypassrls, rolsuper, rolinherit"
                " from pg_authid where rolname = %s",
                (name,),
            ).fetchone()
            assert made == (False, None, True, False, False)
            assert admin.execute(query, (APP_ROLE,)).fetchone() == before
        finally:
            admin.execute(f'drop role if exists "{name}"')
