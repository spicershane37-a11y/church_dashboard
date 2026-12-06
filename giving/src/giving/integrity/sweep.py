# SPDX-License-Identifier: AGPL-3.0-or-later
"""The daily integrity sweep (fix-integrity item 2): every protected row of one church,
checked whether or not anything used it today. A row that fails is handed to ``report``
(``Outbox.report_hostile``: recorded once and alerted to every officer and the contact
address). Rows that can no longer be used are left out (a session revoked or past its end, a
link used or past its end, an email no longer queued).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING, Final

from giving.integrity import changes as integrity_changes
from giving.integrity import recipients, rows

if TYPE_CHECKING:
    from giving.contracts.vault import KeyVault
    from giving.core.ids import TenantId
    from giving.db.pool import Conn

Report = Callable[["Conn", rows.Bound], None]

_SESSIONS: Final = (
    "select id, token_hash, subject_kind, giver_id, user_id, created_at, expires_at,"
    " code_confirmed_at, stepped_up_at, row_mac from sessions"
    " where revoked_at is null and expires_at > db_now()"
)
_LINKS: Final = (
    "select id, token_hash, purpose, giver_id, user_id, created_at, expires_at, row_mac"
    " from login_tokens where used_at is null and expires_at > db_now()"
)
_STOPS: Final = (
    "select id, token_mac, change_id, recipient, created_at, row_mac from stop_tokens"
    " where used_at is null"
)
_USERS: Final = "select id, status, row_mac from users"
_ROLES: Final = (
    "select user_id, role, granted_at, granted_by, effective_at, row_mac from user_roles"
)


def _bounds(conn: Conn) -> Iterator[tuple[rows.Bound, bytes | None]]:
    for sid, token, kind, giver, user, made, ends, confirmed, stepped, mac in conn.execute(
        _SESSIONS
    ):
        yield rows.session(
            sid, token_hash=bytes(token), subject_kind=str(kind), giver_id=giver, user_id=user,
            created_at=made, expires_at=ends, code_confirmed_at=confirmed,
            stepped_up_at=stepped,
        ), mac  # fmt: skip
    for lid, token, purpose, giver, user, made, ends, mac in conn.execute(_LINKS):
        yield rows.login_token(
            lid, token_hash=bytes(token), purpose=str(purpose), giver_id=giver, user_id=user,
            created_at=made, expires_at=ends,
        ), mac  # fmt: skip
    for tid, token, change, recipient, made, mac in conn.execute(_STOPS):
        yield rows.stop_token(
            tid, token_mac=bytes(token), change_id=change, recipient=str(recipient),
            created_at=made,
        ), mac  # fmt: skip
    for uid, status, mac in conn.execute(_USERS):
        yield rows.user(uid, status=str(status)), mac
    for uid, role, granted, by, effective, mac in conn.execute(_ROLES):
        yield (
            rows.role(uid, str(role), granted_at=granted, granted_by=by, effective_at=effective),
            mac,
        )
    for change in integrity_changes.all_changes(conn):
        yield integrity_changes.proposal(change), change.proposal_mac
        if change.approved_by is not None:
            yield integrity_changes.approval(change), change.approval_mac
        if change.applied_at is not None:
            yield integrity_changes.applied(change), change.applied_mac


def sweep(conn: Conn, tenant_id: TenantId, *, vault: KeyVault, report: Report) -> int:
    """Check every protected row of the church in ``conn`` (its ``tenant_tx``); returns how
    many failed. The contact address is checked too (``recipients.contact_now``)."""
    failed = 0
    for bound, stored in list(_bounds(conn)):
        if not rows.checks(conn, tenant_id, bound, stored, vault=vault):
            report(conn, bound)
            failed += 1
    try:
        recipients.contact_now(conn, tenant_id, vault=vault)
    except recipients.Hostile as found:
        report(conn, found.bound)
        failed += 1
    return failed
