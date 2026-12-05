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
)
_SETTINGS_LIST: Final = sql.SQL(", ").join(map(sql.Identifier, SETTINGS_COLUMNS))
UPDATABLE_SETTINGS: Final = frozenset(
    {"time_zone", "profile", "policy", "features", "fee_rates", "limits"}
    | {"giving_enabled", "recurring_paused"}
)

type Row = tuple[Any, ...]


def is_service(conn: Conn) -> bool:
    return bool(conn.execute("select app_is_service()").fetchall()[0][0])


def own_tenant(conn: Conn) -> Row | None:
    return conn.execute(
        "select id, slug, display_name, status, created_at from tenants where id = app_tenant_id()"
    ).fetchone()


def own_status(conn: Conn) -> str | None:
    row = conn.execute("select status from tenants where id = app_tenant_id()").fetchone()
    return None if row is None else str(row[0])


def tenant_by_slug(conn: Conn, slug: str) -> Row | None:
    return conn.execute(
        "select id, slug, display_name, status, created_at from tenants where slug = %s",
        (slug,),
    ).fetchone()


def active_tenant_ids(conn: Conn) -> list[Any]:
    rows = conn.execute(
        "select id from tenants where status = 'active' order by created_at, id"
    ).fetchall()
    return [row[0] for row in rows]


def settings(conn: Conn) -> Row | None:
    query = sql.SQL("select {} from tenant_settings").format(_SETTINGS_LIST)
    return conn.execute(query).fetchone()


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
    names = sorted(values)
    assignments = sql.SQL(", ").join(
        sql.SQL("{} = %s").format(sql.Identifier(name)) for name in [*names, "updated_at"]
    )
    query = sql.SQL("update tenant_settings set {} returning {}").format(
        assignments, _SETTINGS_LIST
    )
    params = [_adapt(values[name]) for name in names]
    with conn.transaction():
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


STATUS_LOCK: Final = "giving.tenant_status"
"""Advisory lock name (``<name>:<tenant uuid>``, like ``contracts.scheduler.lock_text``),
held to the end of the transaction by every ``Tenancy.set_status``."""


def lock_status(conn: Conn, tenant_id: TenantId) -> None:
    conn.execute(
        "select pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"{STATUS_LOCK}:{tenant_id}",)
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
