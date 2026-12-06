# SPDX-License-Identifier: AGPL-3.0-or-later
"""An officer settles a gift whose outcome was never confirmed (build-notes/screens.md item
2; contract-gaps 82; ENGINEERING-STANDARDS M5 "a person decides"; R3, R4, R5).

Two kinds of item wait on a person:

* an **unknown** attempt: a saved charge whose answer was lost and that the resolver could
  not settle (the processor cannot tell, or reports a payment that is not exactly the one
  asked for), or that has not been settled yet;
* a **held** attempt: a charge that failed, whose payment could not be shown canceled at the
  processor, so it may still take the money (``requires_action`` carrying its payment, set
  aside as ``held_attempt``; migration 0005);
* a charge closed **"outcome never confirmed"** (``not_sent`` by the resolver, its gift
  ``failed`` with no retry; decision 2), started within ``NEVER_CONFIRMED_LOOKBACK``: its
  money may still show up at the processor (fix-round-2 C2). If it shows taken, it is
  recorded as the gift (R4: the ledger's late-success rule, migration 0007), the giver gets
  a receipt and the officers an alert; anything else changes nothing (it is closed already).

**The officer never types an outcome.** Pressing "Ask the processor now" does exactly this:

1. a short transaction checks the officer may (``SETTLE_UNKNOWN``, fresh code) and reads the
   attempt, its gift and the processor account; it commits (the key's opening is audited
   there by the providers package);
2. with **no transaction open** (R5) the processor is asked about this very payment: by its
   reference when the attempt carries one, otherwise by our attempt id
   (``find_payment_for_attempt``, with ``LOOKUP_SLACK`` before the attempt started). Only
   reads: nothing is charged, canceled or retried here;
3. a new transaction locks the attempt, **looks again** (a webhook or the resolver may have
   settled it meanwhile: then nothing is recorded twice), asks the officer's decision again,
   and records exactly what the processor said:

   * the payment **took the money** and is exactly the one asked for (our gift, our attempt,
     the amount): the money is recorded (R4) and the giver's receipt queued;
   * the payment is **canceled** (final: it can never take money): the attempt is closed
     failed and the gift does not succeed;
   * anything else changes **nothing**: the processor could not answer, has no such payment,
     reports one that does not match, or one that is not final yet (still processing, needs
     the giver, or failed but not canceled, which an officer cancels in the processor's own
     site first). The officer is told which.

   Every press is written to the church's record (``settle_unknown`` with the outcome
   code), in that last transaction; a refusal of the decision is logged by the caller's
   check (``Guard.check``).

What the screen shows of an item is its kind, the day it started, how many checks were made
and whether the resolver asked for a person: never the giver, the amount or the fund (blind
giving: an officer sees no one's gift).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Final

from giving.contracts.audit import SubjectRef
from giving.contracts.email import AlertCode, TemplateKind
from giving.contracts.ledger import AttemptOutcome, AttemptStatus, GiftStatus, PaymentFacts
from giving.contracts.provider import (
    LOOKUP_SLACK,
    FailureCode,
    LookupResult,
    MethodKind,
    PaymentLookup,
    PaymentStatus,
    ProviderError,
)
from giving.contracts.reasons import GiftEventReason
from giving.contracts.stuck import StuckKind
from giving.core.clock import local_date
from giving.core.errors import InvalidInput, NotFound
from giving.core.ids import AttemptId, parse_id
from giving.db.tx import tenant_tx
from giving.scheduler.charging import alert, email, giver, payment_matches, present

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from giving.contracts.audit import AuditFunction
    from giving.contracts.authz import Principal
    from giving.contracts.givers import PaymentMethodRecord
    from giving.contracts.ledger import AttemptRecord, GiftRecord
    from giving.contracts.provider import BoundProvider, PaymentState
    from giving.core.ids import GiftId, TenantId
    from giving.db.pool import Conn
    from giving.scheduler.charging import SchedulerDeps

    Check = Callable[[Conn, GiftId], None]
    """The caller's check that the officer may settle this gift (decides
    ``SETTLE_UNKNOWN``, logs and raises a refusal)."""


SHOWN_AT_MOST: Final = 100
NEVER_CONFIRMED_LOOKBACK: Final = timedelta(days=120)
"""How far back a charge never confirmed is offered for asking again (a card payment can be
disputed for about 120 days; after that a late answer is for the processor's own site)."""


class ItemKind(StrEnum):
    UNKNOWN = "unknown"  # the answer was lost
    HELD = "held"  # failed, but not shown canceled: may still take money
    NEVER_CONFIRMED = "never_confirmed"  # closed not confirmed: its money may still show


class SettleOutcome(StrEnum):
    """What one press of "Ask the processor now" did (the audit entry's ``outcome``)."""

    TAKEN = "taken"  # the money was taken: recorded
    NOT_TAKEN = "not_taken"  # canceled at the processor: closed, nothing taken
    NO_ANSWER = "no_answer"  # the processor could not answer: nothing changed
    NOT_FOUND = "not_found"  # the processor has no such payment: nothing changed
    STILL_OPEN = "still_open"  # not final at the processor yet: nothing changed
    DOES_NOT_MATCH = "does_not_match"  # a payment, but not the one asked for: nothing changed
    ALREADY_SETTLED = "already_settled"  # settled meanwhile by something else: nothing changed


CHANGED: Final = frozenset({SettleOutcome.TAKEN, SettleOutcome.NOT_TAKEN})


@dataclass(frozen=True, slots=True)
class SettleItem:
    """One item waiting on a person, as the screen lists it: no giver, no amount, no fund."""

    attempt_id: AttemptId
    kind: ItemKind
    started_at: datetime
    check_count: int
    needs_person: bool


@dataclass(frozen=True, slots=True)
class _Asked:
    kind: ItemKind
    attempt: AttemptRecord
    gift: GiftRecord
    method: PaymentMethodRecord | None
    customer_ref: str | None
    provider: BoundProvider


def _held_ids(deps: SchedulerDeps, conn: Conn) -> set[str]:
    return {
        item.subject_id
        for item in deps.stuck.set_aside_items(conn)
        if item.kind is StuckKind.HELD_ATTEMPT
    }


def _kind_of(deps: SchedulerDeps, conn: Conn, attempt: AttemptRecord) -> ItemKind | None:
    """Which kind of item an attempt is now, or ``None`` if it is not one to settle."""
    if attempt.status is AttemptStatus.UNKNOWN:
        return ItemKind.UNKNOWN
    if (
        attempt.status is AttemptStatus.REQUIRES_ACTION
        and attempt.payment_ref is not None
        and str(attempt.id) in _held_ids(deps, conn)
    ):
        return ItemKind.HELD
    if (
        attempt.status is AttemptStatus.NOT_SENT
        and deps.ledger.get_gift(conn, attempt.gift_id).status is GiftStatus.FAILED
    ):
        return ItemKind.NEVER_CONFIRMED
    return None


def settle_items(deps: SchedulerDeps, conn: Conn) -> list[SettleItem]:
    """Every item waiting on a person, oldest first (module docstring)."""
    found = [
        (attempt, ItemKind.UNKNOWN)
        for attempt in deps.ledger.unknown_attempts(conn, limit=SHOWN_AT_MOST)
    ]
    for subject in sorted(_held_ids(deps, conn)):
        try:
            attempt = deps.ledger.get_attempt(conn, AttemptId(parse_id(subject)))
        except (NotFound, InvalidInput):
            continue  # not an attempt of this church: never listed, never guessed at
        if _kind_of(deps, conn, attempt) is ItemKind.HELD:
            found.append((attempt, ItemKind.HELD))
    since = deps.clock.now() - NEVER_CONFIRMED_LOOKBACK
    found += [
        (attempt, ItemKind.NEVER_CONFIRMED)
        for attempt in deps.ledger.never_confirmed_attempts(
            conn, started_after=since, limit=SHOWN_AT_MOST
        )
    ]
    found.sort(key=lambda pair: (pair[0].started_at, str(pair[0].id)))
    return [
        SettleItem(
            attempt_id=attempt.id,
            kind=kind,
            started_at=attempt.started_at,
            check_count=attempt.check_count,
            needs_person=attempt.needs_person,
        )
        for attempt, kind in found[:SHOWN_AT_MOST]
    ]


def settle(
    deps: SchedulerDeps,
    tenant_id: TenantId,
    attempt_id: AttemptId,
    *,
    actor: Principal,
    check: Check,
    audit: AuditFunction,
) -> SettleOutcome:
    """Ask the processor about one item and record what it says (module docstring)."""
    with tenant_tx(deps.pool, tenant_id) as conn:
        asked = _read(deps, conn, tenant_id, attempt_id, check)
    if asked is None:
        return _record_nothing(deps, tenant_id, attempt_id, check, audit, actor)
    lookup = _ask(asked)
    with tenant_tx(deps.pool, tenant_id) as conn:
        attempt = deps.ledger.get_attempt(conn, attempt_id, for_update=True)
        check(conn, attempt.gift_id)
        kind = _kind_of(deps, conn, attempt)
        if kind is not asked.kind:  # settled meanwhile: every move out of a kind is final
            outcome = SettleOutcome.ALREADY_SETTLED
        else:
            outcome = _apply(deps, conn, asked, asked.kind, lookup, actor)
        _audit(deps, conn, audit, actor, attempt, outcome)
    return outcome


def _read(
    deps: SchedulerDeps, conn: Conn, tenant_id: TenantId, attempt_id: AttemptId, check: Check
) -> _Asked | None:
    attempt = deps.ledger.get_attempt(conn, attempt_id)
    check(conn, attempt.gift_id)
    kind = _kind_of(deps, conn, attempt)
    if kind is None:
        return None
    gift = deps.ledger.get_gift(conn, attempt.gift_id)
    method = (
        None
        if gift.payment_method_id is None
        else deps.givers.get_payment_method(conn, gift.payment_method_id)
    )
    customer = deps.givers.get_giver(conn, gift.giver_id).processor_customer_ref
    provider = deps.providers.provider_for_account(tenant_id, conn, attempt.provider_account_id)
    return _Asked(kind, attempt, gift, method, customer, provider)


def _ask(asked: _Asked) -> PaymentLookup:
    """The processor's answer about this attempt's payment, with no transaction open. Reads
    only. Any error is "cannot tell"."""
    provider = asked.provider.provider
    attempt = asked.attempt
    try:
        if attempt.payment_ref is not None:
            return PaymentLookup(LookupResult.FOUND, provider.fetch_payment(attempt.payment_ref))
        return provider.find_payment_for_attempt(
            str(attempt.id),
            customer_ref=asked.customer_ref,
            created_after=attempt.started_at - LOOKUP_SLACK,
        )
    except ProviderError:
        return PaymentLookup(LookupResult.CANNOT_TELL)


def _apply(
    deps: SchedulerDeps,
    conn: Conn,
    asked: _Asked,
    kind: ItemKind,
    lookup: PaymentLookup,
    actor: Principal,
) -> SettleOutcome:
    if lookup.result is LookupResult.CANNOT_TELL:
        return SettleOutcome.NO_ANSWER
    if lookup.result is LookupResult.NOT_FOUND:
        return SettleOutcome.NOT_FOUND
    payment = present(lookup.payment)
    attempt, gift = asked.attempt, asked.gift
    if not payment_matches(payment, gift, attempt):
        return SettleOutcome.DOES_NOT_MATCH
    if payment.status is PaymentStatus.SUCCEEDED:
        _taken(deps, conn, asked, kind, payment, actor)
        return SettleOutcome.TAKEN
    if payment.status is PaymentStatus.CANCELED:
        if kind is not ItemKind.NEVER_CONFIRMED:  # closed already: nothing to write
            _not_taken(deps, conn, asked, kind, payment, actor)
        return SettleOutcome.NOT_TAKEN
    return SettleOutcome.STILL_OPEN


def _zone(deps: SchedulerDeps, conn: Conn) -> str:
    return deps.tenancy.get_settings(conn).time_zone


def _taken(
    deps: SchedulerDeps,
    conn: Conn,
    asked: _Asked,
    kind: ItemKind,
    payment: PaymentState,
    actor: Principal,
) -> None:
    """R4: the money is recorded, through the attempt that took it, with the processor's
    own times and amount."""
    at = deps.clock.now()
    facts = _facts(payment, asked.gift, asked.method)
    if kind is ItemKind.UNKNOWN:
        deps.ledger.settle_unknown(
            conn,
            asked.attempt.id,
            outcome=AttemptOutcome(AttemptStatus.SUCCEEDED, payment_ref=payment.payment_ref),
            payment=facts,
            by=present(actor.user_id),
            at=at,
            zone=_zone(deps, conn),
        )
    else:
        # The held attempt took the money after all (the late-success rule, migration
        # 0004), or the charge never confirmed did (migration 0007): the ledger moves the
        # attempt to succeeded with its gift.
        deps.ledger.move_gift(
            conn,
            asked.gift.id,
            GiftStatus.SUCCEEDED,
            reason=GiftEventReason.PAYMENT_SUCCEEDED,
            at=at,
            zone=_zone(deps, conn),
            attempt_id=asked.attempt.id,
            payment=facts,
        )
    email(
        deps, conn, TemplateKind.GIFT_RECEIPT, giver(asked.gift.giver_id),
        {"gift_id": str(asked.gift.id)}, at=at,
    )  # fmt: skip
    if kind is ItemKind.NEVER_CONFIRMED:
        today = local_date(at, _zone(deps, conn))
        alert(deps, conn, AlertCode.LATE_MONEY_RECORDED, asked.gift.id, today, at=at)
        return  # nothing was set aside for it
    _resolved(deps, conn, asked, kind, at)


def _not_taken(
    deps: SchedulerDeps,
    conn: Conn,
    asked: _Asked,
    kind: ItemKind,
    payment: PaymentState,
    actor: Principal,
) -> None:
    """Canceled at the processor: it can never take the money. The attempt is closed
    failed. An unknown gift becomes failed with no retry (decision 2: nothing charges it
    again on its own) and the giver is told; a held gift was failed (and the giver told)
    when it was held."""
    at = deps.clock.now()
    code = payment.failure_code or asked.attempt.failure_code or FailureCode.OTHER
    if kind is ItemKind.UNKNOWN:
        deps.ledger.settle_unknown(
            conn,
            asked.attempt.id,
            outcome=AttemptOutcome(
                AttemptStatus.FAILED, payment_ref=payment.payment_ref, failure_code=code
            ),
            payment=None,
            by=present(actor.user_id),
            at=at,
            zone=_zone(deps, conn),
        )
        email(
            deps, conn, TemplateKind.GIFT_NOT_CONFIRMED, giver(asked.gift.giver_id),
            {"gift_id": str(asked.gift.id), "attempt_id": str(asked.attempt.id)}, at=at,
        )  # fmt: skip
    else:
        deps.ledger.finish_attempt(
            conn,
            asked.attempt.id,
            AttemptOutcome(
                AttemptStatus.FAILED,
                payment_ref=payment.payment_ref,
                failure_code=asked.attempt.failure_code or FailureCode.OTHER,
            ),
            at=at,
            expect=AttemptStatus.REQUIRES_ACTION,
        )
    _resolved(deps, conn, asked, kind, at)


def _resolved(deps: SchedulerDeps, conn: Conn, asked: _Asked, kind: ItemKind, at: datetime) -> None:
    stuck = StuckKind.UNKNOWN_ATTEMPT if kind is ItemKind.UNKNOWN else StuckKind.HELD_ATTEMPT
    deps.stuck.resolve(conn, kind=stuck, subject_id=str(asked.attempt.id), at=at)


def _facts(
    payment: PaymentState, gift: GiftRecord, method: PaymentMethodRecord | None
) -> PaymentFacts:
    """What the processor reported, for the ledger. Never our clock (decision 1)."""
    kind = present(
        payment.method_kind or gift.method_kind or (None if method is None else method.kind)
    )
    card = kind is MethodKind.CARD
    return PaymentFacts(
        payment_ref=payment.payment_ref,
        method_kind=kind,
        payment_created_at=payment.created_at,
        succeeded_at=payment.succeeded_at or payment.created_at,
        amount_cents=payment.amount_cents,
        payment_method_id=None if method is None else method.id,
        funding=(payment.funding or (None if method is None else method.funding)) if card else None,
        card_brand=(payment.card_brand or (None if method is None else method.card_brand))
        if card
        else None,
        fingerprint=payment.fingerprint,
    )


def _record_nothing(
    deps: SchedulerDeps,
    tenant_id: TenantId,
    attempt_id: AttemptId,
    check: Check,
    audit: AuditFunction,
    actor: Principal,
) -> SettleOutcome:
    """The item was settled before anything was asked: written down, nothing changed."""
    with tenant_tx(deps.pool, tenant_id) as conn:
        attempt = deps.ledger.get_attempt(conn, attempt_id)
        check(conn, attempt.gift_id)
        _audit(deps, conn, audit, actor, attempt, SettleOutcome.ALREADY_SETTLED)
    return SettleOutcome.ALREADY_SETTLED


def _audit(
    deps: SchedulerDeps,
    conn: Conn,
    audit: AuditFunction,
    actor: Principal,
    attempt: AttemptRecord,
    outcome: SettleOutcome,
) -> None:
    audit(
        conn,
        actor=actor,
        action="settle_unknown",
        subject=SubjectRef(kind="gift_attempt", id=str(attempt.id)),
        data={
            "gift_id": str(attempt.gift_id),
            "attempt_id": str(attempt.id),
            "outcome": outcome.value,
        },
        occurred_at=deps.clock.now(),
        vault=deps.vault,
    )
