# SPDX-License-Identifier: AGPL-3.0-or-later
"""``Reconciler``: P08's implementation of ``contracts.reconcile.ReconcileApi``.

Built once at start-up with the pool, the clock, the ``ProviderFactory`` (P04), P11's
``enqueue_email``, the ``KeyVault`` (which ``enqueue_email`` and the audit writer need), P10's
audit writer and P01's ``TenancyApi`` (the church's zone, policy and fee rates). Every alert is
an ``officer_alert`` queued in the same transaction as the change it is about; it is
de-duplicated per (alert, subject, day).

**No transaction is open while the processor is called (R5).** A payout pull opens the
church's processor accounts in one short transaction (opening a key is audited there), lists
payouts and lines with none open, then records each payout in its own transaction (R2). The
self-check does the same: read, call, then compare and alert in a new transaction.

**One stuck payout never blocks the others (R2).** A payout the database refuses or the
processor will not list is counted in ``stuck_items`` (``StuckKind.PAYOUT``; a processor
account whose payouts cannot be listed at all, ``StuckKind.PAYOUT_ACCOUNT``), alerted the first
time, set aside after ``SET_ASIDE_AFTER_TRIES`` with one ``item_set_aside`` alert, and skipped
until a person resolves it; the self-check reports it every day meanwhile (R1).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING, Final, Protocol
from uuid import UUID

from psycopg import Error as DbError
from psycopg import errors as pg_errors

from giving.contracts.audit import AuditFunction, SubjectRef
from giving.contracts.authz import Action, ChurchPolicy, Principal, PrincipalKind
from giving.contracts.email import AlertCode, EnqueueEmail, Recipient, RecipientKind, TemplateKind
from giving.contracts.ledger import AdjustmentKind, GiftStatus
from giving.contracts.provider import (
    BoundProvider,
    MethodKind,
    PaymentProvider,
    PaymentStatus,
    PayoutLine,
    PayoutLineCategory,
    PayoutStatus,
    PayoutSummary,
    ProviderError,
    ProviderFactory,
)
from giving.contracts.reasons import LineAcknowledgement
from giving.contracts.reconcile import (
    NOT_A_GIFT,
    ChangeToExplain,
    DepositLine,
    LineToExplain,
    MonthSignoff,
    PayoutListing,
    UnmatchedLine,
)
from giving.contracts.scheduler import ADVISORY_TRY_LOCK, LockName, lock_text
from giving.contracts.settings import FeeRate, RateCheck, fee_rate_for
from giving.contracts.states import ReconcileStatus
from giving.contracts.stuck import StuckKind
from giving.contracts.tenancy import TenantSettings
from giving.core.clock import Clock, local_date, zone
from giving.core.errors import Conflict, GivingError, InvalidInput, NotFound
from giving.core.ids import PayoutId, PayoutLineId, ProviderAccountId, TenantId, UserId
from giving.core.money import SignedCents
from giving.db.pool import Conn, Pool
from giving.db.stuck import stuck_items
from giving.db.tx import tenant_tx
from giving.providers.activation import AccountNotConfirmed
from giving.reconcile import rate, repository
from giving.reconcile.matching import (
    NEVER_ARRIVED,
    ExpectedRate,
    LineMatch,
    LineProblem,
    PayoutProblem,
    PayoutVerdict,
    match_payout,
)
from giving.reconcile.selfcheck import (
    LOOKBACK,
    PAYOUT_SETTLE,
    Finding,
    FindingCode,
    SelfCheckReport,
    ledger_findings,
    release_held,
    standing_findings,
)

if TYPE_CHECKING:
    from giving.contracts.provider import PaymentState
    from giving.contracts.vault import KeyVault

_UNLOCK: Final = "select pg_advisory_unlock(hashtextextended(%s, 0))"

PULL_LOOKBACK_LIMIT: Final = timedelta(days=100)
"""How far back a pull ever looks for open payouts (review F7). An older payout still open
is listed by the self-check and settled by an officer's acknowledgement, not re-fetched."""

ACTOR_LABEL: Final = "reconcile"
REOPENED: Final = "payout.reopened"
STATUS_CHANGE_ACKNOWLEDGED: Final = "payout.status_change_acknowledged"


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


MONTH_YEARS: Final = range(2000, 2201)
"""The years a month may be in (the totals' ``Period`` range; I2-D8: ``9999-12`` ended in
year 10000, which ``date`` cannot hold, and broke the page)."""


def _require_month(month: date) -> None:
    if month.day != 1:
        raise InvalidInput("a month is given as its first day")
    if month.year not in MONTH_YEARS:
        raise InvalidInput("a month out of range")


def error_code(exc: BaseException) -> str:
    """An exception's class name as a code (``RaiseException`` -> ``raise_exception``)."""
    return re.sub(r"(?<!^)(?=[A-Z])", "_", type(exc).__name__).lower()


class SignedMonthError(GivingError):
    """A payout the processor puts in a month already signed: never recorded (D37)."""


_ITEM_ERRORS: Final = (DbError, GivingError)
"""What one payout may fail with without stopping the others (R2)."""


class TenancyReads(Protocol):
    """The part of ``contracts.tenancy.TenancyApi`` P08 calls (package-contracts: P08 may
    call ``TenancyApi.get_policy``; the zone and fee rates come with the settings)."""

    def get_settings(self, conn: Conn) -> TenantSettings: ...
    def get_policy(self, conn: Conn) -> ChurchPolicy: ...


@dataclass(frozen=True, slots=True)
class _Fetched:
    account_id: ProviderAccountId
    summary: PayoutSummary
    lines: list[PayoutLine] | None  # None: its month is signed; only its status matters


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
        audit: AuditFunction | None = None,
        tenancy: TenancyReads | None = None,
    ) -> None:
        if audit is None:  # the wiring map passes none yet (see the hand-back)
            from giving.audit import audit as default_audit

            audit = default_audit
        if tenancy is None:
            from giving.tenancy import Tenancy

            tenancy = Tenancy()
        self._pool = pool
        self._clock = clock
        self._providers = providers
        self._enqueue = enqueue_email
        self._vault = vault
        self._audit = audit
        self._tenancy = tenancy

    # --- Alerts and the audit log ------------------------------------------------------

    def _alert(
        self,
        conn: Conn,
        code: AlertCode,
        subject: object,
        *,
        at: datetime,
        to: RecipientKind = RecipientKind.OFFICERS,
    ) -> None:
        zone_name = self._tenancy.get_settings(conn).time_zone
        self._enqueue(
            conn,
            kind=TemplateKind.OFFICER_ALERT,
            recipient=Recipient(to),
            params={
                "alert": code.value,
                "subject_id": str(subject),
                "day": local_date(at, zone_name).isoformat(),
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
        zone_name = self._tenancy.get_settings(conn).time_zone
        row = rate.decide(
            repository.read_rate(conn, lock=True),
            entered=entered_card_rate,
            approved_on=approved_on,
            at=at,
            zone=zone_name,
        )
        repository.write_rate(conn, row)
        return RateCheck(row.state, row.entered)

    def record_rate_applied(self, conn: Conn, *, applied_on: date, at: datetime) -> RateCheck:
        zone_name = self._tenancy.get_settings(conn).time_zone
        row = rate.applied(
            repository.read_rate(conn, lock=True), applied_on=applied_on, at=at, zone=zone_name
        )
        repository.write_rate(conn, row)
        return RateCheck(row.state, row.entered)

    def observe_payment_fee(self, conn: Conn, payment: PaymentState, *, at: datetime) -> None:
        settings = self._tenancy.get_settings(conn)
        outcome = rate.judge(
            repository.read_rate(conn, lock=True),
            payment,
            standard=settings.fee_rates.card,
            at=at,
            zone=settings.time_zone,
        )
        if outcome.row is not None and (
            not outcome.counts
            or repository.count_rate_payment(conn, settings.tenant_id, payment.payment_ref, at=at)
        ):
            repository.write_rate(conn, outcome.row)
        if outcome.raises_alarm:
            self._alert(conn, AlertCode.RATE_MISMATCH, settings.tenant_id, at=at)

    def _expected_rate(self, conn: Conn, settings: TenantSettings) -> ExpectedRate:
        check = self.get_rate_check(conn)

        def expected(kind: MethodKind) -> FeeRate:
            return fee_rate_for(kind, None, settings.fee_rates, check)

        return expected

    # --- Payouts ------------------------------------------------------------------------

    def pull_payouts(self, tenant_id: TenantId, *, since: date) -> int:
        """Under ``LockName.PAYOUT_PULL`` (another worker holding it: return 0 at once).
        See the module docstring for the transactions. Looks back to ``since``, and further
        to the oldest payout still pending or mismatched in an unsigned month, but never
        more than ``PULL_LOOKBACK_LIMIT``. Returns how many payouts were recorded or checked
        again (a payout already matched and unchanged is left as it is). Each account read
        whole, every payout of it recorded, gets a ``payout_pulls`` row: month sign-off's
        proof (F5)."""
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
        at = self._clock.now()
        failures: list[tuple[_Subject, str]] = []
        bound: list[BoundProvider] = []
        with tenant_tx(self._pool, tenant_id) as conn:
            today = local_date(at, self._tenancy.get_settings(conn).time_zone)
            aside = {
                (item.kind, item.subject_id)
                for item in stuck_items.set_aside_items(conn)
                if item.kind in {StuckKind.PAYOUT, StuckKind.PAYOUT_ACCOUNT}
            }
            for account_id in self._providers.accounts_to_visit(conn):
                if (StuckKind.PAYOUT_ACCOUNT, str(account_id)) in aside:
                    continue
                try:
                    bound.append(self._providers.provider_for_account(tenant_id, conn, account_id))
                except (NotFound, ProviderError) as exc:
                    failures.append((_account_subject(account_id), error_code(exc)))
            oldest = repository.oldest_open_arrival(conn, not_before=today - PULL_LOOKBACK_LIMIT)
            signed = repository.signed_months(conn)
        start = since if oldest is None else min(since, oldest)
        fetched: list[_Fetched] = []
        visited: list[ProviderAccountId] = []
        troubled: set[ProviderAccountId] = set()  # an account the pull did not read whole
        for account in bound:  # no transaction open (R5)
            try:
                summaries = list(account.provider.list_payouts(start))
            except ProviderError as exc:
                failures.append((_account_subject(account.account_id), error_code(exc)))
                continue
            visited.append(account.account_id)
            for summary in summaries:
                if (StuckKind.PAYOUT, summary.payout_ref) in aside:
                    troubled.add(account.account_id)
                    continue
                if first_of_month(summary.arrival_date) in signed:
                    fetched.append(_Fetched(account.account_id, summary, None))
                    continue
                try:
                    lines = list(account.provider.list_payout_lines(summary.payout_ref))
                except ProviderError as exc:
                    failures.append(((StuckKind.PAYOUT, summary.payout_ref), error_code(exc)))
                    troubled.add(account.account_id)
                    continue
                fetched.append(_Fetched(account.account_id, summary, lines))
        done = 0
        for item in fetched:
            recorded = self._record_one(tenant_id, item, at=at)
            if recorded is None:
                troubled.add(item.account_id)
            done += bool(recorded)
        with tenant_tx(self._pool, tenant_id) as conn:
            for account_id in visited:
                stuck_items.resolve(
                    conn, kind=StuckKind.PAYOUT_ACCOUNT, subject_id=str(account_id), at=at
                )
            for account in bound:
                if account.account_id in visited and (account.account_id not in troubled):
                    # Every payout of this account was read and recorded: sign-off may rely
                    # on it (review F5; migration 0003).
                    repository.record_pull(conn, tenant_id, account.account_id, start, at=at)
            for subject, code in failures:
                self._failed(conn, subject, code, at=at)
        return done

    def _failed(self, conn: Conn, subject: _Subject, code: str, *, at: datetime) -> None:
        """Count one failure of a payout (``StuckKind.PAYOUT``, its reference) or of a
        processor account whose payouts could not be listed (``StuckKind.PAYOUT_ACCOUNT``,
        its id); alert the first time and when it is set aside (R1, R2)."""
        kind, about = subject
        state = stuck_items.record_failure(
            conn, kind=kind, subject_id=about, error_code=code, at=at
        )
        if state.tries == 1:
            self._alert(conn, AlertCode.DEPOSIT_MISMATCH, about, at=at)
        if state.newly_set_aside:
            self._alert(conn, AlertCode.ITEM_SET_ASIDE, about, at=at)

    def _record_one(self, tenant_id: TenantId, item: _Fetched, *, at: datetime) -> bool | None:
        """Record one payout in its own transaction: whether anything was new, or ``None``
        if it could not be recorded (counted and alerted; the others go on, R2)."""
        ref = item.summary.payout_ref
        try:
            with tenant_tx(self._pool, tenant_id) as conn:
                done = self._record(conn, tenant_id, item, at=at)
                stuck_items.resolve(conn, kind=StuckKind.PAYOUT, subject_id=ref, at=at)
                return done
        except _ITEM_ERRORS as exc:
            # Nothing of this payout was written (for example the database refused it in
            # a month signed meanwhile). Counted, alerted, and the others go on (R2).
            signed = isinstance(exc, pg_errors.RaiseException | SignedMonthError)
            code = "signed_month" if signed else error_code(exc)
            with tenant_tx(self._pool, tenant_id) as conn:
                self._failed(conn, (StuckKind.PAYOUT, ref), code, at=at)
            return None

    def _record(self, conn: Conn, tenant_id: TenantId, item: _Fetched, *, at: datetime) -> bool:
        summary = item.summary
        stored = repository.payout_by_ref(conn, summary.payout_ref)
        lines = item.lines
        if stored is None:
            if lines is None or repository.month_is_signed(
                conn, first_of_month(summary.arrival_date)
            ):
                # A payout the processor puts in a month already signed: the month was
                # signed too early or the processor changed its records. A person looks.
                raise SignedMonthError("a payout arrived in a month already signed")
            payout_id = repository.insert_payout(conn, tenant_id, item.account_id, summary, at=at)
            problems: list[PayoutProblem] = []
        else:
            payout_id = stored.id
            if repository.month_is_signed(conn, first_of_month(stored.arrival_date)):
                return self._signed_payout(conn, tenant_id, stored, summary, at=at)
            recorded = repository.lines_of(conn, stored.id)
            if lines is None:  # the processor moved it into a signed month
                lines = [s.line for s in recorded.values()]
            same = _same_facts(stored, item.account_id, summary)
            if (
                same
                and stored.reconcile_status is ReconcileStatus.MATCHED
                and stored.processor_status == summary.status
                and _same_line_set(recorded, lines)
            ):
                return False  # already matched to the cent; nothing new
            problems = [] if same else [PayoutProblem.FACTS_CHANGED]
        changed, gone = _store_lines(conn, tenant_id, payout_id, lines, at=at)
        if gone:
            problems.append(PayoutProblem.LINE_GONE)
        self._refunds_seen(conn, tenant_id, payout_id, lines, at=at)
        acknowledged = frozenset(
            ref for ref, s in repository.lines_of(conn, payout_id).items() if s.acknowledged
        )
        verdict = match_payout(
            amount_cents=summary.amount_cents,
            processor_status=summary.status,
            lines=lines,
            view=repository.SqlLedgerView(conn),
            payout_ref=summary.payout_ref,
            changed_lines=changed,
            acknowledged=acknowledged,
            problems=problems,
            expected_rate=self._expected_rate(conn, self._tenancy.get_settings(conn)),
        )
        self._save_verdict(conn, payout_id, summary.status, verdict, previous=stored, at=at)
        return True

    def _refunds_seen(
        self,
        conn: Conn,
        tenant_id: TenantId,
        payout_id: PayoutId,
        lines: Sequence[PayoutLine],
        *,
        at: datetime,
    ) -> None:
        """Hardening fix A item 4 (R3 F4): a payment that was no gift's and that the
        processor's own refund line in this deposit shows refunded in full is resolved by
        the program (``refund_seen``), recorded (``unmatched.refund_seen``) and its gift, if
        it named one, taken off the people's list. Its charge and refund lines then explain
        each other, so one giver's second payment never blocks the month for good."""
        for payment_ref, gift_id in repository.refunds_seen(conn, lines, at=at):
            self._audit(
                conn,
                actor=Principal(kind=PrincipalKind.SYSTEM, tenant_id=tenant_id, label="reconcile"),
                action="unmatched.refund_seen",
                subject=SubjectRef("payment", payment_ref),
                data={"payout_id": str(payout_id)},
                occurred_at=at,
                vault=self._vault,
            )
            if gift_id is not None:
                stuck_items.resolve(conn, kind=StuckKind.MONEY_HELD, subject_id=str(gift_id), at=at)

    def _signed_payout(
        self,
        conn: Conn,
        tenant_id: TenantId,
        stored: repository.StoredPayout,
        summary: PayoutSummary,
        *,
        at: datetime,
    ) -> bool:
        """A signed month never changes (D37). A new status from the processor is recorded
        beside it, alerted and audited once, and stays an open question for an officer
        until acknowledged (decision 8; review F1)."""
        known = repository.latest_known_status(conn, stored)
        if summary.status == known or not repository.record_status_change(
            conn, tenant_id, stored.id, from_status=known, to_status=summary.status, at=at
        ):
            return False
        self._alert(conn, AlertCode.PAYOUT_REOPENED, stored.id, at=at)
        self._audit(
            conn,
            actor=Principal(kind=PrincipalKind.SYSTEM, tenant_id=tenant_id, label=ACTOR_LABEL),
            action=REOPENED,
            subject=SubjectRef(kind="payout", id=str(stored.id)),
            data={
                "payout_id": str(stored.id),
                "month": first_of_month(stored.arrival_date).isoformat(),
                "from_status": known.value,
                "to_status": summary.status.value,
            },
            occurred_at=at,
            vault=self._vault,
        )
        return True

    def _save_verdict(
        self,
        conn: Conn,
        payout_id: PayoutId,
        processor_status: PayoutStatus,
        verdict: PayoutVerdict,
        *,
        previous: repository.StoredPayout | None,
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
            conn,
            payout_id,
            processor_status=processor_status,
            verdict=verdict,
            at=at,
        )
        # Alert when the verdict changes, not every day (review F7).
        changed = (
            previous is None
            or previous.reconcile_status is not verdict.status
            or previous.mismatch_cents != verdict.mismatch_cents
        )
        if verdict.status is ReconcileStatus.MISMATCH and changed:
            self._alert(conn, AlertCode.DEPOSIT_MISMATCH, payout_id, at=at)

    def payout_verdict(self, conn: Conn, payout_id: PayoutId) -> PayoutVerdict:
        """The verdict on a recorded payout, worked out again from the rows: which lines
        are off and why, and which fees are flagged, for the officers' page and the alert
        email (codes only).

        It sees only what is recorded. A payout found off for a reason the rows cannot show
        (the processor later reported a line or the payout differently: ``LINE_CHANGED``,
        ``LINE_GONE``, ``FACTS_CHANGED``) keeps ``mismatch`` as its stored status, which is
        the authority; this may then show no line at fault."""
        stored = repository.payout_by_id(conn, payout_id)
        recorded = repository.lines_of(conn, payout_id)
        return match_payout(
            amount_cents=stored.amount_cents,
            processor_status=repository.latest_known_status(conn, stored),
            lines=[s.line for s in recorded.values()],
            view=repository.SqlLedgerView(conn),
            payout_ref=stored.ref,
            acknowledged=frozenset(ref for ref, s in recorded.items() if s.acknowledged),
            expected_rate=self._expected_rate(conn, self._tenancy.get_settings(conn)),
        )

    # --- An officer explains a line (decision 8) -------------------------------------------

    def acknowledge_line(
        self,
        conn: Conn,
        line_id: PayoutLineId,
        *,
        code: LineAcknowledgement,
        note_sealed: bytes,
        by: Principal,
        at: datetime,
    ) -> None:
        """See the contract. Refuses (``InvalidInput``) a charge line (a gift's money is fixed
        in the ledger, never acknowledged) and an empty note; (``Conflict``) a line already
        acknowledged or already explained, someone not an active church user, a signed
        month, a payout's own line unless the payout never arrived and the code is
        ``payout_failed``, and a payout whose stored verdict the rows no longer show (the
        processor changed its report: the next pull must see it first). Writes the
        ``acknowledge_deposit_line`` audit entry in the caller's transaction."""
        if not note_sealed:
            raise InvalidInput("an acknowledgement needs the officer's note")
        user = _church_user(conn, by)
        stored_line = repository.line_by_id(conn, line_id)
        line = stored_line.line
        if line.category is PayoutLineCategory.CHARGE:
            raise InvalidInput("a gift's line is never acknowledged")
        if stored_line.acknowledged:
            raise Conflict("this line is already acknowledged")
        if not repository.user_is_active(conn, user):
            raise Conflict("only an active church user can acknowledge a line")
        payout = repository.payout_by_id(conn, stored_line.payout_id)
        if repository.month_is_signed(conn, first_of_month(payout.arrival_date)):
            raise Conflict("the month of this payout is signed off")
        before = self.payout_verdict(conn, payout.id)
        if (before.status, before.mismatch_cents) != (
            payout.reconcile_status,
            payout.mismatch_cents,
        ):
            raise Conflict("this payout must be pulled again before a line is acknowledged")
        mine = _match_of(before.lines, line.line_ref)
        if line.category is PayoutLineCategory.PAYOUT:
            if payout.processor_status not in NEVER_ARRIVED:
                raise Conflict("only a payout that never arrived is acknowledged by its line")
            if code is not LineAcknowledgement.PAYOUT_FAILED:
                raise InvalidInput("a payout that never arrived is acknowledged as payout_failed")
        elif mine.problem is None:
            raise Conflict("this line is already explained")
        try:
            with conn.transaction():
                repository.acknowledge_line(
                    conn, line_id, code=code, note_sealed=note_sealed, by=user, at=at
                )
        except pg_errors.RaiseException as exc:
            raise Conflict("the database refused the acknowledgement") from exc
        after = self.payout_verdict(conn, payout.id)
        self._save_verdict(conn, payout.id, payout.processor_status, after, previous=payout, at=at)
        self._audit(
            conn,
            actor=by,
            action=Action.ACKNOWLEDGE_DEPOSIT_LINE.value,
            subject=SubjectRef(kind="payout_line", id=str(line_id)),
            data={"payout_id": str(payout.id), "line_id": str(line_id), "ack_code": code.value},
            occurred_at=at,
            vault=self._vault,
        )

    def acknowledge_status_change(
        self,
        conn: Conn,
        change_id: UUID,
        *,
        code: LineAcknowledgement,
        note_sealed: bytes,
        by: Principal,
        at: datetime,
    ) -> PayoutId:
        """See the contract: the code, the sealed note and who, once, with the
        ``payout.status_change_acknowledged`` audit entry in the caller's transaction."""
        if not note_sealed:
            raise InvalidInput("an acknowledgement needs the officer's note")
        user = _church_user(conn, by)
        if not repository.user_is_active(conn, user):
            raise Conflict("only an active church user can acknowledge a change")
        payout_id = repository.acknowledge_status_change(
            conn, change_id, code=code, note_sealed=note_sealed, by=user, at=at
        )
        if payout_id is None:
            raise NotFound("no such change waiting for an acknowledgement")
        self._audit(
            conn,
            actor=by,
            action=STATUS_CHANGE_ACKNOWLEDGED,
            subject=SubjectRef(kind="payout", id=str(payout_id)),
            data={
                "payout_id": str(payout_id),
                "change_id": str(change_id),
                "ack_code": code.value,
            },
            occurred_at=at,
            vault=self._vault,
        )
        return payout_id

    def deposit_lines(self, conn: Conn, payout_id: PayoutId) -> list[DepositLine]:
        repository.payout_by_id(conn, payout_id)  # NotFound for another church's payout
        return repository.deposit_lines(conn, payout_id)

    # --- The steward explains a payment no gift's (fix-round-3 item 4) ----------------------

    def unmatched_line(
        self, conn: Conn, payout_id: PayoutId, line_id: PayoutLineId
    ) -> UnmatchedLine:
        """See the contract. The line must be this payout's, and its verdict must be "an
        unmatched payment waiting for a decision" as the stored verdict says."""
        stored_line = repository.line_by_id(conn, line_id)
        if stored_line.payout_id != payout_id:
            raise NotFound("no such deposit line")
        payout = repository.payout_by_id(conn, payout_id)
        before = self.payout_verdict(conn, payout_id)
        if (before.status, before.mismatch_cents) != (
            payout.reconcile_status,
            payout.mismatch_cents,
        ):
            raise Conflict("this payout must be pulled again before a line is explained")
        mine = _match_of(before.lines, stored_line.line.line_ref)
        payment_ref = stored_line.line.payment_ref
        if mine.problem is not LineProblem.UNMATCHED_PAYMENT_OPEN or payment_ref is None:
            raise NotFound("no payment to explain on this line")
        return UnmatchedLine(payment_ref, repository.claimed_gift(conn, payment_ref))

    def recheck_payout(self, conn: Conn, payout_id: PayoutId, *, at: datetime) -> None:
        payout = repository.payout_by_id(conn, payout_id)
        after = self.payout_verdict(conn, payout_id)
        self._save_verdict(conn, payout_id, payout.processor_status, after, previous=payout, at=at)

    # --- Month sign-off ---------------------------------------------------------------------

    def signoffs(self, conn: Conn) -> list[MonthSignoff]:
        rows = conn.execute(
            "select month, signed_by, signed_at from month_signoffs order by month, signed_at, id"
        ).fetchall()
        return [MonthSignoff(r[0], UserId(r[1]), r[2]) for r in rows]

    def list_payouts(self, conn: Conn, *, limit: int = 100) -> list[PayoutListing]:
        rows = conn.execute(
            "select id, arrival_date, amount_cents, processor_status, reconcile_status"
            " from payouts order by arrival_date desc, id limit %s",
            (limit,),
        ).fetchall()
        return [
            PayoutListing(PayoutId(r[0]), r[1], SignedCents(r[2]), str(r[3]), str(r[4]))
            for r in rows
        ]

    def lines_to_explain(self, conn: Conn) -> list[LineToExplain]:
        rows = conn.execute(
            "select l.id, l.payout_id, l.category, l.net_cents from payout_lines l"
            " join payouts p on p.id = l.payout_id"
            " where l.ack_code is null and l.gift_id is null and l.adjustment_id is null"
            " and l.category = any(%s) and p.reconcile_status = 'mismatch'"
            " order by l.created_at, l.id",
            (sorted(c.value for c in NOT_A_GIFT),),
        ).fetchall()
        return [
            LineToExplain(
                PayoutLineId(r[0]), PayoutId(r[1]), PayoutLineCategory(r[2]), SignedCents(r[3])
            )
            for r in rows
        ]

    def payments_to_explain(self, conn: Conn) -> list[tuple[datetime, str, PayoutId | None]]:
        """Every payment still waiting for a decision (an open unmatched payment; fix A item
        4): when it was seen, why it is no gift's (a code), and the deposit that holds it,
        if one does yet. No amount and no giver: the officers' screen and the operator's
        command list these, and only the steward explains one, from the deposit's lines."""
        rows = conn.execute(
            "select u.seen_at, u.reason_code,"
            " (select l.payout_id from payout_lines l where l.payment_ref = u.payment_ref"
            "  and l.category = 'charge' order by l.created_at limit 1)"
            " from unmatched_payments u where u.status = 'open' order by u.seen_at, u.id"
        ).fetchall()
        return [(r[0], str(r[1]), None if r[2] is None else PayoutId(r[2])) for r in rows]

    def changes_to_explain(self, conn: Conn) -> list[ChangeToExplain]:
        rows = conn.execute(
            "select id, payout_id, from_status, to_status from payout_status_changes"
            " where ack_code is null order by seen_at, id"
        ).fetchall()
        return [ChangeToExplain(r[0], PayoutId(r[1]), str(r[2]), str(r[3])) for r in rows]

    def sign_off_month(self, conn: Conn, month: date, *, by: UserId, at: datetime) -> int:
        """Record ``by``'s sign-off of ``month``. ``Conflict`` if the month has not ended in
        the church's time zone, if ``by`` is not an active church user or has already
        signed it, if no payout pull has seen the month's payouts since the month ended
        plus ``PAYOUT_SETTLE`` (review F5), if the month's totals do not add up (review F15),
        or if the database refuses because a payout of the month is pending or mismatched.
        The payouts lock is taken before the totals are read (review F6). The caller has an
        allowing ``SIGN_OFF_MONTH`` decision for ``by``."""
        _require_month(month)
        settings = self._tenancy.get_settings(conn)
        end = next_month(month)
        if local_date(at, settings.time_zone) < end:
            raise Conflict("a month can be signed off only once it has ended")
        if not repository.user_is_active(conn, by):
            raise Conflict("only an active church user can sign off a month")
        if repository.has_signed(conn, month, by):
            raise Conflict("this person has already signed off this month")
        repository.lock_payouts(conn, settings.tenant_id)
        settled = datetime.combine(end, time(0), zone(settings.time_zone)) + PAYOUT_SETTLE
        accounts = self._providers.accounts_to_visit(conn)
        if not repository.pulled_since(conn, month, end, since=settled, accounts=accounts):
            raise Conflict("payouts must be pulled once the month has settled")
        totals, adds_up = repository.month_totals(conn, month, end)
        if not adds_up:
            raise Conflict("the month's lines do not add up to its payouts")
        try:
            with conn.transaction():
                repository.insert_signoff(
                    conn, settings.tenant_id, month, by=by, at=at, totals=totals
                )
        except pg_errors.RaiseException as exc:
            raise Conflict("a payout of this month is unchecked or does not match") from exc
        return repository.signoff_count(conn, month)

    def signoff_status(self, conn: Conn, month: date) -> MonthSignoffStatus:
        """How many have signed ``month`` and how many the church's policy requires."""
        _require_month(month)
        return MonthSignoffStatus(
            month=month,
            signed=repository.signoff_count(conn, month),
            required=self._tenancy.get_policy(conn).signoffs_required,
        )

    # --- The self-check (M7) ------------------------------------------------------------------

    def self_check(self, tenant_id: TenantId) -> bool:
        return self.run_self_check(tenant_id).ok

    def run_self_check(self, tenant_id: TenantId) -> SelfCheckReport:
        """Every check; one ``self_check_failed`` alert (per day) if anything other than a
        quiet finding was made. Reads in one transaction, calls the processor with none
        open, compares and alerts in a second (R5)."""
        now = self._clock.now()
        found: list[Finding] = []
        with tenant_tx(self._pool, tenant_id) as conn:
            zone_name = self._tenancy.get_settings(conn).time_zone
            found += ledger_findings(conn, now=now)
            release_held(conn, stuck_items, now=now)
            found += standing_findings(conn, set_aside=stuck_items.set_aside_items(conn))
            gifts = _recent_gifts(conn, now=now)
            accounts = set(self._providers.accounts_to_visit(conn))
            providers: dict[ProviderAccountId, PaymentProvider | None] = {}
            for account_id in sorted(accounts | {g[1] for g in gifts}, key=str):
                providers[account_id] = self._open(conn, tenant_id, account_id, found)
        found += _gifts_against_processor(gifts, providers)
        summaries: list[tuple[ProviderAccountId, PayoutSummary]] = []
        since = local_date(now - LOOKBACK, zone_name)
        for account_id in sorted(accounts, key=str):
            provider = providers[account_id]
            if provider is None:
                continue
            try:
                summaries += [(account_id, s) for s in provider.list_payouts(since)]
            except ProviderError:
                found.append(Finding(FindingCode.PROCESSOR_UNREACHABLE, str(account_id)))
        with tenant_tx(self._pool, tenant_id) as conn:
            found += _payouts_against_processor(conn, summaries, now=now)
            report = SelfCheckReport(tuple(sorted(set(found))))
            if report.alarming:
                self._alert(conn, AlertCode.SELF_CHECK_FAILED, tenant_id, at=now)
            for finding in report.findings:
                if finding.code is FindingCode.ACCOUNT_NOT_CONFIRMED:
                    self._alert(
                        conn, AlertCode.ACCOUNT_NOT_CONFIRMED, finding.subject_id, at=now,
                        to=RecipientKind.OFFICERS_AND_CONTACT,
                    )  # fmt: skip
        return report

    def _open(
        self, conn: Conn, tenant_id: TenantId, account_id: ProviderAccountId, found: list[Finding]
    ) -> PaymentProvider | None:
        try:
            return self._providers.provider_for_account(tenant_id, conn, account_id).provider
        except AccountNotConfirmed:
            found.append(Finding(FindingCode.ACCOUNT_NOT_CONFIRMED, str(account_id)))
            return None
        except (NotFound, ProviderError):
            found.append(Finding(FindingCode.PROCESSOR_UNREACHABLE, str(account_id)))
            return None


# --- Helpers ----------------------------------------------------------------------------------


def _church_user(conn: Conn, by: Principal) -> UserId:
    """The church user acting in ``conn``'s church (an acknowledgement is a person's)."""
    if by.kind is not PrincipalKind.USER or by.user_id is None:
        raise InvalidInput("an acknowledgement is made by a church user")
    if not repository.is_this_church(conn, by.tenant_id):
        raise Conflict("only a user of this church can acknowledge here")
    return by.user_id


type _Subject = tuple[StuckKind, str]


def _account_subject(account_id: ProviderAccountId) -> _Subject:
    """A processor account as a stuck item (its payouts could not be listed)."""
    return (StuckKind.PAYOUT_ACCOUNT, str(account_id))


def _match_of(lines: Iterable[LineMatch], line_ref: str) -> LineMatch:
    return next(m for m in lines if m.line_ref == line_ref)


def _same_facts(
    stored: repository.StoredPayout, account_id: ProviderAccountId, summary: PayoutSummary
) -> bool:
    return (
        stored.amount_cents == summary.amount_cents
        and stored.arrival_date == summary.arrival_date
        and stored.provider_account_id == account_id
    )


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


def _same_line_set(recorded: dict[str, repository.StoredLine], lines: Sequence[PayoutLine]) -> bool:
    """The processor still reports exactly the recorded lines (review F14)."""
    return set(recorded) == {line.line_ref for line in lines} and all(
        _same_line(recorded[line.line_ref].line, line) for line in lines
    )


_Gift = tuple[str, ProviderAccountId, str, int, bool]


def _recent_gifts(conn: Conn, *, now: datetime) -> list[_Gift]:
    rows = conn.execute(
        "select g.id, g.provider_account_id, g.payment_ref, g.total_cents,"
        " exists (select 1 from adjustments a where a.gift_id = g.id"
        "   and a.kind = %s and a.processor_ref = g.payment_ref)"
        " from gifts g where g.status = %s and g.succeeded_at >= %s"
        " order by g.provider_account_id, g.succeeded_at, g.id",
        (AdjustmentKind.RETURN.value, GiftStatus.SUCCEEDED.value, now - LOOKBACK),
    ).fetchall()
    return [(str(r[0]), ProviderAccountId(r[1]), str(r[2]), int(r[3]), bool(r[4])) for r in rows]


def _gifts_against_processor(
    gifts: list[_Gift], providers: dict[ProviderAccountId, PaymentProvider | None]
) -> list[Finding]:
    """Every gift that succeeded in the last ``LOOKBACK`` is still a succeeded payment of the
    same amount at the processor, and a returned bank debit has its ``return``."""
    found: list[Finding] = []
    for gift_id, account_id, payment_ref, total, has_return in gifts:
        provider = providers[account_id]
        if provider is None:
            continue
        try:
            payment = provider.fetch_payment(payment_ref)
        except ProviderError:
            found.append(Finding(FindingCode.PROCESSOR_UNREACHABLE, str(account_id)))
            providers[account_id] = None
            continue
        if payment.status is not PaymentStatus.SUCCEEDED or payment.amount_cents != total:
            found.append(Finding(FindingCode.PROCESSOR_DISAGREES, gift_id))
        elif payment.returned_after_success and not has_return:
            found.append(Finding(FindingCode.RETURN_NOT_RECORDED, gift_id))
    return found


def _payouts_against_processor(
    conn: Conn, summaries: list[tuple[ProviderAccountId, PayoutSummary]], *, now: datetime
) -> list[Finding]:
    """Every payout the processor made in the last ``LOOKBACK`` is recorded, with the same
    amount, date and account; and with the same status where a difference matters: a
    signed month's payout (review F1), or one the processor says never arrived."""
    found: list[Finding] = []
    for account_id, summary in summaries:
        stored = repository.payout_by_ref(conn, summary.payout_ref)
        if stored is None:
            if summary.created_at <= now - PAYOUT_SETTLE:
                found.append(Finding(FindingCode.PAYOUT_NOT_RECORDED, summary.payout_ref))
            continue
        if not _same_facts(stored, account_id, summary):
            found.append(Finding(FindingCode.PAYOUT_DIFFERS, str(stored.id)))
            continue
        known = repository.latest_known_status(conn, stored)
        signed = repository.month_is_signed(conn, first_of_month(stored.arrival_date))
        if summary.status != known and (signed or summary.status in NEVER_ARRIVED):
            found.append(Finding(FindingCode.PAYOUT_DIFFERS, str(stored.id)))
    return found
