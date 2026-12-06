# SPDX-License-Identifier: AGPL-3.0-or-later
"""The daily integrity sweep (fix-integrity item 2): every protected row of one church,
checked whether or not anything used it today. A row that fails is handed to ``report``
(``Outbox.report_hostile``: recorded once and alerted to every officer and the contact
address). Since migration 0015 also the privacy policy and its proposals, what migrations
listed, and the rows checked only where they are used (emails still queued, deliveries,
activations, integrity events). Rows that can no longer be used are left out (a session
revoked or past its end, a link used or past its end, an email no longer queued).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING, Final

from giving.contracts.vault import Sealed, SealPurpose, place
from giving.core.errors import GivingError
from giving.integrity import changes as integrity_changes
from giving.integrity import manifest, recipients, rows
from giving.integrity import policy as integrity_policy
from giving.vault.sealing import open_sealed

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
_LISTED_ACCOUNTS: Final = "select account_id, account_ref, row_mac from accounts_before_0012"
_LISTED_SEALED: Final = "select tbl, col, row_ref, digest, row_mac from sealed_before_0013"
_QUEUED: Final = (
    "select id, kind, template_version, dedupe_key, recipient_sealed, params_sealed, row_mac"
    " from outbox_emails where status = 'queued'"
)
_DELIVERIES: Final = (
    "select d.outbox_id, o.row_mac, d.sent_at, d.row_mac from outbox_deliveries d"
    " left join outbox_emails o on o.tenant_id = d.tenant_id and o.id = d.outbox_id"
)
_ACTIVATIONS: Final = (
    "select id, account_id, account_ref, change_id, activated_at, row_mac from account_activations"
)
_EVENTS: Final = "select id, ref, purpose, seen_at, row_mac from integrity_events"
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
    # Migration 0015 (fix-integrity-2 item 2): the proposals of policy changes, and what
    # migrations listed.
    for proposal in integrity_policy.proposals(conn):
        yield from integrity_policy.steps(proposal)
    for account, ref, mac in conn.execute(_LISTED_ACCOUNTS):
        yield rows.listed_account(account, account_ref=ref), mac
    for table, column, ref, digest, mac in conn.execute(_LISTED_SEALED):
        yield rows.listed_sealed(table, column, ref, digest=bytes(digest)), mac


def _evidence(
    conn: Conn, tenant_id: TenantId, vault: KeyVault
) -> Iterator[tuple[rows.Bound, bytes | None]]:
    """The rows the program checks only where it uses them (fix-integrity-2 item 4): every
    email still queued (the sender checks it before sending), every delivery record (the
    job's proof that an alert was sent), every activation (checked before money moves),
    every integrity event."""
    for oid, kind, version, key, recipient, params, mac in conn.execute(_QUEUED):
        try:
            address, raw = (
                open_sealed(Sealed.decode(bytes(value)), tenant_id=tenant_id, purpose=purpose,
                            vault=vault, conn=conn, bind=place(purpose, oid)).decode()
                for value, purpose in ((recipient, SealPurpose.OUTBOX_RECIPIENT),
                                       (params, SealPurpose.OUTBOX_PARAMS))
            )  # fmt: skip
        except (GivingError, ValueError):
            address = raw = ""  # a value that does not open: the MAC below does not check
        yield rows.outbox(oid, kind=str(kind), template_version=str(version),
                          dedupe_key=str(key), address=address, params_json=raw), mac  # fmt: skip
    for oid, outbox_mac, sent_at, mac in conn.execute(_DELIVERIES):
        yield rows.delivery(oid, outbox_mac=bytes(outbox_mac or b""), sent_at=sent_at), mac
    for aid, account, ref, change, when, mac in conn.execute(_ACTIVATIONS):
        yield rows.activation(aid, account_id=account, account_ref=ref, change_id=change,
                              activated_at=when), mac  # fmt: skip
    for eid, ref, purpose, seen_at, mac in conn.execute(_EVENTS):
        yield rows.set_aside(eid, ref=str(ref), purpose=str(purpose), seen_at=seen_at), mac


def _record_rules(conn: Conn, tenant_id: TenantId) -> Iterator[tuple[rows.Bound, bytes | None]]:
    for table in ("audit_rules_from", "audit_all_macs_from"):
        found = conn.execute(f"select from_seq, row_mac from {table}").fetchone()  # noqa: S608  # nosec B608 - two fixed names
        if found is not None:
            yield rows.record_rules(tenant_id, table=table, from_seq=int(found[0])), found[1]


def sweep(conn: Conn, tenant_id: TenantId, *, vault: KeyVault, report: Report) -> int:
    """Check every protected row of the church in ``conn`` (its ``tenant_tx``); returns how
    many failed. The contact address is checked too (``recipients.contact_now``)."""
    failed = 0
    for bound, stored in [
        *_bounds(conn),
        *_record_rules(conn, tenant_id),
        *_evidence(conn, tenant_id, vault),
    ]:
        if not rows.checks(conn, tenant_id, bound, stored, vault=vault):
            report(conn, bound)
            failed += 1
    try:
        recipients.contact_now(conn, tenant_id, vault=vault)
    except recipients.Hostile as found:
        report(conn, found.bound)
        failed += 1
    policy = integrity_policy.stored_policy(conn, tenant_id, vault=vault)
    if policy is not None:
        report(conn, policy)
        failed += 1
    try:  # the protected state as a whole (fix-integrity-2 item 5)
        manifest.verify(conn, tenant_id, vault=vault)
    except manifest.Broken as broken:
        report(conn, broken.bound)
        failed += 1
    return failed
