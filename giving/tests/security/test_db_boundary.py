# SPDX-License-Identifier: AGPL-3.0-or-later
"""Only giving.db sets the church or the scope of a transaction (BUILD.md 4.2).

Anything else that set ``app.tenant_id`` or ``app.scope``, called ``set_config``, changed role
or turned row security off would be a way round church separation.
"""

from __future__ import annotations

import importlib
import pkgutil

import giving
from tests.security._scan import SRC, python_files, relative

FORBIDDEN = (
    "app.tenant_id",
    "app.scope",
    "set_config",
    "set role",
    "set session",
    "row_security",
    "session_replication_role",
    "create role",
    "alter role",
)
ALLOWED = {
    "src/giving/db/__init__.py",
    "src/giving/db/tx.py",
    "src/giving/db/bootstrap.py",  # creates the two roles, run once by an administrator
}


def test_only_the_db_package_sets_the_church_or_scope() -> None:
    offenders = [
        f"{relative(path)}: {pattern}"
        for path in python_files(SRC)
        if relative(path) not in ALLOWED
        for pattern in FORBIDDEN
        if pattern in path.read_text(encoding="utf-8").lower()
    ]
    assert offenders == []


def test_every_package_imports_cleanly() -> None:
    names = [m.name for m in pkgutil.walk_packages(giving.__path__, prefix="giving.")]
    for name in names:
        importlib.import_module(name)
    for package in ("tenancy", "vault", "givers", "ledger", "providers", "checkout",
                    "scheduler", "webhooks", "reconcile", "auth", "authz", "audit", "notify",
                    "web", "ops", "contracts", "core", "db"):  # fmt: skip
        assert f"giving.{package}" in names
