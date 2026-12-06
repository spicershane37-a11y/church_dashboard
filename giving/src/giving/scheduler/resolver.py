# SPDX-License-Identifier: AGPL-3.0-or-later
"""The resolver: finding out what became of a charge whose answer was lost (decisions D19,
D32, and DECISIONS-AFTER-REVIEW 2, 28, R1-R3; ENGINEERING-STANDARDS M5).

Under the church's ``LockName.RESOLVER`` lock, for every church whatever its status
(decision 28; it never replays a charge for a church that may not charge):

1. every ``started`` saved-charge attempt older than ``ORPHAN_AFTER`` is marked ``unknown``
   (a run died between writing it and recording the answer; review L2);
2. for each ``unknown`` saved-charge attempt whose ``next_check_at`` has come,
   ``contracts.provider.resolver_action`` decides:

   * **replay** (within the replay window, and only while the gift is still wanted): the
     identical request, rebuilt from the rows, with the same idempotency key. The processor
     answers with the first result, or performs it now if the first never reached it: once.
   * **wait** (within the window, but no longer wanted): nothing until the window has passed.
   * **look up** (after the window): ask for a payment carrying our attempt id, created up to
     ``LOOKUP_SLACK`` (48 hours) before the attempt started by our clock, so hours of skew
     between our clock and the processor's cannot hide it (review B1). A payment found with
     another amount, for another gift or for another attempt is never applied: a person
     decides. **Not found is never "charge again"** (decision 2): the attempt is
     ``not_sent``, the gift ``failed`` with ``outcome_never_confirmed`` and no retry, the giver
     (``gift_not_confirmed``) and the officers told; the schedule goes on at its next date.

   An attempt whose handling fails is checked again later and set aside after its tries
   (R2); one still unknown after ``NEEDS_PERSON_AFTER`` is put to a person on age alone;
3. any scheduled gift left ``unknown`` with nothing open is alerted (review M2).

Never a new key while the old one may have worked.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Final

from psycopg import Error as DatabaseError

from giving.contracts.email import AlertCode, TemplateKind
from giving.contracts.ledger import AttemptKind, AttemptOutcome, AttemptStatus, GiftStatus
from giving.contracts.provider import (
    LOOKUP_SLACK,
    NEEDS_PERSON_AFTER,
    ChargeResult,
    ChargeStatus,
    FailureCode,
    LookupResult,
    PaymentLookup,
    PaymentStatus,
    ProviderError,
    Resolution,
    ResolverAction,
    resolve_lookup,
    resolver_action,
)
from giving.contracts.reasons import GiftEventReason
from giving.contracts.scheduler import ADVISORY_TRY_LOCK, ADVISORY_UNLOCK, LockName, lock_text
from giving.contracts.stuck import StuckKind
from giving.core.clock import local_date
from giving.core.errors import GivingError, SwitchedOff
from giving.db.tx import tenant_tx
from giving.scheduler import repository as repo
from giving.scheduler.charging import (
    UNKNOWN_RECHECK,
    Answer,
    ChargeContext,
    NotWanted,
    Place,
    SchedulerDeps,
    alert,
    ask_a_person,
    charge_request,
    check_wanted,
    close_failed,
    email,
    error_code,
    giver,
    mark_unknown,
    payment_matches,
    present,
    read_answer,
    record_answer,
)

if TYPE_CHECKING:
    from giving.contracts.givers import PaymentMethodRecord
    from giving.contracts.ledger import AttemptRecord, GiftRecord
    from giving.contracts.provider import BoundProvider, PaymentState
    from giving.core.ids import AttemptId, GiftId, ProviderAccountId, TenantId
    from giving.db.pool import Conn

ORPHAN_AFTER: Final = timedelta(hours=1)
"""A saved-charge attempt still ``started`` this long after it started belongs to a run that
died (a live run answers within seconds, and writes only while its attempt is still
``started``, so marking it ``unknown`` is safe even if it did not die; review M2)."""


@dataclass(slots=True)
class ResolveReport:
    """What one pass did, for the operator's log and for tests."""

    busy: bool = False
    orphans: int = 0
    replayed: int = 0
    looked_up: int = 0
    waited: int = 0
    resolved: int = 0
    never_confirmed: int = 0
    needs_person: int = 0
    stranded: int = 0
    errors: int = 0


@dataclass(frozen=True, slots=True)
class _Plan:
    action: ResolverAction
    gift: GiftRecord
    method: PaymentMethodRecord
    context: ChargeContext | None
    customer_ref: str | None
    provider: BoundProvider


def resolve_unknown(deps: SchedulerDeps, tenant_id: TenantId) -> ResolveReport:
    key = lock_text(LockName.RESOLVER, tenant_id)
    with deps.pool.connection() as lock_conn:
        locked = lock_conn.execute(ADVISORY_TRY_LOCK, (key,)).fetchone()
        if not (locked and locked[0]):
            return ResolveReport(busy=True)
        try:
            return _Resolver(deps, tenant_id).go()
        finally:
            lock_conn.execute(ADVISORY_UNLOCK, (key,))


class _Resolver:
    def __init__(self, deps: SchedulerDeps, tenant_id: TenantId) -> None:
        self.deps = deps
        self.tenant_id = tenant_id
        self.report = ResolveReport()
        self.zone = ""
        self.providers: dict[ProviderAccountId, BoundProvider] = {}

    def go(self) -> ResolveReport:
        deps = self.deps
        with tenant_tx(deps.pool, self.tenant_id) as conn:
            self.zone = deps.tenancy.get_settings(conn).time_zone
            orphans = repo.orphaned_attempts(conn, started_before=deps.clock.now() - ORPHAN_AFTER)
        for attempt_id, gift_id in orphans:
            self._orphan(attempt_id, gift_id)
        with tenant_tx(deps.pool, self.tenant_id) as conn:
            due = deps.ledger.unknown_attempts_due(conn, now=deps.clock.now())
            set_aside = {
                item.subject_id
                for item in deps.stuck.set_aside_items(conn)
                if item.kind is StuckKind.UNKNOWN_ATTEMPT
            }
        for attempt in due:
            if attempt.kind is not AttemptKind.SAVED_CHARGE or str(attempt.id) in set_aside:
                continue  # a hosted checkout is settled by checkout and webhooks
            try:
                self._one(attempt)
            except (GivingError, DatabaseError) as exc:  # R2: one stuck attempt never blocks
                self._failed(attempt, exc)
        self._stranded()
        return self.report

    def _place(self) -> Place:
        now = self.deps.clock.now()
        return Place(zone=self.zone, today=local_date(now, self.zone), at=now)

    def _provider(self, conn: Conn, account_id: ProviderAccountId) -> BoundProvider:
        found = self.providers.get(account_id)
        if found is None:
            found = self.deps.providers.provider_for_account(self.tenant_id, conn, account_id)
            self.providers[account_id] = found
        return found

    def _still_unknown(self, conn: Conn, attempt: AttemptRecord) -> bool:
        return (
            self.deps.ledger.get_attempt(conn, attempt.id, for_update=True).status
            is AttemptStatus.UNKNOWN
        )

    # --- the sweeps -------------------------------------------------------------------------

    def _orphan(self, attempt_id: AttemptId, gift_id: GiftId) -> None:
        with tenant_tx(self.deps.pool, self.tenant_id) as conn:
            if (
                self.deps.ledger.get_attempt(conn, attempt_id, for_update=True).status
                is not AttemptStatus.STARTED
            ):
                return
            mark_unknown(self.deps, conn, gift_id, attempt_id, self._place())
        self.report.orphans += 1

    def _stranded(self) -> None:
        with tenant_tx(self.deps.pool, self.tenant_id) as conn:
            place = self._place()
            for gift_id in repo.stranded_unknown_gifts(conn):
                alert(
                    self.deps, conn, AlertCode.UNKNOWN_NEEDS_PERSON, gift_id, place.today,
                    at=place.at,
                )  # fmt: skip
                self.report.stranded += 1

    def _failed(self, attempt: AttemptRecord, exc: Exception) -> None:
        """An attempt whose handling raised: looked at again later, put to a person once it
        is old enough whatever the error (review L1), set aside after its tries (R2)."""
        self.report.errors += 1
        deps = self.deps
        with tenant_tx(deps.pool, self.tenant_id) as conn:
            place = self._place()
            if self._still_unknown(conn, attempt):
                if place.at - attempt.started_at >= NEEDS_PERSON_AFTER:
                    ask_a_person(deps, conn, attempt.id, already=attempt.needs_person, place=place)
                else:
                    deps.ledger.record_unknown_check(
                        conn,
                        attempt.id,
                        next_check_at=place.at + UNKNOWN_RECHECK,
                        needs_person=attempt.needs_person,
                    )
            state = deps.stuck.record_failure(
                conn,
                kind=StuckKind.UNKNOWN_ATTEMPT,
                subject_id=str(attempt.id),
                error_code=error_code(exc),
                at=place.at,
            )
            if state.newly_set_aside:
                alert(deps, conn, AlertCode.ITEM_SET_ASIDE, attempt.id, place.today, at=place.at)

    # --- deciding ---------------------------------------------------------------------------

    def _plan(self, attempt: AttemptRecord) -> _Plan | None:
        deps = self.deps
        with tenant_tx(deps.pool, self.tenant_id) as conn:
            gift = deps.ledger.get_gift(conn, attempt.gift_id)
            if gift.schedule_id is None or gift.payment_method_id is None:
                return None  # not a scheduled charge: not the resolver's
            schedule = repo.lock_schedule(conn, gift.schedule_id)
            if not self._still_unknown(conn, attempt):
                return None  # settled since it was listed (a webhook, another pass)
            try:
                deps.tenancy.require_giving_enabled(conn, recurring=True)
                wanted = check_wanted(deps, conn, schedule, gift)
            except SwitchedOff:  # also a suspended or closed church: never replayed
                wanted = NotWanted.SCHEDULE_NOT_ACTIVE
            context = None if isinstance(wanted, NotWanted) else wanted
            if deps.ledger.money_held(conn, gift.id):
                context = None  # money for it arrived: never replayed, only looked up
            now = deps.clock.now()
            action = resolver_action(
                now=now,
                started_at=attempt.started_at,
                still_wanted=context is not None,
                replay_window=deps.replay_window,
            )
            if action is ResolverAction.WAIT:
                deps.ledger.record_unknown_check(
                    conn,
                    attempt.id,
                    next_check_at=attempt.started_at + deps.replay_window,
                    needs_person=attempt.needs_person,
                )
                self.report.waited += 1
                return None
            method = deps.givers.get_payment_method(conn, gift.payment_method_id)
            customer = deps.givers.get_giver(conn, gift.giver_id).processor_customer_ref
            provider = self._provider(conn, attempt.provider_account_id)
        return _Plan(action, gift, method, context, customer, provider)

    # --- acting -----------------------------------------------------------------------------

    def _one(self, attempt: AttemptRecord) -> None:
        plan = self._plan(attempt)
        if plan is None:
            return
        if plan.action is ResolverAction.REPLAY:
            self._replay(attempt, plan)
        else:
            self._look_up(attempt, plan)
        with tenant_tx(self.deps.pool, self.tenant_id) as conn:
            self.deps.stuck.resolve(
                conn,
                kind=StuckKind.UNKNOWN_ATTEMPT,
                subject_id=str(attempt.id),
                at=self.deps.clock.now(),
            )

    def _check_later(self, attempt: AttemptRecord) -> None:
        with tenant_tx(self.deps.pool, self.tenant_id) as conn:
            if self._still_unknown(conn, attempt):
                self.deps.ledger.record_unknown_check(
                    conn,
                    attempt.id,
                    next_check_at=self.deps.clock.now() + UNKNOWN_RECHECK,
                    needs_person=attempt.needs_person,
                )

    def _replay(self, attempt: AttemptRecord, plan: _Plan) -> None:
        self.report.replayed += 1
        provider = plan.provider.provider
        request = charge_request(plan.gift, attempt, present(plan.context))
        try:
            result = provider.charge_saved(request, idempotency_key=attempt.idempotency_key)
            answer = read_answer(provider, plan.gift, attempt, result)
        except ProviderError:
            # Unknown again, not reached, or not readable: the first may still have worked.
            self._check_later(attempt)
            return
        if answer is None:
            self._needs_person(attempt)
            return
        self._apply(attempt, plan, answer)

    def _apply(self, attempt: AttemptRecord, plan: _Plan, answer: Answer) -> None:
        with tenant_tx(self.deps.pool, self.tenant_id) as conn:
            if not self._still_unknown(conn, attempt):
                return
            record_answer(
                self.deps, conn, self._place(), plan.gift, attempt.id, plan.method, answer,
                by_resolver=True,
            )  # fmt: skip
        self.report.resolved += 1

    def _look_up(self, attempt: AttemptRecord, plan: _Plan) -> None:
        deps = self.deps
        self.report.looked_up += 1
        try:
            lookup = plan.provider.provider.find_payment_for_attempt(
                str(attempt.id),
                customer_ref=plan.customer_ref,
                created_after=attempt.started_at - LOOKUP_SLACK,
            )
        except ProviderError:
            lookup = PaymentLookup(LookupResult.CANNOT_TELL)
        resolution = resolve_lookup(
            lookup,
            now=deps.clock.now(),
            started_at=attempt.started_at,
            replay_window=deps.replay_window,
        )
        if resolution is Resolution.PAYMENT_FOUND:
            payment = present(lookup.payment)
            if payment_matches(payment, plan.gift, attempt):
                answer: Answer | None = _answer(payment)
                if payment.status is PaymentStatus.FAILED:
                    # Not final at the processor: canceled first (no transaction open).
                    answer = close_failed(plan.provider.provider, plan.gift, attempt,
                                          present(answer).result)  # fmt: skip
                if answer is not None:
                    self._apply(attempt, plan, answer)
                    return
            resolution = Resolution.NEEDS_PERSON  # it does not match: never guess
        if resolution is Resolution.NEVER_CONFIRMED:
            self._never_confirmed(attempt, plan)
        elif resolution is Resolution.NEEDS_PERSON:
            self._needs_person(attempt)
        else:
            self._check_later(attempt)

    def _never_confirmed(self, attempt: AttemptRecord, plan: _Plan) -> None:
        """Not found after the window (decision 2; R3: a missed gift, never a second
        charge): the attempt is ``not_sent``, the gift ``failed`` with no retry, and the giver
        and officers are told. The schedule carries on at its next due date."""
        deps = self.deps
        with tenant_tx(deps.pool, self.tenant_id) as conn:
            if not self._still_unknown(conn, attempt):
                return
            place = self._place()
            deps.ledger.finish_attempt(
                conn,
                attempt.id,
                AttemptOutcome(AttemptStatus.NOT_SENT),
                at=place.at,
                expect=AttemptStatus.UNKNOWN,
            )
            deps.ledger.move_gift(
                conn,
                plan.gift.id,
                GiftStatus.FAILED,
                reason=GiftEventReason.OUTCOME_NEVER_CONFIRMED,
                at=place.at,
                zone=place.zone,
                attempt_id=attempt.id,
            )
            email(
                deps, conn, TemplateKind.GIFT_NOT_CONFIRMED, giver(plan.gift.giver_id),
                {"gift_id": str(plan.gift.id), "attempt_id": str(attempt.id)}, at=place.at,
            )  # fmt: skip
            alert(
                deps, conn, AlertCode.OUTCOME_NEVER_CONFIRMED, plan.gift.id, place.today,
                at=place.at,
            )  # fmt: skip
        self.report.never_confirmed += 1

    def _needs_person(self, attempt: AttemptRecord) -> None:
        with tenant_tx(self.deps.pool, self.tenant_id) as conn:
            if not self._still_unknown(conn, attempt):
                return
            ask_a_person(
                self.deps, conn, attempt.id, already=attempt.needs_person, place=self._place()
            )
        self.report.needs_person += 1


def _answer(payment: PaymentState) -> Answer:
    """A found payment's state as the answer to the attempt."""
    status, code = {
        PaymentStatus.SUCCEEDED: (ChargeStatus.SUCCEEDED, None),
        PaymentStatus.PROCESSING: (ChargeStatus.PROCESSING, None),
        PaymentStatus.FAILED: (ChargeStatus.FAILED, payment.failure_code or FailureCode.OTHER),
        PaymentStatus.REQUIRES_ACTION: (
            ChargeStatus.REQUIRES_ACTION,
            FailureCode.AUTHENTICATION_REQUIRED,
        ),
        PaymentStatus.CANCELED: (ChargeStatus.FAILED, FailureCode.OTHER),
    }[payment.status]
    return Answer(ChargeResult(status, payment.payment_ref, code, payment.processor_code), payment)
