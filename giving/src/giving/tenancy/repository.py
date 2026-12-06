# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every SQL statement of P01, in one place (decision D4: no ORM, explicit SQL).

Reads of ``tenants`` that mean "this transaction's church" say ``id = app_tenant_id()``: in
a church's own transaction that is its row, and in service scope it is no row at all, so a
call made in the wrong scope finds nothing instead of some other church.

Statements that the database may refuse run inside a savepoint (``conn.transaction()``), so
a refusal leaves the caller's transaction usable and the caller decides what to do.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any, Final

from psycopg import sql
from psycopg.types.json import Jsonb

from giving.contracts.scheduler import ADVISORY_XACT_LOCK, LockName, lock_text
from giving.core.ids import TenantId
from giving.db.pool import Conn

SETTINGS_COLUMNS: Final = (
    "tenant_id",
    "time_zone",
    "profile",
    "policy",
    "features",
    "fee_rates",
    "limits",
    "giving_enabled",
    "recurring_paused",
    "updated_at",
    "mail_paused",  # migration 0004
)
_SETTINGS_LIST: Final = sql.SQL(", ").join(map(sql.Identifier, SETTINGS_COLUMNS))
UPDATABLE_SETTINGS: Final = frozenset(
    {"time_zone", "profile", "policy", "features", "fee_rates", "limits"}
    | {"giving_enabled", "recurring_paused", "mail_paused"}
)

type Row = tuple[Any, ...]


def is_service(conn: Conn) -> bool:
    return bool(conn.execute("select app_is_service()").fetchall()[0][0])


def own_tenant(conn: Conn) -> Row | None:
    return conn.execute(
        "select id, slug, display_name, status, created_at from tenants where id = app_tenant_id()"
    ).fetchone()


def tenant_by_slug(conn: Conn, slug: str) -> Row | None:
    return conn.execute(
        "select id, slug, display_name, status, created_at from tenants where slug = %s",
        (slug,),
    ).fetchone()


def tenant_by_id(conn: Conn, tenant_id: TenantId) -> Row | None:
    return conn.execute(
        "select id, slug, display_name, status, created_at from tenants where id = %s",
        (tenant_id,),
    ).fetchone()


def church_ids_for_jobs(conn: Conn, *, charging: bool) -> list[Any]:
    """``charging``: ``active`` churches. Otherwise every church except a ``pending`` one
    that was never active (``activated_at``, stamped once by ``set_tenant_status`` the first
    time a church becomes active, migration 0004): such a church can have no money in
    flight."""
    where = "status = 'active'" if charging else "status <> 'pending' or activated_at is not null"
    rows = conn.execute(
        sql.SQL("select id from tenants where {} order by created_at, id").format(sql.SQL(where))
    ).fetchall()
    return [row[0] for row in rows]


def all_church_ids(conn: Conn) -> list[Any]:
    """Every church, oldest first (``TenancyApi.churches_for_mail``)."""
    rows = conn.execute("select id from tenants order by created_at, id").fetchall()
    return [row[0] for row in rows]


def settings(conn: Conn) -> Row | None:
    query = sql.SQL("select {} from tenant_settings").format(_SETTINGS_LIST)
    return conn.execute(query).fetchone()


def settings_and_status_for_share(conn: Conn) -> Row | None:
    """The church's settings row, locked ``for share`` to the end of the transaction, and its
    status (review T7). A change to the church's switches waits for the transaction that
    passed the gate; the church's row (``tenants``) cannot be locked by ``giving_app``, so a
    status change is guarded by the status lock instead (``set_status``)."""
    query = sql.SQL(
        "select {}, t.status from tenant_settings s join tenants t on t.id = s.tenant_id"
        " where t.id = app_tenant_id() for share of s"
    ).format(sql.SQL(", ").join(sql.Identifier("s", name) for name in SETTINGS_COLUMNS))
    return conn.execute(query).fetchone()


def has_succeeded_gift(conn: Conn) -> bool:
    """Whether this church has any succeeded gift (``succeeded`` is final; review T9)."""
    row = conn.execute("select exists (select 1 from gifts where status = 'succeeded')")
    return bool(row.fetchall()[0][0])


def profile(conn: Conn) -> Row | None:
    return conn.execute("select profile from tenant_settings").fetchone()


def policy(conn: Conn) -> Row | None:
    return conn.execute("select policy from tenant_settings").fetchone()


def switch_rows(conn: Conn) -> list[tuple[str, bool]]:
    rows = conn.execute("select name, is_off from service_switches").fetchall()
    return [(str(name), bool(is_off)) for name, is_off in rows]


def time_zone_known(conn: Conn, name: str) -> bool:
    return bool(conn.execute("select valid_time_zone(%s)", (name,)).fetchall()[0][0])


def update_settings(conn: Conn, values: Mapping[str, object], at: datetime) -> Row | None:
    """Set the named columns (each already checked) and ``updated_at``; return the row."""
    unknown = set(values) - UPDATABLE_SETTINGS
    if unknown:
        raise ValueError(sorted(unknown))
    columns = dict(values)
    policy = columns.pop("policy", None)
    with conn.transaction():
        if policy is not None:
            # Migration 0009 (hardening fix A, review R2 F2): the program's login cannot write
            # the policy column; policy_set does, and refuses a change that needs a second
            # officer (that goes through policy_propose / policy_decide).
            conn.execute("select policy_set(%s, %s)", (_adapt(policy), at))
        return _update_columns(conn, columns, at)


def _update_columns(conn: Conn, values: Mapping[str, object], at: datetime) -> Row | None:
    names = sorted(values)
    assignments = sql.SQL(", ").join(
        sql.SQL("{} = %s").format(sql.Identifier(name)) for name in [*names, "updated_at"]
    )
    query = sql.SQL("update tenant_settings set {} returning {}").format(
        assignments, _SETTINGS_LIST
    )
    params = [_adapt(values[name]) for name in names]
    return conn.execute(query, (*params, at)).fetchone()


def create_tenant(
    conn: Conn,
    *,
    slug: str,
    display_name: str,
    time_zone: str,
    profile: Mapping[str, object],
    policy: Mapping[str, object],
    features: Mapping[str, object],
    fee_rates: Mapping[str, object],
    limits: Mapping[str, object],
    at: datetime,
) -> Any:
    with conn.transaction():
        rows = conn.execute(
            "select create_tenant(%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                slug,
                display_name,
                time_zone,
                Jsonb(dict(profile)),
                Jsonb(dict(policy)),
                Jsonb(dict(features)),
                Jsonb(dict(fee_rates)),
                Jsonb(dict(limits)),
                at,
            ),
        ).fetchall()
    return rows[0][0]


def lock_status(conn: Conn, tenant_id: TenantId) -> None:
    """``LockName.TENANT_STATUS`` for this church, held to the end of the transaction by
    every ``Tenancy.set_status``."""
    conn.execute(ADVISORY_XACT_LOCK, (lock_text(LockName.TENANT_STATUS, tenant_id),))


def add_first_church_keys(
    conn: Conn,
    tenant_id: TenantId,
    *,
    kek_id: str,
    kek_version: int,
    seal_wrapped: bytes,
    index_wrapped: bytes,
    at: datetime,
) -> None:
    with conn.transaction():
        conn.execute(
            "select add_first_church_keys(%s, %s, %s, %s, %s, %s)",
            (tenant_id, kek_id, kek_version, seal_wrapped, index_wrapped, at),
        )


def set_tenant_status(conn: Conn, tenant_id: TenantId, status: str, at: datetime) -> None:
    with conn.transaction():
        conn.execute("select set_tenant_status(%s, %s, %s)", (tenant_id, status, at))


def set_global_switch(
    conn: Conn, name: str, *, off: bool, reason: str, changed_by: str, at: datetime
) -> int:
    """Returns how many rows changed: 1 in service scope, 0 anywhere else (row security)."""
    with conn.transaction():
        cur = conn.execute(
            "update service_switches set is_off = %s, reason_code = %s, changed_at = %s,"
            " changed_by = %s where name = %s",
            (off, reason, at, changed_by, name),
        )
    return cur.rowcount


def _adapt(value: object) -> object:
    return Jsonb(value) if isinstance(value, dict) else value
