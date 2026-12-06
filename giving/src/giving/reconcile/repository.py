# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every SQL statement of P08, in one place (decision D4).

Each function takes the caller's ``tenant_tx`` connection: row-level security limits every
statement to that church, so no query here names a church except to fill ``tenant_id`` on
insert. P08 writes only ``payouts``, ``payout_lines``, ``month_signoffs``, ``rate_check``,
``rate_check_payments`` and ``payout_status_changes``; it reads ``users``, ``gifts``,
``adjustments``, ``unmatched_payments``, ``provider_events``, whose writers are P09, P03 and
P07 (package-contracts rule 2). No statement reads the database clock: every time comes from
the caller.

Month sign-off's proof that a pull ran after the month ended is ``payout_pulls`` (one row per
account each time a pull read all its payouts; migration 0003, review F5). It replaced the
fix phase's stand-in, ``payouts.updated_at`` as "last seen by a pull", which could not
let a month with no payout at all be signed.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Final

from psycopg.rows import TupleRow
from psycopg.types.json import Jsonb

from giving.contracts.ledger import AdjustmentKind, GiftStatus
from giving.contracts.provider import (
    CardBrand,
    MethodKind,
    PayoutLine,
    PayoutLineCategory,
    PayoutStatus,
    PayoutSummary,
)
from giving.contracts.reasons import LineAcknowledgement, UnmatchedResolution
from giving.contracts.reconcile import DepositLine
from giving.contracts.settings import FeeRate
from giving.contracts.states import RateState, ReconcileStatus, UnmatchedStatus
from giving.core.errors import NotFound
from giving.core.ids import (
    AdjustmentId,
    FundId,
    GiftId,
    GiverId,
    PayoutId,
    PayoutLineId,
    ProviderAccountId,
    TenantId,
    UserId,
)
from giving.core.money import BasisPoints, Cents, SignedCents
from giving.db.pool import Conn
from giving.reconcile.matching import (
    NEVER_ARRIVED,
    AdjustmentFacts,
    FailedPayoutFacts,
    GiftFacts,
    PayoutVerdict,
    UnmatchedFacts,
)
from giving.reconcile.rate import RateRow


def is_this_church(conn: Conn, tenant_id: TenantId | None) -> bool:
    """Whether ``conn`` is ``tenant_id``'s own ``tenant_tx`` (row security shows a church's
    transaction its own ``tenants`` row only; never a service transaction)."""
    row = conn.execute(
        "select 1 from tenants where id = %s and not app_is_service()", (tenant_id,)
    ).fetchone()
    return row is not None


def user_is_active(conn: Conn, user_id: UserId) -> bool:
    row = conn.execute("select status from users where id = %s", (user_id,)).fetchone()
    return row is not None and row[0] == "active"


# --- Payouts ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StoredPayout:
    id: PayoutId
    provider_account_id: ProviderAccountId
    ref: str
    amount_cents: SignedCents
    arrival_date: date
    processor_status: PayoutStatus
    reconcile_status: ReconcileStatus
    mismatch_cents: SignedCents
    seen_at: datetime  # payouts.updated_at: when a pull or an acknowledgement last wrote it


_SELECT_PAYOUTS: Final = (
    "select id, provider_account_id, processor_payout_ref, amount_cents, arrival_date,"
    " processor_status, reconcile_status, mismatch_cents, updated_at from payouts"
)


def _payout(row: TupleRow) -> StoredPayout:
    return StoredPayout(
        id=PayoutId(row[0]),
        provider_account_id=ProviderAccountId(row[1]),
        ref=str(row[2]),
        amount_cents=SignedCents(int(row[3])),
        arrival_date=row[4],
        processor_status=PayoutStatus(row[5]),
        reconcile_status=ReconcileStatus(row[6]),
        mismatch_cents=SignedCents(int(row[7])),
        seen_at=row[8],
    )


def payout_by_ref(conn: Conn, ref: str) -> StoredPayout | None:
    row = conn.execute(_SELECT_PAYOUTS + " where processor_payout_ref = %s", (ref,)).fetchone()
    return None if row is None else _payout(row)


def payout_by_id(conn: Conn, payout_id: PayoutId) -> StoredPayout:
    row = conn.execute(_SELECT_PAYOUTS + " where id = %s", (payout_id,)).fetchone()
    if row is None:
        raise NotFound("no such payout")
    return _payout(row)


def insert_payout(
    conn: Conn,
    tenant_id: TenantId,
    account_id: ProviderAccountId,
    summary: PayoutSummary,
    *,
    at: datetime,
) -> PayoutId:
    # "returning" gives exactly one row; unpacking says so without an assert.
    (row,) = conn.execute(
        "insert into payouts (tenant_id, provider_account_id, processor_payout_ref,"
        " amount_cents, arrival_date, processor_status, created_at, updated_at)"
        " values (%s, %s, %s, %s, %s, %s, %s, %s) returning id",
        (
            tenant_id,
            account_id,
            summary.payout_ref,
            summary.amount_cents,
            summary.arrival_date,
            summary.status.value,
            at,
            at,
        ),
    ).fetchall()
    return PayoutId(row[0])


def set_payout_verdict(
    conn: Conn,
    payout_id: PayoutId,
    *,
    processor_status: PayoutStatus,
    verdict: PayoutVerdict,
    at: datetime,
) -> None:
    """Store a verdict (a pull's, or one an officer's acknowledgement made)."""
    pending = verdict.status is ReconcileStatus.PENDING
    conn.execute(
        "update payouts set processor_status = %s, reconcile_status = %s, mismatch_cents = %s,"
        " reconciled_at = %s, updated_at = %s"
        " where id = %s",
        (
            processor_status.value,
            verdict.status.value,
            verdict.mismatch_cents,
            None if pending else at,
            at,
            payout_id,
        ),
    )


def oldest_open_arrival(conn: Conn, *, not_before: date) -> date | None:
    """The earliest arrival date, on or after ``not_before``, of a payout still ``pending``
    or ``mismatch`` in a month nobody has signed: a pull looks back at least this far to
    re-check it (review F7: never further than ``not_before``)."""
    row = conn.execute(
        "select min(p.arrival_date) from payouts p"
        " where p.reconcile_status in ('pending', 'mismatch') and p.arrival_date >= %s"
        " and not exists (select 1 from month_signoffs m"
        "   where m.month = date_trunc('month', p.arrival_date)::date)",
        (not_before,),
    ).fetchone()
    return None if row is None else row[0]


def signed_months(conn: Conn) -> frozenset[date]:
    rows = conn.execute("select distinct month from month_signoffs").fetchall()
    return frozenset(row[0] for row in rows)


# --- A signed month's payout whose status changes (decision 8) ------------------------------


def latest_known_status(conn: Conn, payout: StoredPayout) -> PayoutStatus:
    """The status the processor last reported: the payout's own, or the latest change
    recorded since its month was signed."""
    row = conn.execute(
        "select to_status from payout_status_changes where payout_id = %s"
        " order by seen_at desc, xmin::text::bigint desc limit 1",  # same time: the later write
        (payout.id,),
    ).fetchone()
    return payout.processor_status if row is None else PayoutStatus(row[0])


def record_status_change(
    conn: Conn,
    tenant_id: TenantId,
    payout_id: PayoutId,
    *,
    from_status: PayoutStatus,
    to_status: PayoutStatus,
    at: datetime,
) -> bool:
    """Record the change once; ``False`` if this payout already went to ``to_status``."""
    row = conn.execute(
        "insert into payout_status_changes (tenant_id, payout_id, from_status, to_status,"
        " seen_at) values (%s, %s, %s, %s, %s)"
        " on conflict (tenant_id, payout_id, to_status) do nothing returning id",
        (tenant_id, payout_id, from_status.value, to_status.value, at),
    ).fetchone()
    return row is not None


def acknowledge_status_change(
    conn: Conn,
    change_id: object,
    *,
    code: LineAcknowledgement,
    note_sealed: bytes,
    by: UserId,
    at: datetime,
) -> PayoutId | None:
    """Acknowledge one change, once; returns its payout, ``None`` if there is no such change
    still unacknowledged."""
    row = conn.execute(
        "update payout_status_changes set ack_code = %s, ack_note_sealed = %s, ack_by = %s,"
        " ack_at = %s where id = %s and ack_code is null returning payout_id",
        (code.value, note_sealed, by, at, change_id),
    ).fetchone()
    return None if row is None else PayoutId(row[0])


# --- Payout lines -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StoredLine:
    id: PayoutLineId
    payout_id: PayoutId
    line: PayoutLine
    gift_id: GiftId | None
    adjustment_id: AdjustmentId | None
    acknowledged: bool


_SELECT_LINES: Final = (
    "select l.payout_id, p.processor_payout_ref, l.processor_ref, l.category, l.gross_cents,"
    " l.fee_cents, l.net_cents, l.payment_ref, l.source_ref, l.fee_billed_separately,"
    " l.created_at, l.gift_id, l.adjustment_id, l.id, l.ack_code is not null"
    " from payout_lines l join payouts p on p.id = l.payout_id"
)


def _line(row: TupleRow) -> StoredLine:
    return StoredLine(
        id=PayoutLineId(row[13]),
        payout_id=PayoutId(row[0]),
        line=PayoutLine(
            line_ref=str(row[2]),
            payout_ref=str(row[1]),
            category=PayoutLineCategory(row[3]),
            gross_cents=SignedCents(int(row[4])),
            fee_cents=SignedCents(int(row[5])),
            net_cents=SignedCents(int(row[6])),
            payment_ref=None if row[7] is None else str(row[7]),
            source_ref=None if row[8] is None else str(row[8]),
            fee_billed_separately=bool(row[9]),
            created_at=row[10],
        ),
        gift_id=None if row[11] is None else GiftId(row[11]),
        adjustment_id=None if row[12] is None else AdjustmentId(row[12]),
        acknowledged=bool(row[14]),
    )


def lines_of(conn: Conn, payout_id: PayoutId) -> dict[str, StoredLine]:
    rows = conn.execute(
        _SELECT_LINES + " where l.payout_id = %s order by l.created_at, l.processor_ref",
        (payout_id,),
    ).fetchall()
    return {stored.line.line_ref: stored for stored in map(_line, rows)}


def line_by_ref(conn: Conn, line_ref: str) -> StoredLine | None:
    row = conn.execute(_SELECT_LINES + " where l.processor_ref = %s", (line_ref,)).fetchone()
    return None if row is None else _line(row)


def refunds_seen(
    conn: Conn, lines: Sequence[PayoutLine], *, at: datetime
) -> list[tuple[str, GiftId | None]]:
    """Hardening fix A item 4: every refund line of this payout that refunds the **whole**
    amount of an **open** unmatched payment resolves it as ``refund_seen`` (the processor's
    own record: the money went back to the payer). Returns each payment resolved and the gift
    it named. The ledger otherwise writes ``unmatched_payments``; this one resolution is made
    here, where the refund line is read, with no person (migration 0009 allows it only so)."""
    resolved: list[tuple[str, GiftId | None]] = []
    for line in lines:
        if line.category is not PayoutLineCategory.REFUND or line.payment_ref is None:
            continue
        row = conn.execute(
            "update unmatched_payments set status = 'resolved', resolution_code = %s,"
            " resolved_at = greatest(%s, seen_at)"
            " where payment_ref = %s and status = 'open' and amount_cents = %s"
            " returning claimed_gift_id",
            (UnmatchedResolution.REFUND_SEEN.value, at, line.payment_ref, -int(line.gross_cents)),
        ).fetchone()
        if row is not None:
            resolved.append((line.payment_ref, None if row[0] is None else GiftId(row[0])))
    return resolved


def claimed_gift(conn: Conn, payment_ref: str) -> GiftId | None:
    """The gift an unmatched payment's own references named, if any (read only: the
    ledger writes ``unmatched_payments``)."""
    row = conn.execute(
        "select claimed_gift_id from unmatched_payments where payment_ref = %s", (payment_ref,)
    ).fetchone()
    return None if row is None or row[0] is None else GiftId(row[0])


def line_by_id(conn: Conn, line_id: PayoutLineId) -> StoredLine:
    row = conn.execute(_SELECT_LINES + " where l.id = %s", (line_id,)).fetchone()
    if row is None:
        raise NotFound("no such deposit line")
    return _line(row)


def insert_line(
    conn: Conn, tenant_id: TenantId, payout_id: PayoutId, line: PayoutLine, *, at: datetime
) -> None:
    conn.execute(
        "insert into payout_lines (tenant_id, payout_id, processor_ref, category, gross_cents,"
        " fee_cents, net_cents, payment_ref, source_ref, fee_billed_separately, created_at)"
        " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            tenant_id,
            payout_id,
            line.line_ref,
            line.category.value,
            line.gross_cents,
            line.fee_cents,
            line.net_cents,
            line.payment_ref,
            line.source_ref,
            line.fee_billed_separately,
            at,
        ),
    )


def link_line(
    conn: Conn, line_ref: str, *, gift_id: GiftId | None, adjustment_id: AdjustmentId | None
) -> None:
    """Set (or clear) the gift or adjustment a line explains."""
    conn.execute(
        "update payout_lines set gift_id = %s, adjustment_id = %s where processor_ref = %s",
        (gift_id, adjustment_id, line_ref),
    )


def acknowledge_line(
    conn: Conn,
    line_id: PayoutLineId,
    *,
    code: LineAcknowledgement,
    note_sealed: bytes,
    by: UserId,
    at: datetime,
) -> None:
    conn.execute(
        "update payout_lines set ack_code = %s, ack_note_sealed = %s, ack_by = %s, ack_at = %s"
        " where id = %s",
        (code.value, note_sealed, by, at, line_id),
    )


def deposit_lines(conn: Conn, payout_id: PayoutId) -> list[DepositLine]:
    """One payout's lines with the fund and giver of the gift each explains (directly, or
    through the adjustment it explains). A gift the owner of its address said was not theirs
    (R3 F6, migration 0011) names no giver: it is detached from them."""
    rows = conn.execute(
        "select l.id, l.category, l.gross_cents, l.fee_cents, l.net_cents, g.fund_id,"
        " case when gift_claim_status(g.id) = 'not_mine' then null else g.giver_id end,"
        " l.ack_code is not null"
        " from payout_lines l left join adjustments a on a.id = l.adjustment_id"
        " left join gifts g on g.id = coalesce(l.gift_id, a.gift_id)"
        " where l.payout_id = %s order by l.created_at, l.processor_ref",
        (payout_id,),
    ).fetchall()
    return [
        DepositLine(
            line_id=PayoutLineId(row[0]),
            category=PayoutLineCategory(row[1]),
            gross_cents=SignedCents(int(row[2])),
            fee_cents=SignedCents(int(row[3])),
            net_cents=SignedCents(int(row[4])),
            fund_id=None if row[5] is None else FundId(row[5]),
            giver_id=None if row[6] is None else GiverId(row[6]),
            acknowledged=bool(row[7]),
        )
        for row in rows
    ]


# --- The ledger, read for matching ----------------------------------------------------------


class SqlLedgerView:
    """``matching.LedgerView`` over the church's own tables."""

    def __init__(self, conn: Conn) -> None:
        self._conn = conn

    def gift_for_payment(self, payment_ref: str) -> GiftFacts | None:
        row = self._conn.execute(
            "select id, status, total_cents, method_kind, card_brand from gifts"
            " where payment_ref = %s",
            (payment_ref,),
        ).fetchone()
        if row is None:
            return None
        return GiftFacts(
            GiftId(row[0]),
            GiftStatus(row[1]),
            Cents(int(row[2])),
            None if row[3] is None else MethodKind(row[3]),
            None if row[4] is None else CardBrand(row[4]),
        )

    def adjustment(self, kind: AdjustmentKind, processor_ref: str) -> AdjustmentFacts | None:
        row = self._conn.execute(
            "select a.id, a.amount_cents, g.payment_ref from adjustments a"
            " join gifts g on g.id = a.gift_id where a.kind = %s and a.processor_ref = %s",
            (kind.value, processor_ref),
        ).fetchone()
        if row is None:
            return None
        return AdjustmentFacts(
            AdjustmentId(row[0]),
            kind,
            SignedCents(int(row[1])),
            None if row[2] is None else str(row[2]),
        )

    def unmatched_payment(self, payment_ref: str) -> UnmatchedFacts | None:
        row = self._conn.execute(
            "select status, amount_cents, resolution_code from unmatched_payments"
            " where payment_ref = %s",
            (payment_ref,),
        ).fetchone()
        if row is None:
            return None
        resolution = None if row[2] is None else UnmatchedResolution(row[2])
        return UnmatchedFacts(UnmatchedStatus(row[0]), Cents(int(row[1])), resolution)

    def gift_explains_other_line(self, gift_id: GiftId, line_ref: str) -> bool:
        row = self._conn.execute(
            "select 1 from payout_lines where gift_id = %s and processor_ref <> %s limit 1",
            (gift_id, line_ref),
        ).fetchone()
        return row is not None

    def adjustment_explains_other_line(self, adjustment_id: AdjustmentId, line_ref: str) -> bool:
        row = self._conn.execute(
            "select 1 from payout_lines where adjustment_id = %s and processor_ref <> %s limit 1",
            (adjustment_id, line_ref),
        ).fetchone()
        return row is not None

    def _earlier(self, sql: str, value: str, line_ref: str) -> bool:
        return self._conn.execute(sql, (line_ref, value, line_ref)).fetchone() is not None

    def unmatched_charge_before(self, payment_ref: str, line_ref: str) -> bool:
        return self._earlier(_CHARGE_BEFORE, payment_ref, line_ref)

    def unmatched_refund_before(self, payment_ref: str, line_ref: str) -> bool:
        return self._earlier(_REFUND_BEFORE, payment_ref, line_ref)

    def payout(self, payout_ref: str) -> FailedPayoutFacts | None:
        found = payout_by_ref(self._conn, payout_ref)
        if found is None:
            return None
        status = latest_known_status(self._conn, found)
        return FailedPayoutFacts(found.amount_cents, status in NEVER_ARRIVED)

    def reversal_before(self, payout_ref: str, line_ref: str) -> bool:
        return self._earlier(_REVERSAL_BEFORE, payout_ref, line_ref)


# The order lines were recorded in: by time, then by reference. A line not recorded yet comes
# after every recorded one.
_CHARGE_BEFORE: Final = (
    "select 1 from payout_lines o left join payout_lines me on me.processor_ref = %s"
    " where o.category = 'charge' and o.payment_ref = %s and o.processor_ref <> %s"
    " and (me.id is null"
    "   or (o.created_at, o.processor_ref) < (me.created_at, me.processor_ref)) limit 1"
)
_REFUND_BEFORE: Final = (
    "select 1 from payout_lines o left join payout_lines me on me.processor_ref = %s"
    " where o.category = 'refund' and o.payment_ref = %s and o.processor_ref <> %s"
    " and (me.id is null"
    "   or (o.created_at, o.processor_ref) < (me.created_at, me.processor_ref)) limit 1"
)
_REVERSAL_BEFORE: Final = (
    "select 1 from payout_lines o left join payout_lines me on me.processor_ref = %s"
    " where o.category = 'payout_reversal' and o.source_ref = %s and o.processor_ref <> %s"
    " and (me.id is null"
    "   or (o.created_at, o.processor_ref) < (me.created_at, me.processor_ref)) limit 1"
)


# --- Month sign-off -------------------------------------------------------------------------


def month_is_signed(conn: Conn, month: date) -> bool:
    row = conn.execute("select 1 from month_signoffs where month = %s limit 1", (month,)).fetchone()
    return row is not None


def signoff_count(conn: Conn, month: date) -> int:
    row = conn.execute("select count(*) from month_signoffs where month = %s", (month,)).fetchone()
    return 0 if row is None else int(row[0])


def has_signed(conn: Conn, month: date, user_id: UserId) -> bool:
    row = conn.execute(
        "select 1 from month_signoffs where month = %s and signed_by = %s", (month, user_id)
    ).fetchone()
    return row is not None


def lock_payouts(conn: Conn, tenant_id: TenantId) -> None:
    """The per-church payouts lock the database's own triggers take (review F6)."""
    conn.execute("select lock_church_payouts(%s)", (tenant_id,))


def record_pull(
    conn: Conn,
    tenant_id: TenantId,
    account_id: ProviderAccountId,
    pulled_from: date,
    *,
    at: datetime,
) -> None:
    """A pull read and recorded every payout of ``account_id`` arriving from
    ``pulled_from`` on (``payout_pulls``, migration 0003)."""
    conn.execute(
        "insert into payout_pulls (tenant_id, provider_account_id, pulled_from, finished_at)"
        " values (%s, %s, %s, %s)",
        (tenant_id, account_id, pulled_from, at),
    )


def pulled_since(
    conn: Conn,
    start: date,
    end: date,
    *,
    since: datetime,
    accounts: Sequence[ProviderAccountId],
) -> bool:
    """Review F5: every account that could hold a payout of the month ``[start, end)`` (the
    church's non-pending ``accounts``, and any account a payout of the month came from) had
    a complete pull finished at or after ``since`` that reached back to ``start``. A month
    with no payout at all is signable once such a pull ran (the old ``updated_at`` stand-in
    could not tell). No account at all: never."""
    row = conn.execute(
        "with needed as ("
        "  select unnest(%(accounts)s::uuid[]) as id"
        "  union select provider_account_id from payouts"
        "  where arrival_date >= %(start)s and arrival_date < %(end)s)"
        " select count(*) > 0 and coalesce(bool_and(exists("
        "   select 1 from payout_pulls p where p.provider_account_id = n.id"
        "   and p.finished_at >= %(since)s and p.pulled_from <= %(start)s)), false)"
        " from needed n",
        {"accounts": list(accounts), "start": start, "end": end, "since": since},
    ).fetchone()
    return row is not None and bool(row[0])


def month_totals(conn: Conn, start: date, end: date) -> tuple[dict[str, object], bool]:
    """What a sign-off records: the month's payouts and their lines, in whole cents, the
    gifts and corrections behind them by fund (PLAN 6.5 "by fund"), and the lines that are
    no gift's (fees, acknowledged processor lines, payout reversals, unmatched payments).
    Ids and numbers only. Also says whether PLAN 6.5's identity holds: ``sum(gross_by_fund)
    - linked_fee + unlinked_net == payout_cents``, true for every month whose payouts add up
    and whose lines are linked to gifts of this church (review F15)."""
    (payouts,) = conn.execute(
        "select count(*), coalesce(sum(amount_cents), 0) from payouts"
        " where arrival_date >= %s and arrival_date < %s",
        (start, end),
    ).fetchall()
    by_category = conn.execute(
        # Fees taken: the fee column of every line, and the whole of a line that is itself
        # a fee (a dispute fee, a failed-debit fee, fees billed separately).
        "select l.category, coalesce(sum(l.net_cents), 0),"
        " coalesce(sum(case when l.category = 'fee' then -l.net_cents else l.fee_cents end), 0)"
        " from payout_lines l join payouts p on p.id = l.payout_id"
        " where p.arrival_date >= %s and p.arrival_date < %s and l.category <> 'payout'"
        " group by l.category order by l.category",
        (start, end),
    ).fetchall()
    by_fund = conn.execute(
        "select g.fund_id::text, coalesce(sum(l.gross_cents), 0)"
        " from payout_lines l join payouts p on p.id = l.payout_id"
        " left join adjustments a on a.id = l.adjustment_id"
        " join gifts g on g.id = coalesce(l.gift_id, a.gift_id)"
        " where p.arrival_date >= %s and p.arrival_date < %s group by g.fund_id"
        " order by g.fund_id",
        (start, end),
    ).fetchall()
    ((linked_fee, unlinked_net),) = conn.execute(
        "select coalesce(sum(l.fee_cents) filter"
        "   (where l.gift_id is not null or l.adjustment_id is not null), 0),"
        " coalesce(sum(l.net_cents) filter (where l.gift_id is null and l.adjustment_id is null"
        "   and l.category <> 'payout'), 0)"
        " from payout_lines l join payouts p on p.id = l.payout_id"
        " where p.arrival_date >= %s and p.arrival_date < %s",
        (start, end),
    ).fetchall()
    funds = sum(int(r[1]) for r in by_fund)
    totals: dict[str, object] = {
        "version": 2,
        "payout_count": int(payouts[0]),
        "payout_cents": int(payouts[1]),
        "net_by_category_cents": {str(r[0]): int(r[1]) for r in by_category},
        "fees_taken_cents": sum(int(r[2]) for r in by_category),
        "gross_by_fund_cents": {str(r[0]): int(r[1]) for r in by_fund},
        "linked_fee_cents": int(linked_fee),
        "unlinked_net_cents": int(unlinked_net),
    }
    return totals, funds - int(linked_fee) + int(unlinked_net) == int(payouts[1])


def insert_signoff(
    conn: Conn,
    tenant_id: TenantId,
    month: date,
    *,
    by: UserId,
    at: datetime,
    totals: Mapping[str, object],
) -> None:
    conn.execute(
        "insert into month_signoffs (tenant_id, month, signed_by, signed_at, totals)"
        " values (%s, %s, %s, %s, %s)",
        (tenant_id, month, by, at, Jsonb(dict(totals))),
    )


# --- The rate check -----------------------------------------------------------------------


_READ_RATE: Final = (
    "select state, expected_card_pct_bp, expected_card_fixed_cents, approved_on,"
    " verified_on, clean_match_count, last_mismatch_at, last_mismatch_payment_ref,"
    " updated_at, applied_on, last_counted_payment_ref from rate_check"
)
_READ_RATE_FOR_UPDATE: Final = (
    "select state, expected_card_pct_bp, expected_card_fixed_cents, approved_on,"
    " verified_on, clean_match_count, last_mismatch_at, last_mismatch_payment_ref,"
    " updated_at, applied_on, last_counted_payment_ref from rate_check for update"
)


def read_rate(conn: Conn, *, lock: bool = False) -> RateRow:
    """The ``rate_check`` row; ``lock``: ``select ... for update`` for a caller that will
    write it (decision 9, review F3)."""
    row = conn.execute(_READ_RATE_FOR_UPDATE if lock else _READ_RATE).fetchone()
    if row is None:
        raise NotFound("this church has no rate check")
    entered = None
    if row[1] is not None:
        entered = FeeRate(BasisPoints(int(row[1])), Cents(int(row[2])))
    return RateRow(
        state=RateState(row[0]),
        entered=entered,
        approved_on=row[3],
        verified_on=row[4],
        clean_match_count=int(row[5]),
        last_mismatch_at=row[6],
        last_mismatch_payment_ref=row[7],
        changed_at=row[8],
        applied_on=row[9],
        last_counted_payment_ref=row[10],
    )


def write_rate(conn: Conn, row: RateRow) -> None:
    conn.execute(
        "update rate_check set state = %s, expected_card_pct_bp = %s,"
        " expected_card_fixed_cents = %s, approved_on = %s, verified_on = %s,"
        " clean_match_count = %s, last_mismatch_at = %s, last_mismatch_payment_ref = %s,"
        " updated_at = %s, applied_on = %s, last_counted_payment_ref = %s",
        (
            row.state.value,
            None if row.entered is None else row.entered.pct,
            None if row.entered is None else row.entered.fixed,
            row.approved_on,
            row.verified_on,
            row.clean_match_count,
            row.last_mismatch_at,
            row.last_mismatch_payment_ref,
            row.changed_at,
            row.applied_on,
            row.last_counted_payment_ref,
        ),
    )


def count_rate_payment(conn: Conn, tenant_id: TenantId, payment_ref: str, *, at: datetime) -> bool:
    """Count a payment for the rate check once (contract-gaps 32): ``True`` if it is new."""
    row = conn.execute(
        "insert into rate_check_payments (tenant_id, payment_ref, counted_at)"
        " values (%s, %s, %s) on conflict (tenant_id, payment_ref) do nothing"
        " returning payment_ref",
        (tenant_id, payment_ref, at),
    ).fetchone()
    return row is not None
