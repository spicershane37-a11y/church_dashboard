# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every SQL statement of P08, in one place (decision D4).

Each function takes the caller's ``tenant_tx`` connection: row-level security limits every
statement to that church, so no query here names a church except to fill ``tenant_id`` on
insert. P08 writes only ``payouts``, ``payout_lines``, ``month_signoffs`` and ``rate_check``;
it reads ``tenant_settings``, ``users``, ``gifts``, ``adjustments`` and
``unmatched_payments``, whose writers are P01, P09 and P03 (package-contracts rule 2).
No statement reads the database clock: every time comes from the caller.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import Final

from psycopg.rows import TupleRow
from psycopg.types.json import Jsonb

from giving.contracts.authz import ChurchPolicy
from giving.contracts.ledger import AdjustmentKind, GiftStatus
from giving.contracts.provider import PayoutLine, PayoutLineCategory, PayoutStatus, PayoutSummary
from giving.contracts.settings import FeeRate
from giving.contracts.states import RateState, ReconcileStatus, UnmatchedStatus
from giving.core.errors import NotFound
from giving.core.ids import AdjustmentId, GiftId, PayoutId, ProviderAccountId, TenantId, UserId
from giving.core.money import BasisPoints, Cents, SignedCents
from giving.db.pool import Conn
from giving.reconcile.matching import AdjustmentFacts, GiftFacts, PayoutVerdict
from giving.reconcile.rate import RateRow

# --- The church ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Church:
    tenant_id: TenantId
    time_zone: str
    policy: ChurchPolicy


def church(conn: Conn) -> Church:
    """This transaction's church: its id, time zone and policy (``tenant_settings``)."""
    row = conn.execute("select tenant_id, time_zone, policy from tenant_settings").fetchone()
    if row is None:
        raise NotFound("no church is set for this transaction")
    return Church(TenantId(row[0]), str(row[1]), ChurchPolicy.from_json(row[2]))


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


_SELECT_PAYOUTS: Final = (
    "select id, provider_account_id, processor_payout_ref, amount_cents, arrival_date,"
    " processor_status, reconcile_status from payouts"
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
    )


def payout_by_ref(conn: Conn, ref: str) -> StoredPayout | None:
    row = conn.execute(
        _SELECT_PAYOUTS + " where processor_payout_ref = %s",
        (ref,),
    ).fetchone()
    return None if row is None else _payout(row)


def payout_by_id(conn: Conn, payout_id: PayoutId) -> StoredPayout:
    row = conn.execute(
        _SELECT_PAYOUTS + " where id = %s",
        (payout_id,),
    ).fetchone()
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
    pending = verdict.status is ReconcileStatus.PENDING
    conn.execute(
        "update payouts set processor_status = %s, reconcile_status = %s, mismatch_cents = %s,"
        " reconciled_at = %s, updated_at = %s where id = %s",
        (
            processor_status.value,
            verdict.status.value,
            verdict.mismatch_cents,
            None if pending else at,
            at,
            payout_id,
        ),
    )


def oldest_open_arrival(conn: Conn) -> date | None:
    """The earliest arrival date of a payout still ``pending`` or ``mismatch`` in a month
    nobody has signed: a pull must look back at least this far to re-check it."""
    row = conn.execute(
        "select min(p.arrival_date) from payouts p"
        " where p.reconcile_status in ('pending', 'mismatch')"
        " and not exists (select 1 from month_signoffs m"
        "   where m.month = date_trunc('month', p.arrival_date)::date)"
    ).fetchone()
    return None if row is None else row[0]


# --- Payout lines -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StoredLine:
    payout_id: PayoutId
    line: PayoutLine
    gift_id: GiftId | None
    adjustment_id: AdjustmentId | None


_SELECT_LINES: Final = (
    "select l.payout_id, p.processor_payout_ref, l.processor_ref, l.category, l.gross_cents,"
    " l.fee_cents, l.net_cents, l.payment_ref, l.source_ref, l.fee_billed_separately,"
    " l.created_at, l.gift_id, l.adjustment_id"
    " from payout_lines l join payouts p on p.id = l.payout_id"
)


def _line(row: TupleRow) -> StoredLine:
    return StoredLine(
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
    )


def lines_of(conn: Conn, payout_id: PayoutId) -> dict[str, StoredLine]:
    rows = conn.execute(
        _SELECT_LINES + " where l.payout_id = %s order by l.created_at, l.id",
        (payout_id,),
    ).fetchall()
    return {stored.line.line_ref: stored for stored in map(_line, rows)}


def line_by_ref(conn: Conn, line_ref: str) -> StoredLine | None:
    row = conn.execute(
        _SELECT_LINES + " where l.processor_ref = %s",
        (line_ref,),
    ).fetchone()
    return None if row is None else _line(row)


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
    """Set (or clear) the gift or adjustment a line explains. The only columns of a line
    that ever change (the grant allows no others)."""
    conn.execute(
        "update payout_lines set gift_id = %s, adjustment_id = %s where processor_ref = %s",
        (gift_id, adjustment_id, line_ref),
    )


# --- The ledger, read for matching ----------------------------------------------------------


class SqlLedgerView:
    """``matching.LedgerView`` over the church's own tables."""

    def __init__(self, conn: Conn) -> None:
        self._conn = conn

    def gift_for_payment(self, payment_ref: str) -> GiftFacts | None:
        row = self._conn.execute(
            "select id, status, total_cents from gifts where payment_ref = %s", (payment_ref,)
        ).fetchone()
        if row is None:
            return None
        return GiftFacts(GiftId(row[0]), GiftStatus(row[1]), Cents(int(row[2])))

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

    def unmatched_payment(self, payment_ref: str) -> UnmatchedStatus | None:
        row = self._conn.execute(
            "select status from unmatched_payments where payment_ref = %s", (payment_ref,)
        ).fetchone()
        return None if row is None else UnmatchedStatus(row[0])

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


def month_totals(conn: Conn, start: date, end: date) -> dict[str, object]:
    """What a sign-off records: the month's payouts and their lines, in whole cents, and the
    gifts and corrections behind them by fund (PLAN 6.5 "by fund"). Ids and numbers only."""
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
        " where p.arrival_date >= %s and p.arrival_date < %s group by l.category"
        " order by l.category",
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
    return {
        "version": 1,
        "payout_count": int(payouts[0]),
        "payout_cents": int(payouts[1]),
        "net_by_category_cents": {str(r[0]): int(r[1]) for r in by_category},
        "fees_taken_cents": sum(int(r[2]) for r in by_category),
        "gross_by_fund_cents": {str(r[0]): int(r[1]) for r in by_fund},
    }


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


def read_rate(conn: Conn) -> RateRow:
    row = conn.execute(
        "select state, expected_card_pct_bp, expected_card_fixed_cents, approved_on,"
        " verified_on, clean_match_count, last_mismatch_at, last_mismatch_payment_ref,"
        " updated_at from rate_check"
    ).fetchone()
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
    )


def write_rate(conn: Conn, row: RateRow) -> None:
    conn.execute(
        "update rate_check set state = %s, expected_card_pct_bp = %s,"
        " expected_card_fixed_cents = %s, approved_on = %s, verified_on = %s,"
        " clean_match_count = %s, last_mismatch_at = %s, last_mismatch_payment_ref = %s,"
        " updated_at = %s",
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
        ),
    )
