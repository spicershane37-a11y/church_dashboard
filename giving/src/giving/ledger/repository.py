# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every SQL statement the ledger runs, and how its rows become records (decision D4: no
ORM, explicit SQL in one module per package).

No statement names a church: row-level security limits each one to the church of the
caller's ``tenant_tx``, and inserts take the church from ``_db.church_of``. No statement
reads the database clock: every time is a parameter from the caller's ``Clock``.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Final

from giving.contracts.ledger import (
    AdjustmentKind,
    AdjustmentRecord,
    AttemptKind,
    AttemptRecord,
    AttemptStatus,
    FundRecord,
    FundStatus,
    GiftRecord,
    GiftStatus,
)
from giving.contracts.provider import FailureCode, MethodKind
from giving.core.ids import (
    AdjustmentId,
    AttemptId,
    FundId,
    GiftId,
    GiverId,
    PaymentMethodId,
    ProviderAccountId,
    ScheduleId,
)
from giving.core.money import Cents, SignedCents

type Row = Sequence[Any]

# --- Funds ----------------------------------------------------------------------------------


INSERT_FUND: Final = (
    "insert into funds (tenant_id, name, description, status, created_at, updated_at)"
    " values (%s, %s, %s, 'active', %s, %s) returning id"
)
FUND_STATUS_FOR_UPDATE: Final = "select status from funds where id = %s for update"
ARCHIVE_FUND: Final = "update funds set status = 'archived', updated_at = %s where id = %s"
LIVE_SCHEDULE_STATUSES: Final = ("pending_setup", "active", "paused")
"""A schedule that may still take a gift (decision 34: its fund cannot be archived)."""
FUND_HAS_LIVE_SCHEDULES: Final = (
    "select exists (select 1 from schedules where fund_id = %s and status = any(%s))"
)
LIST_FUNDS: Final = (
    "select id, name, description, status, created_at from funds order by lower(name), id"
)
LIST_ACTIVE_FUNDS: Final = (
    "select id, name, description, status, created_at from funds where status = 'active'"
    " order by lower(name), id"
)


def fund_record(row: Row) -> FundRecord:
    return FundRecord(
        id=FundId(row[0]),
        name=row[1],
        description=row[2],
        status=FundStatus(row[3]),
        created_at=row[4],
    )


# --- Gifts ----------------------------------------------------------------------------------


INSERT_GIFT: Final = (
    "insert into gifts (tenant_id, giver_id, fund_id, schedule_id, due_date,"
    " provider_account_id, amount_cents, fee_cover_cents, fee_rate_pct_bp,"
    " fee_rate_fixed_cents, fee_rate_cap_cents, payment_method_id, method_kind, status,"
    " created_at, updated_at)"
    " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'created', %s, %s)"
    " returning id"
)
INSERT_EVENT: Final = (
    "insert into gift_events (tenant_id, gift_id, from_status, to_status, occurred_at,"
    " reason_code, attempt_id, provider_event_id) values (%s, %s, %s, %s, %s, %s, %s, %s)"
)
GIFT_BY_ID: Final = (
    "select id, giver_id, fund_id, schedule_id, due_date, provider_account_id,"
    " amount_cents, fee_cover_cents, total_cents, method_kind, payment_method_id, status,"
    " checkout_ref, payment_ref, next_attempt_on, effective_date, created_at from gifts"
    " where id = %s"
)
GIFT_BY_ID_FOR_UPDATE: Final = (
    "select id, giver_id, fund_id, schedule_id, due_date, provider_account_id,"
    " amount_cents, fee_cover_cents, total_cents, method_kind, payment_method_id, status,"
    " checkout_ref, payment_ref, next_attempt_on, effective_date, created_at from gifts"
    " where id = %s for update"
)
GIFT_BY_PAYMENT_REF: Final = (
    "select id, giver_id, fund_id, schedule_id, due_date, provider_account_id,"
    " amount_cents, fee_cover_cents, total_cents, method_kind, payment_method_id, status,"
    " checkout_ref, payment_ref, next_attempt_on, effective_date, created_at from gifts"
    " where payment_ref = %s"
)
GIFT_BY_CHECKOUT_REF: Final = (
    "select id, giver_id, fund_id, schedule_id, due_date, provider_account_id,"
    " amount_cents, fee_cover_cents, total_cents, method_kind, payment_method_id, status,"
    " checkout_ref, payment_ref, next_attempt_on, effective_date, created_at from gifts"
    " where checkout_ref = %s"
)
ALL_GIFTS: Final = (
    "select id, giver_id, fund_id, schedule_id, due_date, provider_account_id,"
    " amount_cents, fee_cover_cents, total_cents, method_kind, payment_method_id, status,"
    " checkout_ref, payment_ref, next_attempt_on, effective_date, created_at from gifts"
    " order by created_at, id"
)
GIFTS_FOR_GIVER_FIRST: Final = (
    "select id, giver_id, fund_id, schedule_id, due_date, provider_account_id,"
    " amount_cents, fee_cover_cents, total_cents, method_kind, payment_method_id, status,"
    " checkout_ref, payment_ref, next_attempt_on, effective_date, created_at from gifts"
    " where giver_id = %s"
    " order by created_at desc, id desc limit %s"
)
GIFTS_FOR_GIVER_AFTER: Final = (
    "select id, giver_id, fund_id, schedule_id, due_date, provider_account_id,"
    " amount_cents, fee_cover_cents, total_cents, method_kind, payment_method_id, status,"
    " checkout_ref, payment_ref, next_attempt_on, effective_date, created_at from gifts"
    " where giver_id = %s and (created_at, id) < (%s, %s)"
    " order by created_at desc, id desc limit %s"
)
FUND_STATUS: Final = "select status from funds where id = %s"
SET_GIFT_CHECKOUT_REF: Final = "update gifts set checkout_ref = %s, updated_at = %s where id = %s"
# Every open checkout attempt of the gift, whatever it names: one that already names another
# page is refused by gift_attempts_guard (review ledger M4), never skipped.
SET_OPEN_ATTEMPT_CHECKOUT_REF: Final = (
    "update gift_attempts set checkout_ref = %s where gift_id = %s and kind = 'checkout'"
    " and status in ('started', 'unknown', 'processing')"
)
SET_NEXT_ATTEMPT: Final = "update gifts set next_attempt_on = %s, updated_at = %s where id = %s"
MOVE_GIFT: Final = (
    "update gifts set status = %s, updated_at = %s, next_attempt_on = null, payment_ref = %s,"
    " method_kind = %s, payment_method_id = %s, funding = %s, card_brand = %s,"
    " succeeded_at = %s, effective_date = %s where id = %s"
)
GIFT_PAID_BY: Final = "select funding, card_brand from gifts where id = %s"
SET_PAYER_KEY: Final = (
    "update gifts set payer_key = %s, payer_key_version = %s where id = %s and payer_key is null"
)


def gift_record(row: Row) -> GiftRecord:
    return GiftRecord(
        id=GiftId(row[0]),
        giver_id=GiverId(row[1]),
        fund_id=FundId(row[2]),
        schedule_id=None if row[3] is None else ScheduleId(row[3]),
        due_date=row[4],
        provider_account_id=ProviderAccountId(row[5]),
        amount_cents=Cents(row[6]),
        fee_cover_cents=Cents(row[7]),
        total_cents=Cents(row[8]),
        method_kind=None if row[9] is None else MethodKind(row[9]),
        payment_method_id=None if row[10] is None else PaymentMethodId(row[10]),
        status=GiftStatus(row[11]),
        checkout_ref=row[12],
        payment_ref=row[13],
        next_attempt_on=row[14],
        effective_date=row[15],
        created_at=row[16],
    )


# --- Attempts -------------------------------------------------------------------------------


OPEN_ATTEMPTS_OF_GIFT: Final = (
    "select id from gift_attempts where gift_id = %s"
    " and status in ('started', 'unknown', 'processing') order by attempt_no"
)
# An attempt that took the money, or carries a payment that might still take it (review
# ledger M2): after one, a new attempt would be a second key and a second charge.
MONEY_ATTEMPT_OF_GIFT: Final = (
    "select 1 from gift_attempts where gift_id = %s and (status = 'succeeded'"
    " or (payment_ref is not null and status not in ('failed', 'not_sent', 'expired')))"
    " limit 1"
)
# Money that names this gift, or a gift of the same schedule and due date, was recorded as
# an unmatched payment (fix-round-3 item 1; migration 0008 refuses the same): never another
# attempt.
MONEY_HELD_FOR_GIFT: Final = (
    "select 1 from unmatched_payments u join gifts c on c.id = u.claimed_gift_id"
    " join gifts g on g.id = %s"
    " where c.id = g.id or (g.schedule_id is not null and c.schedule_id = g.schedule_id"
    " and c.due_date = g.due_date) limit 1"
)
# The gift's payment is spent once an attempt that carried it ended without money.
SPENT_PAYMENT_OF_GIFT: Final = (
    "select 1 from gift_attempts where gift_id = %s and payment_ref = %s"
    " and status in ('failed', 'not_sent', 'expired') limit 1"
)
LAST_ATTEMPT_NO: Final = "select coalesce(max(attempt_no), 0) from gift_attempts where gift_id = %s"
INSERT_ATTEMPT: Final = (
    "insert into gift_attempts (tenant_id, gift_id, attempt_no, kind, provider_account_id,"
    " amount_cents, idempotency_key, status, started_at)"
    " values (%s, %s, %s, %s, %s, %s, %s, 'started', %s)"
    " returning id, gift_id, attempt_no, kind, provider_account_id, amount_cents,"
    " idempotency_key, status, checkout_ref, payment_ref, failure_code, started_at,"
    " finished_at, next_check_at, check_count, needs_person"
)
ATTEMPT_BY_ID_FOR_UPDATE: Final = (
    "select id, gift_id, attempt_no, kind, provider_account_id, amount_cents,"
    " idempotency_key, status, checkout_ref, payment_ref, failure_code, started_at,"
    " finished_at, next_check_at, check_count, needs_person, processor_code from"
    " gift_attempts where id = %s for update"
)
ATTEMPT_BY_ID: Final = (
    "select"
    " id, gift_id, attempt_no, kind, provider_account_id, amount_cents, idempotency_key,"
    " status, checkout_ref, payment_ref, failure_code, started_at, finished_at,"
    " next_check_at, check_count, needs_person from gift_attempts"
    " where id = %s"
)
LATEST_ATTEMPT: Final = (
    "select"
    " id, gift_id, attempt_no, kind, provider_account_id, amount_cents, idempotency_key,"
    " status, checkout_ref, payment_ref, failure_code, started_at, finished_at,"
    " next_check_at, check_count, needs_person from gift_attempts"
    " where gift_id = %s order by attempt_no desc limit 1"
)
LATEST_ATTEMPT_OF_KIND: Final = (
    "select"
    " id, gift_id, attempt_no, kind, provider_account_id, amount_cents, idempotency_key,"
    " status, checkout_ref, payment_ref, failure_code, started_at, finished_at,"
    " next_check_at, check_count, needs_person from gift_attempts"
    " where gift_id = %s and kind = %s order by attempt_no desc limit 1"
)
ATTEMPT_STATUS_OF_GIFT: Final = (
    "select status, payment_ref from gift_attempts where id = %s and gift_id = %s"
)
FINISH_ATTEMPT: Final = (
    "update gift_attempts set status = %s, payment_ref = %s, failure_code = %s,"
    " processor_code = %s, finished_at = %s, next_check_at = null, needs_person = false"
    " where id = %s returning id, gift_id, attempt_no, kind, provider_account_id,"
    " amount_cents, idempotency_key, status, checkout_ref, payment_ref, failure_code,"
    " started_at, finished_at, next_check_at, check_count, needs_person"
)
RECORD_UNKNOWN_CHECK: Final = (
    "update gift_attempts set check_count = check_count + 1, next_check_at = %s,"
    " needs_person = needs_person or %s"
    " where id = %s returning id, gift_id, attempt_no, kind, provider_account_id,"
    " amount_cents, idempotency_key, status, checkout_ref, payment_ref, failure_code,"
    " started_at, finished_at, next_check_at, check_count, needs_person"
)
UNKNOWN_ATTEMPTS: Final = (
    "select id, gift_id, attempt_no, kind, provider_account_id, amount_cents,"
    " idempotency_key, status, checkout_ref, payment_ref, failure_code, started_at,"
    " finished_at, next_check_at, check_count, needs_person from gift_attempts where"
    " status = 'unknown' order by started_at, id limit %s"
)

# Fix-round-2 C2: not_sent attempts the resolver closed (their gift's move to failed says
# outcome_never_confirmed through them) whose gift is still failed.
NEVER_CONFIRMED_ATTEMPTS: Final = (
    "select a.id, a.gift_id, a.attempt_no, a.kind, a.provider_account_id, a.amount_cents,"
    " a.idempotency_key, a.status, a.checkout_ref, a.payment_ref, a.failure_code,"
    " a.started_at, a.finished_at, a.next_check_at, a.check_count, a.needs_person"
    " from gift_attempts a join gifts g on g.tenant_id = a.tenant_id and g.id = a.gift_id"
    " where a.status = 'not_sent' and g.status = 'failed' and a.started_at > %s"
    " and exists (select 1 from gift_events e where e.tenant_id = a.tenant_id"
    " and e.gift_id = a.gift_id and e.attempt_id = a.id"
    " and e.reason_code = 'outcome_never_confirmed')"
    " order by a.started_at, a.id limit %s"
)

UNKNOWN_ATTEMPTS_DUE: Final = (
    "select id, gift_id, attempt_no, kind, provider_account_id, amount_cents,"
    " idempotency_key, status, checkout_ref, payment_ref, failure_code, started_at,"
    " finished_at, next_check_at, check_count, needs_person from gift_attempts where"
    " status = 'unknown'"
    " and (next_check_at <= %s or (next_check_at is null and not needs_person))"
    " order by started_at, id limit %s"
)


def attempt_record(row: Row) -> AttemptRecord:
    return AttemptRecord(
        id=AttemptId(row[0]),
        gift_id=GiftId(row[1]),
        attempt_no=row[2],
        kind=AttemptKind(row[3]),
        provider_account_id=ProviderAccountId(row[4]),
        amount_cents=Cents(row[5]),
        idempotency_key=row[6],
        status=AttemptStatus(row[7]),
        checkout_ref=row[8],
        payment_ref=row[9],
        failure_code=None if row[10] is None else FailureCode(row[10]),
        started_at=row[11],
        finished_at=row[12],
        next_check_at=row[13],
        check_count=row[14],
        needs_person=row[15],
    )


# --- Adjustments and unmatched payments -----------------------------------------------------

INSERT_ADJUSTMENT: Final = (
    "insert into adjustments (tenant_id, gift_id, kind, amount_cents, processor_ref,"
    " occurred_at, recorded_at, effective_date) values (%s, %s, %s, %s, %s, %s, %s, %s)"
    " on conflict (tenant_id, kind, processor_ref) do nothing returning id"
)
ADJUSTMENT_BY_REF: Final = (
    "select gift_id, amount_cents from adjustments where kind = %s and processor_ref = %s"
)
# Cast back to bigint: sum(bigint) is numeric (decision D7).
ADJUSTMENTS_SUM_OF_GIFT: Final = (
    "select coalesce(sum(amount_cents), 0)::bigint from adjustments where gift_id = %s"
)
ADJUSTMENTS_OF_GIFT: Final = (
    "select a.id, a.gift_id, a.kind, a.amount_cents, a.processor_ref, a.effective_date,"
    " a.recorded_at from adjustments a where a.gift_id = %s order by a.recorded_at, a.id"
)
ADJUSTMENTS_OF_PAYMENT: Final = (
    "select a.id, a.gift_id, a.kind, a.amount_cents, a.processor_ref, a.effective_date,"
    " a.recorded_at from adjustments a"
    " join gifts g on g.tenant_id = a.tenant_id and g.id = a.gift_id"
    " where g.payment_ref = %s order by a.recorded_at, a.id"
)


def adjustment_record(row: Row) -> AdjustmentRecord:
    return AdjustmentRecord(
        id=AdjustmentId(row[0]),
        gift_id=GiftId(row[1]),
        kind=AdjustmentKind(row[2]),
        amount_cents=SignedCents(row[3]),
        processor_ref=row[4],
        effective_date=row[5],
        recorded_at=row[6],
    )


INSERT_UNMATCHED: Final = (
    "insert into unmatched_payments (tenant_id, provider_account_id, payment_ref,"
    " amount_cents, claimed_gift_id, reason_code, status, seen_at)"
    " values (%s, %s, %s, %s, %s, %s, 'open', %s)"
    " on conflict (tenant_id, payment_ref) do nothing returning id"
)
UNMATCHED_FOR_UPDATE: Final = (
    "select status from unmatched_payments where payment_ref = %s for update"
)
RESOLVE_UNMATCHED: Final = (
    "update unmatched_payments set status = 'resolved', resolution_code = %s,"
    " resolved_at = %s, resolved_by = %s where payment_ref = %s"
)

# --- Authorizations -------------------------------------------------------------------------

GIVER_EXISTS: Final = "select 1 from givers where id = %s"
SCHEDULE_OF_GIVER: Final = "select 1 from schedules where id = %s and giver_id = %s"
INSERT_AUTHORIZATION: Final = (
    "insert into authorizations (id, tenant_id, giver_id, payment_method_id, schedule_id, kind,"
    " wording_version, text_sealed, text_key_version, text_sha256, accepted_at)"
    " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) returning id"
)
AUTHORIZATION_FOR_UPDATE: Final = (
    "select payment_method_id, revoked_at, accepted_at from authorizations where id = %s for update"
)
ATTACH_AUTHORIZATION_METHOD: Final = (
    "update authorizations set payment_method_id = %s where id = %s"
)
REVOKE_AUTHORIZATION: Final = (
    "update authorizations set revoked_at = %s, revoked_reason_code = %s where id = %s"
)
AUTHORIZATION_TEXT: Final = "select text_sealed, text_sha256 from authorizations where id = %s"

# --- Totals ---------------------------------------------------------------------------------

# Sums are cast back to bigint: sum(bigint) is numeric in PostgreSQL, and no decimal type
# comes near money in this program (decision D7).
TOTALS_BY_FUND: Final = """
with given as (
  select g.fund_id, g.giver_id, g.total_cents from gifts g
  where g.status = 'succeeded' and g.effective_date >= %(start)s and g.effective_date < %(end)s
), adjusted as (
  select g.fund_id, g.giver_id, a.amount_cents from adjustments a
  join gifts g on g.tenant_id = a.tenant_id and g.id = a.gift_id
  where a.effective_date >= %(start)s and a.effective_date < %(end)s
), givers_behind as (
  select fund_id, giver_id from given union select fund_id, giver_id from adjusted
)
select f.id,
       coalesce((select sum(x.total_cents) from given x where x.fund_id = f.id), 0)::bigint,
       coalesce((select sum(x.amount_cents) from adjusted x where x.fund_id = f.id), 0)::bigint,
       (select count(*) from given x where x.fund_id = f.id),
       (select count(*) from givers_behind x where x.fund_id = f.id)
from funds f
where exists (select 1 from givers_behind x where x.fund_id = f.id)
order by lower(f.name), f.id
"""

STATEMENT_LINES: Final = """
select g.id, g.effective_date, g.fund_id,
       (g.total_cents + coalesce((select sum(a.amount_cents) from adjustments a
                                  where a.tenant_id = g.tenant_id and a.gift_id = g.id),
                                 0))::bigint
from gifts g
where g.giver_id = %(giver)s and g.status = 'succeeded'
  and g.effective_date >= %(start)s and g.effective_date < %(end)s
  -- R3 F6 (migration 0011): only gifts the address's owner has confirmed as theirs.
  and gift_claim_status(g.id) = 'confirmed'
order by g.effective_date, g.created_at, g.id
"""

# The standard breakdown (decision 12; contracts.ledger.breakdown): what was recorded in
# (after, until], by the local month it was recorded in. A gift counts by its move to
# succeeded (the event's occurred_at), a correction by its recorded_at. One row per fund,
# month and giver, so the caller can keep the exact set of givers behind each cell.
BREAKDOWN: Final = """
with recorded as (
  select g.fund_id, g.giver_id, e.occurred_at as at, g.total_cents as amount
  from gift_events e
  join gifts g on g.tenant_id = e.tenant_id and g.id = e.gift_id
  where e.to_status = 'succeeded'
    and e.occurred_at >= %(year_start)s and e.occurred_at < %(year_end)s
    and (%(after)s::timestamptz is null or e.occurred_at > %(after)s::timestamptz)
    and e.occurred_at <= %(until)s
  union all
  select g.fund_id, g.giver_id, a.recorded_at as at, a.amount_cents as amount
  from adjustments a
  join gifts g on g.tenant_id = a.tenant_id and g.id = a.gift_id
  where a.recorded_at >= %(year_start)s and a.recorded_at < %(year_end)s
    and (%(after)s::timestamptz is null or a.recorded_at > %(after)s::timestamptz)
    and a.recorded_at <= %(until)s
)
select fund_id, extract(month from at at time zone %(zone)s)::integer as month, giver_id,
       sum(amount)::bigint
from recorded
group by fund_id, month, giver_id
order by fund_id, month, giver_id
"""

# The standard breakdown of the money paid out in given payouts (fix-round-2 C1;
# contracts.ledger.paid_breakdown): a gift by its charge line on the payout (dated by its
# move to succeeded), a correction by its line (dated when recorded). One row per payout,
# fund, month and giver.
PAID_BREAKDOWN: Final = """
with paid as (
  select l.payout_id, g.fund_id, g.giver_id, g.total_cents as amount
  from payout_lines l
  join gifts g on g.tenant_id = l.tenant_id and g.id = l.gift_id
  join gift_events e on e.tenant_id = g.tenant_id and e.gift_id = g.id
                    and e.to_status = 'succeeded'
  where l.payout_id = any(%(payouts)s) and l.category = 'charge'
  union all
  select l.payout_id, g.fund_id, g.giver_id, a.amount_cents as amount
  from payout_lines l
  join adjustments a on a.tenant_id = l.tenant_id and a.id = l.adjustment_id
  join gifts g on g.tenant_id = a.tenant_id and g.id = a.gift_id
  where l.payout_id = any(%(payouts)s)
)
select paid.payout_id, paid.fund_id, extract(month from p.arrival_date)::integer as month,
       paid.giver_id, sum(paid.amount)::bigint
from paid
join payouts p on p.id = paid.payout_id
where p.arrival_date >= %(year_start)s and p.arrival_date < %(year_end)s
group by paid.payout_id, paid.fund_id, month, paid.giver_id
order by paid.payout_id, paid.fund_id, month, paid.giver_id
"""

# Gifts not yet settled that could still be dated in a year (decision 11). The money of an
# unsettled gift is taken by its latest attempt (or, with none yet, the gift as made): a
# card on the moment the processor takes it, a bank debit on the day it is initiated, a
# hosted page within its lifetime. So its date lies within UNSETTLED_SLACK of when that
# attempt started, and the gift counts for every year that window touches: more gifts hold
# a statement back, never fewer. A created or failed gift whose attempt is open is being
# charged at this moment, so it counts too.
UNSETTLED_IN_YEAR: Final = """
select count(*) from (
  select coalesce((select max(a.started_at) from gift_attempts a
                   where a.tenant_id = g.tenant_id and a.gift_id = g.id),
                  g.created_at) as anchor
  from gifts g
  where g.status in ('pending', 'processing', 'unknown')
     or exists (select 1 from gift_attempts o
                where o.tenant_id = g.tenant_id and o.gift_id = g.id
                  and o.status in ('started', 'unknown', 'processing'))
) unsettled
where anchor - %(slack)s < %(year_end)s and anchor + %(slack)s >= %(year_start)s
"""
