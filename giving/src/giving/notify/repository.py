# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every SQL statement notify runs, in one place (decision D4).

Notify is the only writer of ``outbox_emails`` and ``statements`` (package contracts). It
**reads** a few other tables whose writers offer no reading function in a frozen contract:
``tenants`` (its own row, decision D31), ``users`` and ``user_roles`` (an officer's or user's
sealed address), ``schedules`` (what a confirmation describes), ``login_tokens`` (whose a
sign-in link is), ``givers`` (who gets a statement) and ``audit_log`` (the chain head). It
never writes them. Every function takes the caller's ``tenant_tx``; row-level security keeps
each one inside that church.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Final
from uuid import UUID

from psycopg import sql

from giving.contracts.email import OutboxStatus, TemplateKind
from giving.contracts.ledger import Cadence, GiverStatus, ScheduleStatus
from giving.contracts.scheduler import ADVISORY_XACT_LOCK, LockName, lock_text_for_ref
from giving.core.errors import NotFound
from giving.core.ids import (
    AuthorizationId,
    FundId,
    GiverId,
    OutboxEmailId,
    PaymentMethodId,
    ScheduleId,
    StatementId,
    TenantId,
    UserId,
)
from giving.db.pool import Conn

# --- The church of this transaction ---------------------------------------------------------


def current_church(conn: Conn) -> TenantId:
    """The church of this ``tenant_tx``: the only ``tenants`` row it can see (D31). Anything
    else (no church set, or a ``service_tx``, which sees every church) is refused."""
    rows = conn.execute("select id from tenants limit 2").fetchall()
    if len(rows) != 1:
        raise NotFound("this is not one church's transaction")
    return TenantId(rows[0][0])


# --- Outbox ---------------------------------------------------------------------------------


def outbox_key_exists(conn: Conn, dedupe_key: str) -> bool:
    row = conn.execute(
        "select 1 from outbox_emails where dedupe_key = %s", (dedupe_key,)
    ).fetchone()
    return row is not None


def insert_outbox(
    conn: Conn,
    *,
    outbox_id: OutboxEmailId,
    row_mac: bytes,
    tenant_id: TenantId,
    kind: TemplateKind,
    template_version: str,
    recipient_sealed: bytes,
    params_sealed: bytes,
    dedupe_key: str,
    at: datetime,
    send_after: datetime,
) -> OutboxEmailId | None:
    """Insert one queued email; ``None`` if the key is already there (a repeat)."""
    row = conn.execute(
        "insert into outbox_emails (id, tenant_id, kind, template_version, recipient_sealed,"
        " params_sealed, dedupe_key, status, tries, created_at, send_after, row_mac)"
        " values (%s, %s, %s, %s, %s, %s, %s, 'queued', 0, %s, %s, %s)"
        " on conflict (tenant_id, dedupe_key) do nothing returning id",
        (
            outbox_id,
            tenant_id,
            kind.value,
            template_version,
            recipient_sealed,
            params_sealed,
            dedupe_key,
            at,
            send_after,
            row_mac,
        ),
    ).fetchone()
    return None if row is None else OutboxEmailId(row[0])


@dataclass(frozen=True, slots=True)
class OutboxRow:
    id: OutboxEmailId
    kind: TemplateKind
    template_version: str
    recipient_sealed: bytes
    params_sealed: bytes
    dedupe_key: str
    tries: int
    created_at: datetime
    row_mac: bytes | None = None


def claim_next_due(
    conn: Conn, *, now: datetime, kinds: frozenset[TemplateKind] | None = None
) -> OutboxRow | None:
    """The next queued email that is due (of ``kinds`` only, if given), locked for this
    transaction. Rows another worker holds are skipped, so two workers never send the same
    email at once."""
    wanted = None if kinds is None else sorted(k.value for k in kinds)
    row = conn.execute(
        "select id, kind, template_version, recipient_sealed, params_sealed, dedupe_key, tries,"
        " created_at, row_mac from outbox_emails where status = 'queued' and send_after <= %s"
        " and (%s::text[] is null or kind = any(%s::text[]))"
        " order by send_after, id limit 1 for update skip locked",
        (now, wanted, wanted),
    ).fetchone()
    if row is None:
        return None
    return OutboxRow(
        id=OutboxEmailId(row[0]),
        kind=TemplateKind(row[1]),
        template_version=str(row[2]),
        recipient_sealed=bytes(row[3]),
        params_sealed=bytes(row[4]),
        dedupe_key=str(row[5]),
        tries=int(row[6]),
        created_at=row[7],
        row_mac=None if row[8] is None else bytes(row[8]),
    )


@dataclass(frozen=True, slots=True)
class PrefixRow:
    """An outbox row and its delivery, as a change's alerts are checked
    (``Outbox.announced_at``)."""

    id: OutboxEmailId
    kind: TemplateKind
    template_version: str
    recipient_sealed: bytes
    params_sealed: bytes
    dedupe_key: str
    status: str
    error_code: str | None
    row_mac: bytes | None
    sent_at: datetime | None
    delivery_mac: bytes | None


def rows_with_prefix(conn: Conn, prefix: str) -> list[PrefixRow]:
    """Every officer alert whose key starts ``prefix``, with its delivery if any."""
    found = conn.execute(
        "select o.id, o.kind, o.template_version, o.recipient_sealed, o.params_sealed,"
        " o.dedupe_key, o.status, o.last_error_code, o.row_mac, d.sent_at, d.row_mac"
        " from outbox_emails o left join outbox_deliveries d"
        " on d.tenant_id = o.tenant_id and d.outbox_id = o.id"
        " where o.kind = 'officer_alert' and left(o.dedupe_key, length(%s)) = %s"
        " order by o.created_at, o.dedupe_key",
        (prefix, prefix),
    ).fetchall()
    return [
        PrefixRow(
            OutboxEmailId(r[0]), TemplateKind(r[1]), str(r[2]), bytes(r[3]), bytes(r[4]),
            str(r[5]), str(r[6]), r[7], None if r[8] is None else bytes(r[8]), r[9],
            None if r[10] is None else bytes(r[10]),
        )
        for r in found
    ]  # fmt: skip


def finish_outbox(
    conn: Conn,
    outbox_id: OutboxEmailId,
    *,
    status: OutboxStatus,
    tries: int,
    error_code: str | None,
    sent_at: datetime | None,
    params_sealed: bytes | None,
    recipient_sealed: bytes | None = None,
) -> None:
    """Record the end of a sending (sent, failed or cancelled). ``params_sealed``, when
    given, replaces the parameters (a sign-in link's token is wiped this way);
    ``recipient_sealed``, when given, replaces the address of a **cancelled** row (an erased
    giver's is wiped this way; the database allows nothing else, migration 0003)."""
    conn.execute(
        "update outbox_emails set status = %s, tries = %s, last_error_code = %s, sent_at = %s,"
        " params_sealed = coalesce(%s, params_sealed),"
        " recipient_sealed = coalesce(%s, recipient_sealed) where id = %s and status = 'queued'",
        (status.value, tries, error_code, sent_at, params_sealed, recipient_sealed, outbox_id),
    )


def postpone_outbox(
    conn: Conn, outbox_id: OutboxEmailId, *, tries: int, error_code: str, send_after: datetime
) -> None:
    conn.execute(
        "update outbox_emails set tries = %s, last_error_code = %s, send_after = %s"
        " where id = %s and status = 'queued'",
        (tries, error_code, send_after, outbox_id),
    )


def keys_like(conn: Conn, base_key: str) -> list[tuple[str, OutboxStatus]]:
    """Every row whose key is ``base_key`` or ``base_key:<more>`` (an email queued again,
    or one per officer), with its status, in the order they were made."""
    rows = conn.execute(
        "select dedupe_key, status from outbox_emails"
        " where dedupe_key = %s or starts_with(dedupe_key, %s) order by created_at, dedupe_key",
        (base_key, f"{base_key}:"),
    ).fetchall()
    return [(str(r[0]), OutboxStatus(r[1])) for r in rows]


def officer_alert_rows(conn: Conn, *, limit: int) -> list[tuple[str, OutboxStatus, datetime]]:
    """``(dedupe key, status, created_at)`` of the newest officer alert rows, newest first,
    at most ``limit`` rows. Keys and statuses only: nothing sealed is read."""
    rows = conn.execute(
        "select dedupe_key, status, created_at from outbox_emails where kind = %s"
        " order by created_at desc, dedupe_key limit %s",
        (TemplateKind.OFFICER_ALERT.value, limit),
    ).fetchall()
    return [(str(r[0]), OutboxStatus(r[1]), r[2]) for r in rows]


def cancel_queued(conn: Conn, keys: list[str], *, error_code: str) -> int:
    """Cancel the queued rows with these keys that no worker holds now (``skip locked``: a
    row being sent is settled by its sender, which re-reads under the same lock). Their
    parameters are kept; a sign-in link's are wiped by ``wipe_params``."""
    rows = conn.execute(
        "select id from outbox_emails where dedupe_key = any(%s) and status = 'queued'"
        " for update skip locked",
        (keys,),
    ).fetchall()
    ids = [r[0] for r in rows]
    if ids:
        conn.execute(
            "update outbox_emails set status = 'cancelled', last_error_code = %s"
            " where id = any(%s)",
            (error_code, ids),
        )
    return len(ids)


@dataclass(frozen=True, slots=True)
class QueuedRow:
    id: OutboxEmailId
    kind: TemplateKind
    params_sealed: bytes


def queued_of_kinds(conn: Conn, kinds: frozenset[TemplateKind]) -> list[QueuedRow]:
    """Every queued row of these kinds that no worker holds now, locked."""
    rows = conn.execute(
        "select id, kind, params_sealed from outbox_emails"
        " where status = 'queued' and kind = any(%s) order by id for update skip locked",
        ([k.value for k in kinds],),
    ).fetchall()
    return [QueuedRow(OutboxEmailId(r[0]), TemplateKind(r[1]), bytes(r[2])) for r in rows]


def cancel_with_params(
    conn: Conn,
    outbox_id: OutboxEmailId,
    *,
    error_code: str,
    params_sealed: bytes,
    recipient_sealed: bytes | None = None,
) -> None:
    """Cancel a queued row, replacing its parameters (and, when given, wiping its address:
    an erased giver's, review N6)."""
    conn.execute(
        "update outbox_emails set status = 'cancelled', last_error_code = %s,"
        " params_sealed = %s, recipient_sealed = coalesce(%s, recipient_sealed)"
        " where id = %s and status = 'queued'",
        (error_code, params_sealed, recipient_sealed, outbox_id),
    )


_RESEALABLE: Final = {c: sql.Identifier(c) for c in ("params_sealed", "recipient_sealed")}
"""The outbox's two sealed columns a resealer may rewrite (only these names reach SQL)."""


def sealed_below_version(
    conn: Conn, column: str, version: int, limit: int, leave_out: list[OutboxEmailId]
) -> list[tuple[OutboxEmailId, bytes]]:
    """Rows whose ``column`` (``params_sealed`` or ``recipient_sealed``) was sealed under a
    key version below ``version``, but for ``leave_out``."""
    names = {"c": _RESEALABLE[column]}
    rows = conn.execute(
        sql.SQL(
            "select id, {c} from outbox_emails"
            " where (sealed_key_version({c}) < %s or get_byte({c}, 0) = 1)"
            " and not (id = any(%s)) order by id limit %s"
        ).format(**names),
        (version, leave_out, limit),
    ).fetchall()
    return [(OutboxEmailId(r[0]), bytes(r[1])) for r in rows]


def swap_sealed(conn: Conn, column: str, outbox_id: OutboxEmailId, old: bytes, new: bytes) -> bool:
    """Replace ``column`` only if it is still ``old`` (compare and swap)."""
    names = {"c": _RESEALABLE[column]}
    row = conn.execute(
        sql.SQL("update outbox_emails set {c} = %s where id = %s and {c} = %s returning id").format(
            **names
        ),
        (new, outbox_id, old),
    ).fetchone()
    return row is not None


# --- Recipients -----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class UserRow:
    id: UserId
    identity_sealed: bytes
    status: str


def get_user(conn: Conn, user_id: UserId) -> UserRow:
    row = conn.execute(
        "select id, identity_sealed, status from users where id = %s", (user_id,)
    ).fetchone()
    if row is None:
        raise NotFound("no such user")
    return UserRow(UserId(row[0]), bytes(row[1]), str(row[2]))


def find_user(conn: Conn, user_id: UserId) -> UserRow | None:
    row = conn.execute(
        "select id, identity_sealed, status from users where id = %s", (user_id,)
    ).fetchone()
    return None if row is None else UserRow(UserId(row[0]), bytes(row[1]), str(row[2]))


def active_officers(conn: Conn) -> list[UserRow]:
    """Every active user holding the officer role, in a fixed order."""
    rows = conn.execute(
        "select u.id, u.identity_sealed, u.status from users u"
        " join user_roles r on r.tenant_id = u.tenant_id and r.user_id = u.id"
        " where r.role = 'officer' and u.status = 'active' order by u.id"
    ).fetchall()
    return [UserRow(UserId(r[0]), bytes(r[1]), str(r[2])) for r in rows]


def audit_sealed_count(conn: Conn) -> int:
    """How many of the church's entries carry a MAC, as its anchor counts them (migration
    0012; 0 before the first)."""
    row = conn.execute("select mac_count from audit_anchors").fetchone()
    return 0 if row is None else int(row[0])


def unconfirmed_gifts_in_year(conn: Conn, giver_id: GiverId, year: int) -> int:
    """How many succeeded gifts dated in ``year`` were given under this giver's address and
    are still waiting for its owner to confirm them (migration 0011 ``gift_claim_status``):
    they are not on the statement, which says so (CONFIRM N5)."""
    ((count,),) = conn.execute(
        "select count(*) from gifts g where g.giver_id = %s and g.status = 'succeeded'"
        " and extract(year from g.effective_date) = %s"
        " and gift_claim_status(g.id) = 'unconfirmed'",
        (giver_id, year),
    ).fetchall()
    return int(count)


def recently_removed_officers(conn: Conn) -> list[UserRow]:
    """Every user an officer removal (or an officer's own leaving) took the officer role or
    the account from in the last 30 days, by the database's clock (migration 0012)."""
    rows = conn.execute(
        "select u.id, u.identity_sealed, u.status from users u"
        " where u.id in (select recently_removed_officers()) order by u.id"
    ).fetchall()
    return [UserRow(UserId(r[0]), bytes(r[1]), str(r[2])) for r in rows]


def login_token_owner(conn: Conn, login_token_id: UUID) -> tuple[GiverId | None, UserId | None]:
    row = conn.execute(
        "select giver_id, user_id from login_tokens where id = %s", (login_token_id,)
    ).fetchone()
    if row is None:
        raise NotFound("no such sign-in token")
    return (
        None if row[0] is None else GiverId(row[0]),
        None if row[1] is None else UserId(row[1]),
    )


# --- Schedules (read only; P06 writes them) -------------------------------------------------


@dataclass(frozen=True, slots=True)
class ScheduleRow:
    id: ScheduleId
    giver_id: GiverId
    fund_id: FundId
    amount_cents: int
    fee_cover_cents: int
    cadence: Cadence
    anchor_weekday: int | None
    anchor_day_1: int | None
    anchor_day_2: int | None
    start_date: date
    next_due_date: date | None
    status: ScheduleStatus
    authorization_id: AuthorizationId | None
    payment_method_id: PaymentMethodId | None


def get_schedule(conn: Conn, schedule_id: UUID) -> ScheduleRow:
    row = conn.execute(
        "select id, giver_id, fund_id, amount_cents, fee_cover_cents, cadence, anchor_weekday,"
        " anchor_day_1, anchor_day_2, start_date, next_due_date, status, authorization_id,"
        " payment_method_id from schedules where id = %s",
        (schedule_id,),
    ).fetchone()
    if row is None:
        raise NotFound("no such schedule")
    return ScheduleRow(
        id=ScheduleId(row[0]),
        giver_id=GiverId(row[1]),
        fund_id=FundId(row[2]),
        amount_cents=int(row[3]),
        fee_cover_cents=int(row[4]),
        cadence=Cadence(row[5]),
        anchor_weekday=row[6],
        anchor_day_1=row[7],
        anchor_day_2=row[8],
        start_date=row[9],
        next_due_date=row[10],
        status=ScheduleStatus(row[11]),
        authorization_id=None if row[12] is None else AuthorizationId(row[12]),
        payment_method_id=None if row[13] is None else PaymentMethodId(row[13]),
    )


# --- Givers (read only; P02 writes them) ----------------------------------------------------


def givers_with_status(conn: Conn) -> list[tuple[GiverId, GiverStatus]]:
    """Every giver of the church, in a fixed order (for the year-end run)."""
    rows = conn.execute("select id, status from givers order by id").fetchall()
    return [(GiverId(r[0]), GiverStatus(r[1])) for r in rows]


# --- Statements -----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StatementRecord:
    id: StatementId
    giver_id: GiverId
    year: int
    version: int
    total_cents: int
    content_sha256: bytes
    content_sealed: bytes
    created_at: datetime
    sent_at: datetime | None
    delivery: str | None


def _statement(row: tuple[object, ...]) -> StatementRecord:
    return StatementRecord(
        id=StatementId(row[0]),  # type: ignore[arg-type]
        giver_id=GiverId(row[1]),  # type: ignore[arg-type]
        year=int(row[2]),  # type: ignore[call-overload]
        version=int(row[3]),  # type: ignore[call-overload]
        total_cents=int(row[4]),  # type: ignore[call-overload]
        content_sha256=bytes(row[5]),  # type: ignore[call-overload]
        content_sealed=bytes(row[6]),  # type: ignore[call-overload]
        created_at=row[7],  # type: ignore[arg-type]
        sent_at=row[8],  # type: ignore[arg-type]
        delivery=None if row[9] is None else str(row[9]),
    )


def statement_versions(conn: Conn, giver_id: GiverId, year: int) -> list[StatementRecord]:
    """Every version of one giver's statement for one year, oldest first. Locks them, so two
    runs for the same giver and year take turns."""
    rows = conn.execute(
        "select id, giver_id, year, version, total_cents, content_sha256, content_sealed,"
        " created_at, sent_at, delivery from statements"
        " where giver_id = %s and year = %s order by version for update",
        (giver_id, year),
    ).fetchall()
    return [_statement(r) for r in rows]


def get_statement(conn: Conn, statement_id: UUID) -> StatementRecord:
    row = conn.execute(
        "select id, giver_id, year, version, total_cents, content_sha256, content_sealed,"
        " created_at, sent_at, delivery from statements"
        " where id = %s",
        (statement_id,),
    ).fetchone()
    if row is None:
        raise NotFound("no such statement")
    return _statement(row)


def lock_statement(conn: Conn, tenant_id: TenantId, giver_id: GiverId, year: int) -> None:
    """``LockName.STATEMENT`` for one (giver, year) until this transaction ends (review N3):
    a re-make, a delivery and a print of the same year take turns."""
    ref = f"{giver_id}:{year}"
    conn.execute(ADVISORY_XACT_LOCK, (lock_text_for_ref(LockName.STATEMENT, tenant_id, ref),))


def statement_years(conn: Conn) -> list[int]:
    """Every year of this church that has statements, oldest first."""
    return [int(r[0]) for r in conn.execute("select distinct year from statements order by 1")]


def statements_for_giver(conn: Conn, giver_id: GiverId) -> list[StatementRecord]:
    rows = conn.execute(
        "select id, giver_id, year, version, total_cents, content_sha256, content_sealed,"
        " created_at, sent_at, delivery from statements"
        " where giver_id = %s order by year, version",
        (giver_id,),
    ).fetchall()
    return [_statement(r) for r in rows]


def insert_statement(
    conn: Conn,
    *,
    statement_id: StatementId,
    tenant_id: TenantId,
    giver_id: GiverId,
    year: int,
    version: int,
    total_cents: int,
    content_sha256: bytes,
    content_sealed: bytes,
    at: datetime,
) -> StatementId:
    (row,) = conn.execute(
        "insert into statements (id, tenant_id, giver_id, year, version, total_cents,"
        " content_sha256, content_sealed, created_at)"
        " values (%s, %s, %s, %s, %s, %s, %s, %s, %s) returning id",
        (
            statement_id,
            tenant_id,
            giver_id,
            year,
            version,
            total_cents,
            content_sha256,
            content_sealed,
            at,
        ),
    ).fetchall()
    return StatementId(row[0])


def mark_statement_sent(
    conn: Conn,
    statement_id: StatementId,
    *,
    at: datetime,
    delivery: str,
    outbox_id: OutboxEmailId | None,
) -> bool:
    """Record once how and when a statement went out. False if it already had."""
    row = conn.execute(
        "update statements set sent_at = %s, delivery = %s, outbox_email_id = %s"
        " where id = %s and sent_at is null returning id",
        (at, delivery, outbox_id, statement_id),
    ).fetchone()
    return row is not None


# --- The audit chain head (read only; P10 writes it) ---------------------------------------


def audit_head(conn: Conn) -> tuple[int, bytes] | None:
    row = conn.execute("select seq, hash from audit_log order by seq desc limit 1").fetchone()
    return None if row is None else (int(row[0]), bytes(row[1]))


@dataclass(frozen=True, slots=True)
class AuditEntryRow:
    seq: int
    action: str
    subject_kind: str
    subject_id: str
    data: str


def audit_entry(conn: Conn, seq: int) -> AuditEntryRow:
    row = conn.execute(
        "select seq, action, subject_kind, subject_id, data from audit_log where seq = %s",
        (seq,),
    ).fetchone()
    if row is None:
        raise NotFound("no such entry in the record")
    return AuditEntryRow(int(row[0]), str(row[1]), str(row[2]), str(row[3]), str(row[4]))
