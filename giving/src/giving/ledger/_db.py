# SPDX-License-Identifier: AGPL-3.0-or-later
"""Small database helpers for the ledger: which church this transaction is for, and how
the database's refusals become the program's errors.

Every write the database might refuse runs in a savepoint (``refusals``), so a refusal
rolls back only that write and the caller's ``tenant_tx`` stays usable: a caller that
catches ``Conflict`` can carry on, for example to record an unmatched payment instead.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Final

from psycopg import errors

from giving.core.errors import Conflict, DatabaseError, InvalidInput, NotFound
from giving.core.ids import TenantId
from giving.db.pool import Conn

# The one statement outside repository.py: the ledger's own church (see church_of).
CHURCH_OF: Final = "select id from tenants where not app_is_service()"


def church_of(conn: Conn) -> TenantId:
    """The church of this ``tenant_tx``.

    A church's own transaction sees exactly its own ``tenants`` row (decision D31), so the
    answer comes from row-level security, not from anything the caller passes. Anything else
    is refused: no church set (no row), or a service transaction, which sees every church
    and so, on a deployment with one church, would otherwise pass for that church's own
    (review ledger L5).
    """
    rows = conn.execute(CHURCH_OF).fetchall()
    if len(rows) != 1:
        raise DatabaseError("the ledger runs only inside one church's transaction")
    return TenantId(rows[0][0])


def returned[T](row: T | None) -> T:
    """The row a statement that always returns one returned (``returning``, an aggregate,
    or a row this transaction has locked). ``None`` would mean the database broke its own
    promise, so it is an error, not a value."""
    if row is None:
        raise DatabaseError("the database returned no row where one was certain")
    return row


def require_aware(instant: datetime, name: str) -> datetime:
    """Refuse a naive time: the database would read it in the server's zone."""
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise InvalidInput(f"{name} must be timezone-aware")
    return instant


@contextmanager
def refusals(what: str) -> Iterator[None]:
    """Run the block in a savepoint and turn the database's refusals into our errors.

    A missing or another church's row (a foreign key) is ``NotFound``; a uniqueness rule or
    a trigger's rule is ``Conflict``; a column check is ``InvalidInput``. The messages say
    what was refused, never the values involved.
    """
    message = f"the database refused {what}"
    try:
        yield
    except errors.ForeignKeyViolation as exc:
        raise NotFound(message) from exc
    except (errors.UniqueViolation, errors.RaiseException) as exc:
        raise Conflict(message) from exc
    except (errors.CheckViolation, errors.NotNullViolation) as exc:
        raise InvalidInput(message) from exc


@contextmanager
def savepoint(conn: Conn, what: str) -> Iterator[None]:
    """``refusals`` around a savepoint of the caller's transaction."""
    with refusals(what), conn.transaction():
        yield
