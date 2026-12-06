# SPDX-License-Identifier: AGPL-3.0-or-later
"""The operator's commands, as functions the command line (``ops.cli``) calls and tests call
directly. The operator has no web login (decision D22): every operator action is one of
these, and each one that touches a church is written to **that church's** audit log by the
operator's principal (``operator.access``, with the command's name and the tables it
touched; S15), in the same transaction as the change where there is one.

* ``setup_database``: once, with a superuser login: the two roles (passwords from the two
  program logins), the database named in them, hardened, then every migration
  (``db.bootstrap``; ``docs/self-host/install.md``).
* ``migrate``: apply the pending migrations as ``giving_owner``.
* ``create_church``: a new ``pending`` church with its first data keys (decision 26).
* ``invite_officer``: the church's first user, invited through P09 (sealed name and
  address) and made officer through P10's ``Roles`` (``role.granted``). The officer then
  asks for a sign-in link on the church's page and enrols an authenticator.
* ``rotate_seal_key``: a new seal key, then every package's resealer until nothing is left
  under the old key (``vault.rotation``). ``resume=True`` only re-seals: run it after an
  interruption; progress is the data itself, so it carries on where it stopped.
* ``rotate_index_key``: a new blind-index key, every index recomputed, in one transaction.
* ``rewrap_keys``: the church's data keys re-wrapped under the newest master key, so an old
  master key can be dropped (``vault.keys.rewrap_church_keys``).
* ``verify_audit``: walk the church's whole chain.
* ``reset_authenticator``: the operator's reset of a church's only officer (decision 23;
  P09 notifies the church's contact address).
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import unquote, urlsplit

from psycopg import Connection
from psycopg.conninfo import make_conninfo

from giving.audit.verify import Verification, verify_chain
from giving.contracts.audit import JsonValue, SubjectRef
from giving.contracts.authz import Role
from giving.core.errors import ConfigError, NotFound, PermissionDenied
from giving.db import service_tx, tenant_tx
from giving.db.bootstrap import (
    APP_ROLE,
    OWNER_ROLE,
    create_database,
    ensure_backup_role,
    ensure_roles,
    grant_backup_reads,
    harden_database,
)
from giving.db.migrate import MIGRATIONS_DIR, migrate
from giving.ops.repository import ChurchUser, church_users
from giving.ops.switches import operator
from giving.vault.keys import rewrap_church_keys
from giving.vault.rotation import ColumnStatus, reseal_all, rotate_index_key
from giving.vault.rotation import rotate_seal_key as new_seal_key

if TYPE_CHECKING:
    from datetime import datetime
    from pathlib import Path

    from giving.contracts.tenancy import TenantRecord
    from giving.core.clock import Clock
    from giving.core.ids import PayoutId, TenantId, UserId
    from giving.db.pool import Conn
    from giving.ops.compose import Services
    from giving.ops.settings import Settings

ACCESS = "operator.access"


def _record(s: Services, conn: Conn, tenant_id: TenantId, command: str, tables: list[str]) -> int:
    """The ``operator.access`` entry of a command, in the church's own log."""
    data: dict[str, JsonValue] = {"command": command, "tables": list(tables)}
    return s.audit(
        conn,
        actor=operator(tenant_id),
        action=ACCESS,
        subject=SubjectRef(kind="church", id=str(tenant_id)),
        data=data,
        occurred_at=s.clock.now(),
        vault=s.vault,
    )


def run_migrations(settings: Settings, clock: Clock, directory: Path = MIGRATIONS_DIR) -> list[int]:
    """Apply every pending migration; the versions applied. Needs the owner login."""
    owner = settings.config.owner_database_url
    if owner is None:
        raise ConfigError("GIVING_OWNER_DATABASE_URL is required to migrate")
    return migrate(owner, clock, directory)


def setup_database(
    settings: Settings, admin_url: str, clock: Clock, directory: Path = MIGRATIONS_DIR
) -> list[int]:
    """Make (or reset) the two roles with the passwords in the program's two logins, create
    the database they name if it is missing, harden it, and migrate. With
    ``GIVING_BACKUP_DATABASE_URL`` set, also make (or reset) the read-only backup login
    ``giving_backup`` and let it read every table (``db.bootstrap``; fix B item 1). Run
    again, it changes nothing but the passwords. Returns the migrations applied.

    It **resets** the passwords of roles that exist: run it only on the server it is meant
    for, never on a live server with a scratch copy's passwords (``restore`` makes no
    password at all)."""
    owner_url = settings.config.owner_database_url
    if owner_url is None:
        raise ConfigError("GIVING_OWNER_DATABASE_URL is required to set up the database")
    app, owner = urlsplit(settings.config.database_url), urlsplit(owner_url)
    name = app.path.strip("/")
    if owner.path.strip("/") != name:
        raise ConfigError("the two logins must name the same database")
    if (unquote(app.username or ""), unquote(owner.username or "")) != (APP_ROLE, OWNER_ROLE):
        raise ConfigError(f"the logins must be {APP_ROLE} and {OWNER_ROLE}")
    if not app.password or not owner.password:
        raise ConfigError("both logins need their passwords")
    backup_password: str | None = None
    if settings.backup_database_url is not None:
        backup = urlsplit(settings.backup_database_url)
        if backup.path.strip("/") != name:
            raise ConfigError("the backup login must name the same database")
        if not backup.password:
            raise ConfigError("the backup login needs its password")
        backup_password = unquote(backup.password)
    with Connection.connect(admin_url, autocommit=True) as admin:
        ensure_roles(
            admin, owner_password=unquote(owner.password), app_password=unquote(app.password)
        )
        found = admin.execute("select 1 from pg_database where datname = %s", (name,))
        if found.fetchone() is None:
            create_database(admin, name)
    with Connection.connect(make_conninfo(admin_url, dbname=name), autocommit=True) as admin:
        harden_database(admin)
    applied = migrate(owner_url, clock, directory)
    if backup_password is not None:
        with Connection.connect(admin_url, autocommit=True) as admin:
            ensure_backup_role(admin, password=backup_password)
        with Connection.connect(make_conninfo(admin_url, dbname=name), autocommit=True) as admin:
            grant_backup_reads(admin)
    return applied


def church_by_slug(s: Services, slug: str) -> TenantRecord:
    with service_tx(s.pool) as conn:
        record = s.tenancy.tenant_by_slug(conn, slug)
    if record is None:
        raise NotFound("no church has that address")
    return record


def create_church(s: Services, *, slug: str, display_name: str, time_zone: str) -> TenantId:
    at = s.clock.now()
    with service_tx(s.pool) as conn:
        tenant_id = s.tenancy.create_church(
            conn, slug=slug, display_name=display_name, time_zone=time_zone, at=at
        )
    with tenant_tx(s.pool, tenant_id) as conn:
        _record(s, conn, tenant_id, "create_church", ["tenants", "tenant_settings", "tenant_keys"])
    return tenant_id


def invite_officer(s: Services, tenant_id: TenantId, *, name: str, email: str) -> UserId:
    """Only for a church with **no active officer** (hardening fix A item 3; R2 F1, R3
    F3): officers invite officers themselves, from the people page. A new church's first
    officer takes effect at once. For a church that has had officers (recovery: the last one
    left or was disabled), the grant takes effect 72 hours later and the church's contact
    address is told at once, with a link that cancels it (``Roles.grant_role``,
    ``AlertCode.OFFICER_ADDED_BY_OPERATOR``); the database refuses anything sooner, and
    refuses the operator for a church that has an active officer."""
    at = s.clock.now()
    with tenant_tx(s.pool, tenant_id) as conn:
        if s.roles.active_officer_count(conn, at=at):
            raise PermissionDenied("the church has an officer: officers invite officers")
        user_id = s.auth.invite_user(conn, name=name, email=email, vault=s.vault, at=at)
        s.roles.grant_role(conn, user_id, Role.OFFICER, by=operator(tenant_id), at=at)
        _record(s, conn, tenant_id, "invite_officer", ["users", "user_roles"])
    return user_id


def rotate_seal_key(
    s: Services, tenant_id: TenantId, *, resume: bool = False
) -> list[ColumnStatus]:
    """Stage 1 (unless ``resume``), then stage 2 to the end; returns ``rotation_status``."""
    if not resume:
        with tenant_tx(s.pool, tenant_id) as conn:
            new_seal_key(conn, tenant_id, vault=s.vault, at=s.clock.now())
            _record(s, conn, tenant_id, "rotate_seal_key", ["tenant_keys"])
    return reseal_all(s.pool, tenant_id, vault=s.vault, resealers=s.resealers)


def rotate_index(s: Services, tenant_id: TenantId) -> int:
    with tenant_tx(s.pool, tenant_id) as conn:
        version = rotate_index_key(
            conn, tenant_id, vault=s.vault, reindexers=s.reindexers, at=s.clock.now()
        )
        _record(s, conn, tenant_id, "rotate_index_key", ["tenant_keys"])
    return version


def rewrap_keys(s: Services, tenant_id: TenantId) -> int:
    with tenant_tx(s.pool, tenant_id) as conn:
        done = rewrap_church_keys(conn, tenant_id, vault=s.vault, at=s.clock.now())
        _record(s, conn, tenant_id, "rewrap_keys", ["tenant_keys"])
    return done


def verify_audit(s: Services, tenant_id: TenantId) -> Verification:
    """The operator reads the church's whole record: that is itself written to it first
    (``operator.access``, fix A item 3), in its own committed transaction."""
    with tenant_tx(s.pool, tenant_id) as conn:
        _record(s, conn, tenant_id, "verify_audit", ["audit_log"])
    with tenant_tx(s.pool, tenant_id) as conn:
        return verify_chain(conn, tenant_id=tenant_id, vault=s.vault)


def record_checks(s: Services, tenant_id: TenantId) -> None:
    """``checks`` reads the church's books and set-aside items: written to its record
    first (fix A item 3)."""
    with tenant_tx(s.pool, tenant_id) as conn:
        _record(s, conn, tenant_id, "checks", ["gifts", "payouts", "stuck_items"])


def unmatched_payments(
    s: Services, tenant_id: TenantId
) -> list[tuple[datetime, str, PayoutId | None]]:
    """The church's payments waiting for its steward (fix A item 4), recorded first."""
    with tenant_tx(s.pool, tenant_id) as conn:
        _record(s, conn, tenant_id, "unmatched", ["unmatched_payments", "payout_lines"])
    with tenant_tx(s.pool, tenant_id) as conn:
        return s.reconciler.payments_to_explain(conn)


def list_users(s: Services, tenant_id: TenantId) -> list[ChurchUser]:
    """The church's users by id, status and roles, never a name (fix B item 7; R4 finding
    12): how the operator finds the id ``reset-authenticator`` needs. Recorded as
    ``operator.access`` in the church's log (S15)."""
    with tenant_tx(s.pool, tenant_id) as conn:
        users = church_users(conn)
        _record(s, conn, tenant_id, "list_users", ["users", "user_roles"])
    return users


def reset_authenticator(s: Services, tenant_id: TenantId, user_id: UserId) -> bool:
    """The reset (P09 refuses anyone but the church's only officer, alerts the officers and
    sends the operator notice; with the only officer reset, both go to the church's contact
    address). Returns whether the church has a contact address to tell: ``False`` means
    nobody but the officer's own mailbox can hear of it, and the command says so."""
    with tenant_tx(s.pool, tenant_id) as conn:
        s.auth.reset_authenticator(conn, user_id, by=operator(tenant_id), at=s.clock.now())
        _record(s, conn, tenant_id, "reset_authenticator", ["users", "sessions"])
        return s.tenancy.get_profile(conn).contact_email is not None
