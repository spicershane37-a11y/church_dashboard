# SPDX-License-Identifier: AGPL-3.0-or-later
"""``Reconciler``: P08's implementation of ``contracts.reconcile.ReconcileApi``.

Built once at start-up with the pool, the clock, the ``ProviderFactory`` (P04), P11's
``enqueue_email`` and the ``KeyVault`` (which ``enqueue_email`` needs to seal). Every alert
is an ``officer_alert`` queued in the same transaction as the change it is about; it is
de-duplicated per (alert, subject, day), so a job that runs again the same day does not
email twice.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import TYPE_CHECKING, Final

from psycopg import errors as pg_errors

from giving.contracts.email import AlertCode, EnqueueEmail, Recipient, RecipientKind, TemplateKind
from giving.contracts.ledger import AdjustmentKind, GiftStatus
from giving.contracts.provider import (
    PaymentProvider,
    PaymentState,
    PaymentStatus,
    PayoutLine,
    PayoutSummary,
    ProviderError,
    ProviderFactory,
)
from giving.contracts.scheduler import ADVISORY_TRY_LOCK, LockName, lock_text
from giving.contracts.settings import FeeRate, RateCheck
from giving.contracts.states import ReconcileStatus
from giving.core.clock import Clock, local_date
from giving.core.errors import Conflict, InvalidInput, NotFound, SwitchedOff
from giving.core.ids import PayoutId, ProviderAccountId, TenantId, UserId
from giving.db.pool import Conn, Pool
from giving.db.tx import tenant_tx
from giving.reconcile import rate, repository
from giving.reconcile.matching import PayoutProblem, PayoutVerdict, match_payout
from giving.reconcile.selfcheck import (
    LOOKBACK,
    PAYOUT_SETTLE,
    Finding,
    FindingCode,
    SelfCheckReport,
    ledger_findings,
)

if TYPE_CHECKING:
    from giving.contracts.vault import KeyVault

_UNLOCK: Final = "select pg_advisory_unlock(hashtextextended(%s, 0))"


@dataclass(frozen=True, slots=True)
class MonthSignoffStatus:
    """How far a month's sign-off has got against the church's policy."""

    month: date
    signed: int
    required: int

    @property
    def complete(self) -> bool:
        return self.signed >= self.required


def first_of_month(day: date) -> date:
    return day.replace(day=1)


def next_month(month: date) -> date:
    return date(month.year + month.month // 12, month.month % 12 + 1, 1)


def _require_month(month: date) -> None:
    if month.day != 1:
        raise InvalidInput("a month is given as its first day")


# FIX-PHASE(reconcile): implement ReconcileApi.record_rate_applied, acknowledge_line,
#   deposit_lines; lock the rate_check row (decision 9).
class Reconciler:
    """P08. See ``contracts.reconcile.ReconcileApi`` for the contract of each method."""

    def __init__(
        self,
        *,
        pool: Pool,
        clock: Clock,
        providers: ProviderFactory,
        enqueue_email: EnqueueEmail,
        vault: KeyVault,
    ) -> None:
        self._pool = pool
        self._clock = clock
        self._providers = providers
        self._enqueue = enqueue_email
        self._vault = vault

    # --- Alerts -----------------------------------------------------------------------

    def _alert(self, conn: Conn, code: AlertCode, subject: object, *, at: datetime) -> None:
        zone = repository.church(conn).time_zone
        self._enqueue(
            conn,
            kind=TemplateKind.OFFICER_ALERT,
            recipient=Recipient(RecipientKind.OFFICERS),
            params={
                "alert": code.value,
                "subject_id": str(subject),
                "day": local_date(at, zone).isoformat(),
            },
            vault=self._vault,
            at=at,
        )

    # --- The nonprofit rate check (PLAN part 3) -----------------------------------------

    def get_rate_check(self, conn: Conn) -> RateCheck:
        row = repository.read_rate(conn)
        return RateCheck(row.state, row.entered)

    def record_rate_decision(
        self, conn: Conn, *, entered_card_rate: FeeRate, approved_on: date, at: datetime
    ) -> RateCheck:
        zone = repository.church(conn).time_zone
        row = rate.decide(
            repository.read_rate(conn),
            entered=entered_card_rate,
            approved_on=approved_on,
            at=at,
            zone=zone,
        )
        repository.write_rate(conn, row)
        return RateCheck(row.state, row.entered)

    def observe_payment_fee(self, conn: Conn, payment: PaymentState, *, at: datetime) -> None:
        church = repository.church(conn)
        outcome = rate.judge(repository.read_rate(conn), payment, at=at, zone=church.time_zone)
        if outcome.row is not None:
            repository.write_rate(conn, outcome.row)
        if outcome.raises_alarm:
            self._alert(conn, AlertCode.RATE_MISMATCH, church.tenant_id, at=at)

    # --- Payouts ------------------------------------------------------------------------

    def pull_payouts(self, tenant_id: TenantId, *, since: date) -> int:
        """Under ``LockName.PAYOUT_PULL`` (another worker holding it: return 0 at once).
        Fetches the payouts from the processor in one transaction, then records and checks
        each payout in its own transaction, so one the database refuses (for example in a
        month signed meanwhile) does not undo the others. Looks back at least to the
        oldest payout still pending or mismatched in an unsigned month. Returns how many
        payouts were recorded or checked again."""
        key = lock_text(LockName.PAYOUT_PULL, tenant_id)
        with self._pool.connection() as lock_conn:
            got = lock_conn.execute(ADVISORY_TRY_LOCK, (key,)).fetchone()
            if got is None or not got[0]:
                return 0
            try:
                return self._pull(tenant_id, since=since)
            finally:
                lock_conn.execute(_UNLOCK, (key,))

    def _pull(self, tenant_id: TenantId, *, since: date) -> int:
        with tenant_tx(self._pool, tenant_id) as conn:
            bound = self._providers.provider_for(tenant_id, conn)
            oldest = repository.oldest_open_arrival(conn)
            start = since if oldest is None else min(since, oldest)
            fetched = [
                (summary, list(bound.provider.list_payout_lines(summary.payout_ref)))
                for summary in bound.provider.list_payouts(start)
            ]
        done = 0
        for summary, lines in fetched:
            if self._record_one(tenant_id, bound.account_id, summary, lines):
                done += 1
        return done

    def _record_one(
        self,
        tenant_id: TenantId,
        account_id: ProviderAccountId,
        summary: PayoutSummary,
        lines: Sequence[PayoutLine],
    ) -> bool:
        at = self._clock.now()
        try:
            with tenant_tx(self._pool, tenant_id) as conn:
                return self._record(conn, tenant_id, account_id, summary, lines, at=at)
        except pg_errors.RaiseException:
            # The database refused (a month signed meanwhile): nothing of this payout was
            # written. Say so in a transaction of its own.
            with tenant_tx(self._pool, tenant_id) as conn:
                self._alert(conn, AlertCode.DEPOSIT_MISMATCH, tenant_id, at=at)
            return False

    def _record(
        self,
        conn: Conn,
        tenant_id: TenantId,
        account_id: ProviderAccountId,
        summary: PayoutSummary,
        lines: Sequence[PayoutLine],
        *,
        at: datetime,
    ) -> bool:
        stored = repository.payout_by_ref(conn, summary.payout_ref)
        if stored is None:
            if repository.month_is_signed(conn, first_of_month(summary.arrival_date)):
                # A payout the processor puts in a month already signed: the month was
                # signed too early or the processor changed its records. A person looks.
                self._alert(conn, AlertCode.DEPOSIT_MISMATCH, tenant_id, at=at)
                return False
            payout_id = repository.insert_payout(conn, tenant_id, account_id, summary, at=at)
            problems: list[PayoutProblem] = []
        else:
            payout_id = stored.id
            if repository.month_is_signed(conn, first_of_month(stored.arrival_date)):
                return False  # frozen (D37); the self-check still compares it
            same = self._same_facts(stored, account_id, summary)
            if (
                same
                and stored.reconcile_status is ReconcileStatus.MATCHED
                and stored.processor_status == summary.status
            ):
                return False  # already matched to the cent; nothing new
            problems = [] if same else [PayoutProblem.FACTS_CHANGED]
        changed, gone = self._store_lines(conn, tenant_id, payout_id, lines, at=at)
        if gone:
            problems.append(PayoutProblem.LINE_GONE)
        verdict = match_payout(
            amount_cents=summary.amount_cents,
            processor_status=summary.status,
            lines=lines,
            view=repository.SqlLedgerView(conn),
            changed_lines=changed,
            problems=problems,
        )
        self._save_verdict(conn, payout_id, summary, verdict, at=at)
        return True

    @staticmethod
    def _same_facts(
        stored: repository.StoredPayout, account_id: ProviderAccountId, summary: PayoutSummary
    ) -> bool:
        return (
            stored.amount_cents == summary.amount_cents
            and stored.arrival_date == summary.arrival_date
            and stored.provider_account_id == account_id
        )

    @staticmethod
    def _store_lines(
        conn: Conn,
        tenant_id: TenantId,
        payout_id: PayoutId,
        lines: Sequence[PayoutLine],
        *,
        at: datetime,
    ) -> tuple[frozenset[str], bool]:
        """Record lines not seen before. Returns the references of lines the processor now
        reports differently (or under another payout) and whether a recorded line of this
        payout is no longer reported."""
        recorded = repository.lines_of(conn, payout_id)
        changed: set[str] = set()
        for line in lines:
            mine = recorded.get(line.line_ref)
            elsewhere = None if mine is not None else repository.line_by_ref(conn, line.line_ref)
            if mine is None and elsewhere is None:
                repository.insert_line(conn, tenant_id, payout_id, line, at=at)
            elif mine is None or not _same_line(mine.line, line):
                changed.add(line.line_ref)
        reported = {line.line_ref for line in lines}
        return frozenset(changed), bool(set(recorded) - reported)

    def _save_verdict(
        self,
        conn: Conn,
        payout_id: PayoutId,
        summary: PayoutSummary,
        verdict: PayoutVerdict,
        *,
        at: datetime,
    ) -> None:
        recorded = repository.lines_of(conn, payout_id)
        for match in verdict.lines:
            mine = recorded.get(match.line_ref)
            if mine is None:
                continue  # a line recorded under another payout: never relinked from here
            if (mine.gift_id, mine.adjustment_id) != (match.gift_id, match.adjustment_id):
                repository.link_line(
                    conn, match.line_ref, gift_id=match.gift_id, adjustment_id=match.adjustment_id
                )
        repository.set_payout_verdict(
            conn, payout_id, processor_status=summary.status, verdict=verdict, at=at
        )
        if verdict.status is ReconcileStatus.MISMATCH:
            self._alert(conn, AlertCode.DEPOSIT_MISMATCH, payout_id, at=at)

    def payout_verdict(self, conn: Conn, payout_id: PayoutId) -> PayoutVerdict:
        """The verdict on a recorded payout, worked out again from the rows: which lines
        are off and why, for the officers' page and the alert email (codes only).

        It sees only what is recorded. A payout found off for a reason the rows cannot show
        (the processor later reported a line or the payout differently: ``LINE_CHANGED``,
        ``LINE_GONE``, ``FACTS_CHANGED``) keeps ``mismatch`` as its stored status, which is
        the authority; this may then show no line at fault."""
        stored = repository.payout_by_id(conn, payout_id)
        lines = [s.line for s in repository.lines_of(conn, payout_id).values()]
        return match_payout(
            amount_cents=stored.amount_cents,
            processor_status=stored.processor_status,
            lines=lines,
            view=repository.SqlLedgerView(conn),
        )

    # --- Month sign-off ---------------------------------------------------------------------

    def sign_off_month(self, conn: Conn, month: date, *, by: UserId, at: datetime) -> int:
        """Record ``by``'s sign-off of ``month``. ``Conflict`` if the month has not ended in
        the church's time zone, if ``by`` is not an active church user or has already
        signed it, or if the database refuses because a payout of the month is pending or
        mismatched. The caller has an allowing ``SIGN_OFF_MONTH`` decision for ``by``."""
        _require_month(month)
        church = repository.church(conn)
        end = next_month(month)
        if local_date(at, church.time_zone) < end:
            raise Conflict("a month can be signed off only once it has ended")
        if not repository.user_is_active(conn, by):
            raise Conflict("only an active church user can sign off a month")
        if repository.has_signed(conn, month, by):
            raise Conflict("this person has already signed off this month")
        totals = repository.month_totals(conn, month, end)
        try:
            with conn.transaction():
                repository.insert_signoff(
                    conn, church.tenant_id, month, by=by, at=at, totals=totals
                )
        except pg_errors.RaiseException as exc:
            raise Conflict("a payout of this month is unchecked or does not match") from exc
        return repository.signoff_count(conn, month)

    def signoff_status(self, conn: Conn, month: date) -> MonthSignoffStatus:
        """How many have signed ``month`` and how many the church's policy requires."""
        _require_month(month)
        church = repository.church(conn)
        return MonthSignoffStatus(
            month=month,
            signed=repository.signoff_count(conn, month),
            required=church.policy.signoffs_required,
        )

    # --- The self-check (M7) ------------------------------------------------------------------

    def self_check(self, tenant_id: TenantId) -> bool:
        return self.run_self_check(tenant_id).ok

    def run_self_check(self, tenant_id: TenantId) -> SelfCheckReport:
        """Every check, in one church transaction; one ``self_check_failed`` alert (per day)
        if anything other than an unreachable processor was found."""
        now = self._clock.now()
        with tenant_tx(self._pool, tenant_id) as conn:
            findings = ledger_findings(conn, now=now)
            findings += self._gifts_against_processor(conn, tenant_id, now=now)
            findings += self._payouts_against_processor(conn, tenant_id, now=now)
            report = SelfCheckReport(tuple(sorted(set(findings))))
            if report.alarming:
                self._alert(conn, AlertCode.SELF_CHECK_FAILED, tenant_id, at=now)
        return report

    def _gifts_against_processor(
        self, conn: Conn, tenant_id: TenantId, *, now: datetime
    ) -> list[Finding]:
        rows = conn.execute(
            "select g.id, g.provider_account_id, g.payment_ref, g.total_cents,"
            " exists (select 1 from adjustments a where a.gift_id = g.id"
            "   and a.kind = %s and a.processor_ref = g.payment_ref)"
            " from gifts g where g.status = %s and g.succeeded_at >= %s"
            " order by g.provider_account_id, g.succeeded_at, g.id",
            (AdjustmentKind.RETURN.value, GiftStatus.SUCCEEDED.value, now - LOOKBACK),
        ).fetchall()
        found: list[Finding] = []
        providers: dict[object, PaymentProvider | None] = {}
        for gift_id, account_id, payment_ref, total, has_return in rows:
            if account_id not in providers:
                providers[account_id] = self._provider_of(
                    conn, tenant_id, ProviderAccountId(account_id), found
                )
            provider = providers[account_id]
            if provider is None:
                continue
            try:
                payment = provider.fetch_payment(str(payment_ref))
            except ProviderError:
                found.append(Finding(FindingCode.PROCESSOR_UNREACHABLE, str(account_id)))
                providers[account_id] = None
                continue
            if payment.status is not PaymentStatus.SUCCEEDED or payment.amount_cents != total:
                found.append(Finding(FindingCode.PROCESSOR_DISAGREES, str(gift_id)))
            elif payment.returned_after_success and not has_return:
                found.append(Finding(FindingCode.RETURN_NOT_RECORDED, str(gift_id)))
        return found

    def _provider_of(
        self, conn: Conn, tenant_id: TenantId, account_id: ProviderAccountId, found: list[Finding]
    ) -> PaymentProvider | None:
        try:
            return self._providers.provider_for_account(tenant_id, conn, account_id).provider
        except (NotFound, ProviderError):
            found.append(Finding(FindingCode.PROCESSOR_UNREACHABLE, str(account_id)))
            return None

    def _payouts_against_processor(
        self, conn: Conn, tenant_id: TenantId, *, now: datetime
    ) -> list[Finding]:
        try:
            bound = self._providers.provider_for(tenant_id, conn)
        except SwitchedOff:
            return []  # no active account: nothing new can be paid out to compare
        zone = repository.church(conn).time_zone
        try:
            summaries = list(bound.provider.list_payouts(local_date(now - LOOKBACK, zone)))
        except ProviderError:
            return [Finding(FindingCode.PROCESSOR_UNREACHABLE, str(bound.account_id))]
        found: list[Finding] = []
        for summary in summaries:
            stored = repository.payout_by_ref(conn, summary.payout_ref)
            if stored is None:
                if summary.created_at <= now - PAYOUT_SETTLE:
                    found.append(Finding(FindingCode.PAYOUT_NOT_RECORDED, summary.payout_ref))
            elif not self._same_facts(stored, bound.account_id, summary):
                found.append(Finding(FindingCode.PAYOUT_DIFFERS, str(stored.id)))
        return found


_LINE_FACTS = (
    "payout_ref",
    "category",
    "gross_cents",
    "fee_cents",
    "payment_ref",
    "source_ref",
    "fee_billed_separately",
)


def _same_line(a: PayoutLine, b: PayoutLine) -> bool:
    return all(getattr(a, name) == getattr(b, name) for name in _LINE_FACTS)
