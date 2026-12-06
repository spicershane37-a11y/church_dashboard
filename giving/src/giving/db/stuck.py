# SPDX-License-Identifier: AGPL-3.0-or-later
"""``contracts.stuck.StuckItemsApi``: the one writer of ``stuck_items`` (R1, R2).

Shared by every package's loops (a Phase 0 area, like ``tenant_tx``), so that "one stuck item
never blocks the ones behind it" is counted and set aside the same way everywhere.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import TYPE_CHECKING, Final

from giving.contracts.stuck import SET_ASIDE_AFTER_TRIES, StuckItem, StuckKind, StuckState
from giving.core.errors import InvalidInput

if TYPE_CHECKING:
    from giving.db.pool import Conn

_ERROR_CODE: Final = re.compile(r"^[a-z][a-z0-9_.]{0,99}$")

_RECORD: Final = (
    "insert into stuck_items as s (tenant_id, kind, subject_id, tries, last_error_code,"
    " first_failed_at, last_failed_at) values (app_tenant_id(), %s, %s, 1, %s, %s, %s)"
    " on conflict (tenant_id, kind, subject_id) do update set"
    " tries = case when s.status = 'resolved' then 1 else s.tries + 1 end,"
    " status = case when s.status = 'resolved' then 'failing' else s.status end,"
    " resolved_at = null, set_aside_at = case when s.status = 'resolved' then null"
    " else s.set_aside_at end, last_error_code = excluded.last_error_code,"
    " last_failed_at = excluded.last_failed_at"
    " returning s.tries, s.status"
)
_SET_ASIDE: Final = (
    "update stuck_items set status = 'set_aside', set_aside_at = %s"
    " where kind = %s and subject_id = %s and status = 'failing'"
)
_IS_SET_ASIDE: Final = (
    "select 1 from stuck_items where kind = %s and subject_id = %s and status = 'set_aside'"
)
_RESOLVE: Final = (
    "update stuck_items set status = 'resolved', resolved_at = %s"
    " where kind = %s and subject_id = %s and status <> 'resolved'"
)
_SET_ASIDE_NOW: Final = (
    "insert into stuck_items as s (tenant_id, kind, subject_id, status, tries, last_error_code,"
    " first_failed_at, last_failed_at, set_aside_at)"
    " values (app_tenant_id(), %s, %s, 'set_aside', 1, %s, %s, %s, %s)"
    " on conflict (tenant_id, kind, subject_id) do update set"
    " status = 'set_aside', resolved_at = null, last_error_code = excluded.last_error_code,"
    " tries = case when s.status = 'resolved' then 1 else s.tries + 1 end,"
    " last_failed_at = greatest(s.last_failed_at, excluded.last_failed_at),"
    " set_aside_at = coalesce(case when s.status = 'set_aside' then s.set_aside_at end,"
    " excluded.set_aside_at)"
)
_SET_ASIDE_ITEMS: Final = (
    "select kind, subject_id, tries, last_error_code, first_failed_at, set_aside_at"
    " from stuck_items where status = 'set_aside' order by set_aside_at, id limit 500"
)


_DUE_AGAIN: Final = (
    "select subject_id from stuck_items where kind = %s and status = 'set_aside'"
    " and (last_error_code <> %s or last_failed_at <= %s)"
    " order by first_failed_at, subject_id limit 500"
)


class StuckItems:
    """``StuckItemsApi``. Every call runs in the caller's ``tenant_tx``."""

    def record_failure(
        self, conn: Conn, *, kind: StuckKind, subject_id: str, error_code: str, at: datetime
    ) -> StuckState:
        if not _ERROR_CODE.match(error_code):
            raise InvalidInput("an error code is lower-case words, never a message")
        row = conn.execute(_RECORD, (kind.value, subject_id, error_code, at, at)).fetchone()
        if row is None:  # pragma: no cover - the upsert always returns its row
            raise InvalidInput("the stuck item was not recorded")
        tries, status = int(row[0]), str(row[1])
        if status == "failing" and tries >= SET_ASIDE_AFTER_TRIES:
            conn.execute(_SET_ASIDE, (at, kind.value, subject_id))
            return StuckState(tries=tries, set_aside=True, newly_set_aside=True)
        return StuckState(tries=tries, set_aside=status == "set_aside", newly_set_aside=False)

    def is_set_aside(self, conn: Conn, *, kind: StuckKind, subject_id: str) -> bool:
        return conn.execute(_IS_SET_ASIDE, (kind.value, subject_id)).fetchone() is not None

    def resolve(self, conn: Conn, *, kind: StuckKind, subject_id: str, at: datetime) -> None:
        conn.execute(_RESOLVE, (at, kind.value, subject_id))

    def set_aside_now(
        self, conn: Conn, *, kind: StuckKind, subject_id: str, error_code: str, at: datetime
    ) -> bool:
        if not _ERROR_CODE.match(error_code):
            raise InvalidInput("an error code is lower-case words, never a message")
        was = conn.execute(
            "select status from stuck_items where kind = %s and subject_id = %s",
            (kind.value, subject_id),
        ).fetchone()
        conn.execute(_SET_ASIDE_NOW, (kind.value, subject_id, error_code, at, at, at))
        return was is None or was[0] != "set_aside"

    def set_aside_items(self, conn: Conn) -> list[StuckItem]:
        return [
            StuckItem(
                kind=StuckKind(row[0]),
                subject_id=str(row[1]),
                tries=int(row[2]),
                last_error_code=str(row[3]),
                first_failed_at=row[4],
                set_aside_at=row[5],
            )
            for row in conn.execute(_SET_ASIDE_ITEMS).fetchall()
        ]

    def due_again(
        self, conn: Conn, *, kind: StuckKind, retried_code: str, retried_before: datetime
    ) -> list[str]:
        if not _ERROR_CODE.match(retried_code):
            raise InvalidInput("an error code is lower-case words, never a message")
        rows = conn.execute(_DUE_AGAIN, (kind.value, retried_code, retried_before)).fetchall()
        return [str(row[0]) for row in rows]


stuck_items = StuckItems()
"""The shared instance every package uses."""
