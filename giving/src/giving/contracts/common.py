# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shapes every package's list functions share: pagination (decision D25).

**Pagination is by keyset, never by offset.** Lists are ordered newest first by
``(created_at, id)``. A page asks for at most ``limit`` items after an opaque ``cursor``
(``None`` for the first page); the answer carries ``next_cursor`` (``None`` on the last
page). The cursor is ``encode_cursor(created_at, id)`` of the last item returned; the next
query is ``where (created_at, id) < (cursor.created_at, cursor.id) order by created_at desc,
id desc limit :limit``. Cursors hold no church id: every query runs in the church's own
``tenant_tx``, so a cursor from another church finds nothing.
"""

from __future__ import annotations

import base64
import binascii
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final

from giving.core.errors import InvalidInput

DEFAULT_PAGE_SIZE: Final = 50
MAX_PAGE_SIZE: Final = 200


@dataclass(frozen=True, slots=True)
class PageRequest:
    """Which page: up to ``limit`` items after ``cursor``."""

    cursor: str | None = None
    limit: int = DEFAULT_PAGE_SIZE

    def __post_init__(self) -> None:
        if isinstance(self.limit, bool) or not 1 <= self.limit <= MAX_PAGE_SIZE:
            raise InvalidInput("a page holds 1 to 200 items")
        if self.cursor is not None:
            decode_cursor(self.cursor)


@dataclass(frozen=True, slots=True)
class Page[T]:
    """One page of results, newest first, and the cursor for the next (``None``: no more)."""

    items: Sequence[T]
    next_cursor: str | None


@dataclass(frozen=True, slots=True)
class Cursor:
    created_at: datetime
    id: uuid.UUID


def encode_cursor(created_at: datetime, row_id: uuid.UUID) -> str:
    """The opaque cursor after the row ``(created_at, row_id)``."""
    if created_at.tzinfo is None or created_at.utcoffset() is None:
        raise InvalidInput("cursor times must be timezone-aware")
    text = f"{created_at.astimezone(UTC).isoformat()}|{row_id}"
    return base64.urlsafe_b64encode(text.encode("ascii")).decode("ascii")


def decode_cursor(cursor: str) -> Cursor:
    """Read a cursor made by ``encode_cursor``; anything else is ``InvalidInput``."""
    try:
        text = base64.urlsafe_b64decode(cursor.encode("ascii")).decode("ascii")
        when, _, ident = text.partition("|")
        created_at = datetime.fromisoformat(when)
        row_id = uuid.UUID(ident)
    except (ValueError, UnicodeError, binascii.Error) as exc:
        raise InvalidInput("not a page cursor") from exc
    if created_at.tzinfo is None:
        raise InvalidInput("not a page cursor")
    return Cursor(created_at=created_at, id=row_id)
