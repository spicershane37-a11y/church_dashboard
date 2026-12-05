# SPDX-License-Identifier: AGPL-3.0-or-later
"""The resolver: finding out what became of a charge whose answer was lost (decisions D19,
D32; ENGINEERING-STANDARDS M5).

Under the church's ``LockName.RESOLVER`` lock, for each ``unknown`` saved-charge attempt
whose ``next_check_at`` has come, ``contracts.provider.resolver_action`` decides:

* **replay** (within the replay window, and only while the gift is still wanted): the
  identical request, rebuilt from the rows, with the same idempotency key. The processor
  answers with the first result, or performs it now if the first never reached it: once.
* **wait** (within the window, but no longer wanted): nothing until the window has passed.
* **look up** (after the window): ask for a payment carrying our attempt id.
  ``resolve_lookup`` says what the answer proves. "Not found" means "never sent" only after
  the window; then the gift may be tried again with a **new** attempt and key, by the daily
  run. A payment found with another amount or for another gift is never applied: a person
  decides.

Never "not found, so charge again", and never a new key while the old one may have worked.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Final

from giving.contracts.email import Recipient, RecipientKind, TemplateKind
from giving.contracts.ledger import AttemptKind, AttemptOutcome, AttemptStatus, GiftStatus
from giving.contracts.provider import (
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
from giving.contracts.scheduler import ADVISORY_TRY_LOCK, LockName, lock_text
from giving.core.clock import local_date
from giving.core.errors import GivingError, SwitchedOff
from giving.db.tx import tenant_tx
from giving.scheduler import repository as repo
from giving.scheduler.charging import (
    MAX_NOT_SENT_RETRIES,
    NEEDS_PERSON_RECHECK,
    UNKNOWN_RECHECK,
    Answer,
    ChargeContext,
    NotWanted,
    Place,
    SchedulerDeps,
    cancel_gift,
    charge_request,
    check_wanted,
    email,
    present,
    record_answer,
)
from giving.scheduler.runner import ADVISORY_UNLOCK

if TYPE_CHECKING:
    from giving.contracts.givers import PaymentMethodRecord
    from giving.contracts.ledger import AttemptRecord, GiftRecord
    from giving.contracts.provider import BoundProvider, PaymentState
    from giving.core.ids import ProviderAccountId, TenantId
    from giving.db.pool import Conn

LOOKUP_SLACK: Final = timedelta(minutes=1)
"""``find_payment_for_attempt`` searches from a minute before the attempt started."""


@dataclass(slots=True)
class ResolveReport:
    """What one pass did, for the operator's log and for tests."""

    busy: bool = False
    replayed: int = 0
    looked_up: int = 0
    waited: int = 0
    resolved: int = 0
    not_sent: int = 0
    needs_person: int = 0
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
        with tenant_tx(self.deps.pool, self.tenant_id) as conn:
            self.zone = self.deps.tenancy.get_settings(conn).time_zone
            due = self.deps.ledger.unknown_attempts_due(conn, now=self.deps.clock.now())
        for attempt in due:
            if attempt.kind is not AttemptKind.SAVED_CHARGE:
                continue  # a hosted checkout is settled by checkout and webhooks
            try:
                self._one(attempt)
            except GivingError:
                self.report.errors += 1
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
        return repo.lock_attempt_status(conn, attempt.id) == AttemptStatus.UNKNOWN.value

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
            except SwitchedOff:
                wanted = NotWanted.SCHEDULE_NOT_ACTIVE
            context = None if isinstance(wanted, NotWanted) else wanted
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
        request = charge_request(plan.gift, attempt, present(plan.context))
        try:
            result = plan.provider.provider.charge_saved(
                request, idempotency_key=attempt.idempotency_key
            )
        except ProviderError:
            # Unknown again, or not reached: the first request may still have worked.
            self._check_later(attempt)
            return
        self._apply(attempt, plan, Answer(result))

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
        now = deps.clock.now()
        resolution = resolve_lookup(
            lookup, now=now, started_at=attempt.started_at, replay_window=deps.replay_window
        )
        if resolution is Resolution.PAYMENT_FOUND:
            payment = present(lookup.payment)
            if (
                payment.amount_cents == attempt.amount_cents
                and payment.reference == str(plan.gift.id)
                and payment.attempt_reference == str(attempt.id)
            ):
                self._apply(attempt, plan, _answer(payment))
                return
            resolution = Resolution.NEEDS_PERSON  # it does not match: never guess
        # FIX-PHASE(scheduler): NEVER_CONFIRMED means failed with OUTCOME_NEVER_CONFIRMED and
        # **no** automatic retry, giver and officers told (decision 2); this branch still
        # retries as the old NOT_SENT rule did.
        if resolution is Resolution.NEVER_CONFIRMED:
            self._not_sent(attempt, plan)
        elif resolution is Resolution.NEEDS_PERSON:
            self._needs_person(attempt)
        else:
            self._check_later(attempt)

    def _not_sent(self, attempt: AttemptRecord, plan: _Plan) -> None:
        """Proved never received: the attempt is ``not_sent`` and the gift ``failed``. If
        it is still wanted, the daily run tries it again tomorrow with a new attempt."""
        deps = self.deps
        with tenant_tx(deps.pool, self.tenant_id) as conn:
            if not self._still_unknown(conn, attempt):
                return
            place = self._place()
            deps.ledger.finish_attempt(
                conn, attempt.id, AttemptOutcome(AttemptStatus.NOT_SENT), at=place.at
            )
            deps.ledger.move_gift(
                conn,
                plan.gift.id,
                GiftStatus.FAILED,
                reason=GiftEventReason.RESOLVER_NOT_SENT,
                at=place.at,
                zone=place.zone,
                attempt_id=attempt.id,
            )
            again = (
                plan.context is not None
                and repo.count_attempts(conn, plan.gift.id, ("not_sent",)) <= MAX_NOT_SENT_RETRIES
            )
            if again:
                deps.ledger.set_next_attempt(
                    conn, plan.gift.id, place.today + timedelta(days=1), at=place.at
                )
            else:
                cancel_gift(
                    deps, conn, plan.gift.id, GiftEventReason.NOT_WANTED_AT_CHARGE_TIME,
                    zone=place.zone, at=place.at,
                )  # fmt: skip
        self.report.not_sent += 1

    def _needs_person(self, attempt: AttemptRecord) -> None:
        deps = self.deps
        with tenant_tx(deps.pool, self.tenant_id) as conn:
            if not self._still_unknown(conn, attempt):
                return
            place = self._place()
            deps.ledger.record_unknown_check(
                conn,
                attempt.id,
                next_check_at=place.at + NEEDS_PERSON_RECHECK,
                needs_person=True,
            )
            if not attempt.needs_person:
                email(
                    deps, conn, TemplateKind.OFFICER_ALERT, Recipient(kind=RecipientKind.OFFICERS),
                    {"alert": "unknown_needs_person", "subject_id": str(attempt.id),
                     "day": place.today.isoformat()},
                    at=place.at,
                )  # fmt: skip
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
    return Answer(
        ChargeResult(status, payment.payment_ref, code, payment.processor_code),
        created_at=payment.created_at,
        funding=payment.funding,
        card_brand=payment.card_brand,
    )
