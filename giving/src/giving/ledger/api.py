# SPDX-License-Identifier: AGPL-3.0-or-later
"""``Ledger``: the implementation of ``contracts.ledger.LedgerApi`` (P03).

The only writer of ``funds``, ``gifts``, ``gift_attempts``, ``gift_events``,
``adjustments``, ``authorizations`` and ``unmatched_payments``. Every function works inside
the caller's ``tenant_tx`` and commits nothing itself.

Each rule is checked twice: here, before anything is written, and again by the database
(migration 0001), which refuses the same things even if this code is wrong. Writes that the
database could still refuse run in a savepoint, so a refusal becomes ``Conflict``,
``NotFound`` or ``InvalidInput`` and leaves the caller's transaction usable.
"""

from __future__ import annotations

import hashlib
import hmac
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime, timedelta
from typing import Protocol

from giving.contracts.authz import BreakdownCell
from giving.contracts.common import Page, PageRequest, decode_cursor, encode_cursor
from giving.contracts.ledger import (
    ADJUSTMENT_SIGN,
    ATTEMPT_TRANSITIONS,
    GIFT_FINAL,
    OPEN_ATTEMPT_STATUSES,
    AdjustmentKind,
    AdjustmentRecord,
    AttemptKind,
    AttemptOutcome,
    AttemptRecord,
    AttemptStatus,
    AuthorizationKind,
    FundRecord,
    FundStatus,
    FundTotal,
    GiftRecord,
    GiftStatus,
    NewGift,
    PaymentFacts,
    StatementLine,
    effective_date_for,
    idempotency_key_for,
)
from giving.contracts.provider import MethodKind
from giving.contracts.reasons import (
    GiftEventReason,
    RevocationReason,
    UnmatchedReason,
    UnmatchedResolution,
)
from giving.contracts.vault import (
    KeyVault,
    OpenFunction,
    Sealed,
    SealFunction,
    SealPurpose,
    place,
)
from giving.core.clock import local_date
from giving.core.clock import zone as clock_zone
from giving.core.errors import Conflict, InvalidInput, NotFound
from giving.core.ids import (
    AdjustmentId,
    AttemptId,
    AuthorizationId,
    FundId,
    GiftId,
    GiverId,
    PaymentMethodId,
    PayoutId,
    ProviderAccountId,
    ScheduleId,
    TenantId,
    UnmatchedPaymentId,
    UserId,
)
from giving.core.money import Cents, SignedCents, cents, signed_cents
from giving.db.pool import Conn
from giving.ledger import repository as sql
from giving.ledger._db import church_of, require_aware, returned, savepoint
from giving.ledger.machine import check_gift_move, check_reason, check_reason_target

FUND_NAME_MAX = 100
FUND_DESCRIPTION_MAX = 1000
_RECURRING_KINDS = frozenset({AuthorizationKind.RECURRING_BANK, AuthorizationKind.RECURRING_CARD})
_NO_PAYMENT_FOR = frozenset({GiftStatus.UNKNOWN, GiftStatus.CANCELLED})
_IN_FLIGHT = frozenset({GiftStatus.PROCESSING, GiftStatus.UNKNOWN})
_SETTLED = frozenset({GiftStatus.FAILED, GiftStatus.CANCELLED})
_TOOK_MONEY = frozenset({AttemptStatus.SUCCEEDED, AttemptStatus.PROCESSING})
_SETTLED_AS: dict[AttemptStatus, GiftStatus] = {
    AttemptStatus.SUCCEEDED: GiftStatus.SUCCEEDED,
    AttemptStatus.FAILED: GiftStatus.FAILED,
    AttemptStatus.REQUIRES_ACTION: GiftStatus.FAILED,
    AttemptStatus.NOT_SENT: GiftStatus.FAILED,
}
"""What a person's settling of an unknown attempt makes of its gift (``settle_unknown``)."""
UNKNOWN_DUE_LIMIT = 200
"""At most this many unknown attempts per call of ``unknown_attempts_due`` (review L9)."""
UNSETTLED_SLACK = timedelta(days=3)
"""How long after an attempt starts its gift can still be dated (``unsettled_gifts_in_year``):
a hosted page's lifetime, the processor's clock against ours, and the change of date across
time zones, with room to spare."""


def _require_year(year: int) -> None:
    if isinstance(year, bool) or not isinstance(year, int) or not 1 <= year <= 9998:
        raise InvalidInput("not a year")


def _same_correction(existing: Sequence[object], gift_id: GiftId, amount: int) -> None:
    """A correction already recorded under the same reference is a repeat only if it is for
    the same gift and amount."""
    if existing[0] != gift_id or existing[1] != amount:
        raise Conflict("this correction is already recorded differently")


class PayerKey(Protocol):
    """``vault.payer_key_for`` with the vault bound (R3 F5): a fingerprint's keyed hash and
    its key version, or ``(None, None)``."""

    def __call__(
        self, fingerprint: str | None, *, tenant_id: TenantId, conn: Conn
    ) -> tuple[bytes, int] | tuple[None, None]: ...


class Ledger:
    """``LedgerApi``. Built once with P02's ``seal`` and ``open_sealed`` (the ledger seals
    only authorization text and never opens anything else), and the payer's keyed hash
    (``payer_key``: ``vault.payer_key_for`` with the vault bound; R3 F5). Without it no
    payer is recorded and the small-group rule counts givers only (stand-alone tests)."""

    def __init__(
        self, *, seal: SealFunction, open_sealed: OpenFunction, payer_key: PayerKey | None = None
    ) -> None:
        self._seal = seal
        self._open = open_sealed
        self._payer_key = payer_key

    # --- Funds ------------------------------------------------------------------------------

    def create_fund(
        self, conn: Conn, *, name: str, description: str | None, at: datetime
    ) -> FundId:
        clean_name = name.strip()
        if not 1 <= len(clean_name) <= FUND_NAME_MAX:
            raise InvalidInput("a fund name is 1 to 100 characters")
        clean_description = None if description is None else description.strip() or None
        if clean_description is not None and len(clean_description) > FUND_DESCRIPTION_MAX:
            raise InvalidInput("a fund description is at most 1000 characters")
        require_aware(at, "at")
        church = church_of(conn)
        with savepoint(conn, "the fund (is the name already used?)"):
            row = conn.execute(
                sql.INSERT_FUND, (church, clean_name, clean_description, at, at)
            ).fetchone()
        row = returned(row)
        return FundId(row[0])

    def archive_fund(self, conn: Conn, fund_id: FundId, *, at: datetime) -> None:
        require_aware(at, "at")
        row = conn.execute(sql.FUND_STATUS_FOR_UPDATE, (fund_id,)).fetchone()
        if row is None:
            raise NotFound("no such fund")
        if FundStatus(row[0]) is not FundStatus.ACTIVE:
            return
        # Decision 34. The fund row is locked first: a schedule being written for it holds a
        # key-share lock on it until it commits, so it is waited for and then seen here.
        if self.fund_has_live_schedules(conn, fund_id):
            raise Conflict("a fund with live repeating gifts cannot be archived")
        # The database's own refusal (migration 0006's funds_archive_guard), if a schedule
        # became live after the check above: the same words, never its error (C7).
        with savepoint(conn, "archiving a fund with live repeating gifts"):
            conn.execute(sql.ARCHIVE_FUND, (at, fund_id))

    def fund_has_live_schedules(self, conn: Conn, fund_id: FundId) -> bool:
        row = conn.execute(
            sql.FUND_HAS_LIVE_SCHEDULES, (fund_id, list(sql.LIVE_SCHEDULE_STATUSES))
        ).fetchone()
        return bool(row is not None and row[0])

    def list_funds(self, conn: Conn, *, include_archived: bool = False) -> list[FundRecord]:
        query = sql.LIST_FUNDS if include_archived else sql.LIST_ACTIVE_FUNDS
        return [sql.fund_record(row) for row in conn.execute(query).fetchall()]

    # --- Gifts ------------------------------------------------------------------------------

    def create_gift(self, conn: Conn, gift: NewGift, *, at: datetime) -> GiftRecord:
        """Write the gift as ``created`` with its first event (``gift_created``)."""
        cents(gift.amount_cents)
        cents(gift.fee_cover_cents)
        require_aware(at, "at")
        church = church_of(conn)
        fund = conn.execute(sql.FUND_STATUS, (gift.fund_id,)).fetchone()
        if fund is None:
            raise NotFound("no such fund")
        if FundStatus(fund[0]) is FundStatus.ARCHIVED and gift.schedule_id is None:
            raise Conflict("an archived fund takes no new gift")
        rate = gift.fee_rate
        with savepoint(conn, "the gift"):
            row = conn.execute(
                sql.INSERT_GIFT,
                (
                    church,
                    gift.giver_id,
                    gift.fund_id,
                    gift.schedule_id,
                    gift.due_date,
                    gift.provider_account_id,
                    gift.amount_cents,
                    gift.fee_cover_cents,
                    None if rate is None else rate.pct,
                    None if rate is None else rate.fixed,
                    None if rate is None else rate.cap,
                    gift.payment_method_id,
                    None if gift.method_kind is None else gift.method_kind.value,
                    at,
                    at,
                ),
            ).fetchone()
            row = returned(row)
            gift_id = GiftId(row[0])
            conn.execute(
                sql.INSERT_EVENT,
                (
                    church,
                    gift_id,
                    None,
                    GiftStatus.CREATED.value,
                    at,
                    GiftEventReason.GIFT_CREATED.value,
                    None,
                    None,
                ),
            )
        return self.get_gift(conn, gift_id)

    def get_gift(self, conn: Conn, gift_id: GiftId) -> GiftRecord:
        row = conn.execute(sql.GIFT_BY_ID, (gift_id,)).fetchone()
        if row is None:
            raise NotFound("no such gift")
        return sql.gift_record(row)

    def gift_by_payment_ref(self, conn: Conn, payment_ref: str) -> GiftRecord | None:
        row = conn.execute(sql.GIFT_BY_PAYMENT_REF, (payment_ref,)).fetchone()
        return None if row is None else sql.gift_record(row)

    def gift_by_checkout_ref(self, conn: Conn, checkout_ref: str) -> GiftRecord | None:
        row = conn.execute(sql.GIFT_BY_CHECKOUT_REF, (checkout_ref,)).fetchone()
        return None if row is None else sql.gift_record(row)

    def set_checkout_ref(
        self, conn: Conn, gift_id: GiftId, checkout_ref: str, *, at: datetime
    ) -> None:
        """Name the hosted checkout of a gift and of its open checkout attempt (contract-gaps
        69). Allowed until the gift is final. Naming the same page again changes nothing but
        names an open attempt that has none yet; a different page while the gift or its open
        attempt names one is ``Conflict`` (review ledger M4: a second tab must not hide the
        first page's payment). The gift and its open attempt always name the same page, so
        the gift's is checked here; the database refuses renaming an attempt's page too.
        ``at`` stamps ``updated_at``."""
        require_aware(at, "at")
        gift = self._lock_gift(conn, gift_id)
        if gift.status in GIFT_FINAL:
            if gift.checkout_ref == checkout_ref:
                return
            raise Conflict("a final gift's checkout cannot change")
        if gift.checkout_ref not in {None, checkout_ref}:
            raise Conflict("the gift already names another checkout page")
        with savepoint(conn, "the checkout reference"):
            if gift.checkout_ref != checkout_ref:
                conn.execute(sql.SET_GIFT_CHECKOUT_REF, (checkout_ref, at, gift_id))
            conn.execute(sql.SET_OPEN_ATTEMPT_CHECKOUT_REF, (checkout_ref, gift_id))

    def get_attempt(
        self, conn: Conn, attempt_id: AttemptId, *, for_update: bool = False
    ) -> AttemptRecord:
        """One attempt of this church; ``for_update`` locks its row until the transaction
        ends."""
        query = sql.ATTEMPT_BY_ID_FOR_UPDATE if for_update else sql.ATTEMPT_BY_ID
        row = conn.execute(query, (attempt_id,)).fetchone()
        if row is None:
            raise NotFound("no such attempt")
        return sql.attempt_record(row)

    def money_held(self, conn: Conn, gift_id: GiftId) -> bool:
        """Whether a payment naming this gift, or a gift of its schedule and due date, was
        recorded as an unmatched payment: the gift is never tried again (fix-round-3 item
        1; migration 0008 refuses a new attempt too)."""
        return conn.execute(sql.MONEY_HELD_FOR_GIFT, (gift_id,)).fetchone() is not None

    def latest_attempt(
        self, conn: Conn, gift_id: GiftId, *, kind: AttemptKind | None = None
    ) -> AttemptRecord | None:
        """The gift's attempt with the highest number (of ``kind``, if given), or ``None``."""
        if kind is None:
            row = conn.execute(sql.LATEST_ATTEMPT, (gift_id,)).fetchone()
        else:
            row = conn.execute(sql.LATEST_ATTEMPT_OF_KIND, (gift_id, kind.value)).fetchone()
        return None if row is None else sql.attempt_record(row)

    def gifts_for_giver(self, conn: Conn, giver_id: GiverId, page: PageRequest) -> Page[GiftRecord]:
        """One page of a giver's gifts, newest first (``contracts.common``)."""
        if page.cursor is None:
            rows = conn.execute(sql.GIFTS_FOR_GIVER_FIRST, (giver_id, page.limit + 1))
        else:
            after = decode_cursor(page.cursor)
            rows = conn.execute(
                sql.GIFTS_FOR_GIVER_AFTER, (giver_id, after.created_at, after.id, page.limit + 1)
            )
        gifts = [sql.gift_record(row) for row in rows.fetchall()]
        if len(gifts) <= page.limit:
            return Page(items=gifts, next_cursor=None)
        shown = gifts[: page.limit]
        return Page(items=shown, next_cursor=encode_cursor(shown[-1].created_at, shown[-1].id))

    def all_gifts(self, conn: Conn) -> list[GiftRecord]:
        """Every gift of the church, oldest first: for the steward's church export only
        (``EXPORT_CHURCH_DATA`` unredacted; the caller has that decision)."""
        return [sql.gift_record(row) for row in conn.execute(sql.ALL_GIFTS).fetchall()]

    def move_gift(
        self,
        conn: Conn,
        gift_id: GiftId,
        to: GiftStatus,
        *,
        reason: GiftEventReason,
        at: datetime,
        zone: str,
        attempt_id: AttemptId | None = None,
        provider_event_id: str | None = None,
        payment: PaymentFacts | None = None,
    ) -> GiftRecord:
        """**The one function that changes a gift's status.** Locks the gift, checks the
        move, its reason, the payment and the attempts, writes the event, then the gift, in
        the caller's transaction. A move to the status the gift already has, with the same
        payment or none, returns it unchanged. ``person_decided`` is written only by
        ``settle_unknown``, which also finishes the attempt (review ledger M3)."""
        if reason is GiftEventReason.PERSON_DECIDED:
            raise InvalidInput("a person settles an unknown gift with settle_unknown")
        return self._move(
            conn,
            gift_id,
            to,
            reason=reason,
            at=at,
            zone=zone,
            attempt_id=attempt_id,
            provider_event_id=provider_event_id,
            payment=payment,
        )

    def set_next_attempt(
        self, conn: Conn, gift_id: GiftId, on: date | None, *, at: datetime
    ) -> None:
        """The date of the next retry of a ``failed`` gift, or ``None`` for no more. ``at``
        stamps ``updated_at`` (contract-gaps 63)."""
        require_aware(at, "at")
        gift = self._lock_gift(conn, gift_id)
        if on is not None and gift.status is not GiftStatus.FAILED:
            raise Conflict("only a failed gift has a next try")
        conn.execute(sql.SET_NEXT_ATTEMPT, (on, at, gift_id))

    def settle_unknown(
        self,
        conn: Conn,
        attempt_id: AttemptId,
        *,
        outcome: AttemptOutcome,
        payment: PaymentFacts | None,
        by: UserId,
        at: datetime,
        zone: str,
    ) -> GiftRecord:
        """A person settles an ``unknown`` attempt (contract-gaps 82): the attempt finishes
        with ``outcome`` and the gift moves with ``person_decided``, both or neither.
        ``succeeded`` (with ``payment``) makes the gift ``succeeded``; ``failed``,
        ``requires_action`` or ``not_sent`` make it ``failed`` with no retry date, so nothing
        charges it again on its own (decision 2). ``by`` is the officer; the caller writes
        the audit entry naming them in the same transaction."""
        require_aware(at, "at")
        target = _SETTLED_AS.get(outcome.status)
        if target is None:
            raise InvalidInput("a person settles an attempt as succeeded, failed or not sent")
        if (target is GiftStatus.SUCCEEDED) != (payment is not None):
            raise InvalidInput("a payment is given exactly when the money was taken")
        if payment is not None:
            if outcome.payment_ref not in {None, payment.payment_ref}:
                raise InvalidInput("the outcome and the payment name different payments")
            outcome = replace(outcome, payment_ref=payment.payment_ref)
        # The attempt first, then the gift: the resolver's order, so the two never wait on
        # each other.
        attempt = self.get_attempt(conn, attempt_id, for_update=True)
        if attempt.status is not AttemptStatus.UNKNOWN:
            raise Conflict("only an attempt whose outcome is unknown is settled by a person")
        with conn.transaction():
            self.finish_attempt(conn, attempt_id, outcome, at=at, expect=AttemptStatus.UNKNOWN)
            return self._move(
                conn,
                attempt.gift_id,
                target,
                reason=GiftEventReason.PERSON_DECIDED,
                at=at,
                zone=zone,
                attempt_id=attempt_id,
                payment=payment,
            )

    # --- Attempts ---------------------------------------------------------------------------

    def start_attempt(
        self, conn: Conn, gift_id: GiftId, *, kind: AttemptKind, at: datetime
    ) -> AttemptRecord:
        """Write the next attempt **before** the processor is asked. Its number, its
        idempotency key, its amount (the gift's total) and its account come from the gift.
        ``Conflict`` while another attempt of the gift is open, once the gift cannot take
        money, or once an earlier attempt took it or carries a payment that still might
        (review ledger M2): never a second key after money may have moved; or once money
        naming the gift was recorded as unmatched (``money_held``; fix-round-3 item 1: the
        database refuses that attempt, migration 0008). The gift's row lock keeps two
        starters apart."""
        require_aware(at, "at")
        gift = self._lock_gift(conn, gift_id)
        if gift.status not in {GiftStatus.CREATED, GiftStatus.PENDING, GiftStatus.FAILED}:
            raise Conflict(f"a {gift.status.value} gift takes no new attempt")
        if conn.execute(sql.OPEN_ATTEMPTS_OF_GIFT, (gift_id,)).fetchone() is not None:
            raise Conflict("the gift already has an open attempt")
        if conn.execute(sql.MONEY_ATTEMPT_OF_GIFT, (gift_id,)).fetchone() is not None:
            raise Conflict("an earlier attempt took or may still take the money")
        last = conn.execute(sql.LAST_ATTEMPT_NO, (gift_id,)).fetchone()
        last = returned(last)
        number = int(last[0]) + 1
        church = church_of(conn)
        with savepoint(conn, "the attempt"):
            row = conn.execute(
                sql.INSERT_ATTEMPT,
                (
                    church,
                    gift_id,
                    number,
                    kind.value,
                    gift.provider_account_id,
                    gift.total_cents,
                    idempotency_key_for(gift_id, number),
                    at,
                ),
            ).fetchone()
        row = returned(row)
        return sql.attempt_record(row)

    def finish_attempt(
        self,
        conn: Conn,
        attempt_id: AttemptId,
        outcome: AttemptOutcome,
        *,
        at: datetime,
        expect: AttemptStatus | None = None,
    ) -> AttemptRecord:
        """Record what became of an attempt. The same outcome recorded again changes
        nothing; any other move outside ``ATTEMPT_TRANSITIONS`` is ``Conflict``, and so is an
        attempt no longer in ``expect`` or an ``unknown`` one set ``not_sent`` without
        ``expect=unknown`` (the contract)."""
        require_aware(at, "at")
        row = conn.execute(sql.ATTEMPT_BY_ID_FOR_UPDATE, (attempt_id,)).fetchone()
        if row is None:
            raise NotFound("no such attempt")
        attempt = sql.attempt_record(row)
        processor_code = row[16]
        new = outcome.status
        if expect is not None and attempt.status is not expect:
            raise Conflict(f"the attempt is {attempt.status.value}, not {expect.value}")
        if (
            attempt.status is AttemptStatus.UNKNOWN
            and new is AttemptStatus.NOT_SENT
            and expect is not AttemptStatus.UNKNOWN
        ):
            raise Conflict("an unknown attempt is set not_sent only by whoever resolved it")
        if outcome.payment_ref is not None and attempt.payment_ref not in {
            None,
            outcome.payment_ref,
        }:
            raise Conflict("an attempt's payment never changes")
        if attempt.status is AttemptStatus.REQUIRES_ACTION and attempt.payment_ref is None:
            raise Conflict("an attempt that needed the giver and carries no payment is final")
        if attempt.status is AttemptStatus.NOT_SENT and expect is not AttemptStatus.NOT_SENT:
            # Only the ledger's late-success rule moves it, with its gift (``_move``).
            raise Conflict("an attempt never confirmed moves only with the money it took")
        if attempt.status is new:
            if outcome.failure_code is not attempt.failure_code:
                raise Conflict("the attempt already finished differently")
            return attempt
        if (attempt.status, new) not in ATTEMPT_TRANSITIONS:
            raise Conflict(f"an attempt cannot move from {attempt.status.value} to {new.value}")
        if new is AttemptStatus.EXPIRED and attempt.kind is not AttemptKind.CHECKOUT:
            raise Conflict("only a checkout attempt expires")
        with savepoint(conn, "the attempt's outcome"):
            done = conn.execute(
                sql.FINISH_ATTEMPT,
                (
                    new.value,
                    outcome.payment_ref or attempt.payment_ref,
                    None if outcome.failure_code is None else outcome.failure_code.value,
                    outcome.processor_code or processor_code,
                    None if new in OPEN_ATTEMPT_STATUSES else at,
                    attempt_id,
                ),
            ).fetchone()
        done = returned(done)
        return sql.attempt_record(done)

    def record_unknown_check(
        self,
        conn: Conn,
        attempt_id: AttemptId,
        *,
        next_check_at: datetime | None,
        needs_person: bool,
    ) -> AttemptRecord:
        """Count one check of an ``unknown`` attempt. ``next_check_at`` is when to look
        again (``None``: not on a timer). Once a person is needed the flag stays until the
        attempt leaves ``unknown``."""
        if next_check_at is not None:
            require_aware(next_check_at, "next_check_at")
        row = conn.execute(sql.ATTEMPT_BY_ID_FOR_UPDATE, (attempt_id,)).fetchone()
        if row is None:
            raise NotFound("no such attempt")
        if AttemptStatus(row[7]) is not AttemptStatus.UNKNOWN:
            raise Conflict("only an unknown attempt is checked")
        done = conn.execute(
            sql.RECORD_UNKNOWN_CHECK, (next_check_at, needs_person, attempt_id)
        ).fetchone()
        done = returned(done)
        return sql.attempt_record(done)

    def unknown_attempts_due(self, conn: Conn, *, now: datetime) -> list[AttemptRecord]:
        """``unknown`` attempts to check now, oldest first: those whose ``next_check_at``
        has come, and those never checked on a timer that no person has yet been asked
        about. At most ``UNKNOWN_DUE_LIMIT`` at a time (review ledger L9); each one checked
        moves on its ``next_check_at``, so the next call reaches the rest."""
        require_aware(now, "now")
        return [
            sql.attempt_record(row)
            for row in conn.execute(sql.UNKNOWN_ATTEMPTS_DUE, (now, UNKNOWN_DUE_LIMIT)).fetchall()
        ]

    def unknown_attempts(self, conn: Conn, *, limit: int = 100) -> list[AttemptRecord]:
        """Every ``unknown`` attempt, due or not, oldest first, at most ``limit``: the list
        an officer settles from (build-notes/screens.md item 2)."""
        return [
            sql.attempt_record(row)
            for row in conn.execute(sql.UNKNOWN_ATTEMPTS, (limit,)).fetchall()
        ]

    def never_confirmed_attempts(
        self, conn: Conn, *, started_after: datetime, limit: int = 100
    ) -> list[AttemptRecord]:
        """``contracts.ledger.LedgerApi.never_confirmed_attempts`` (fix-round-2 C2)."""
        require_aware(started_after, "started_after")
        return [
            sql.attempt_record(row)
            for row in conn.execute(sql.NEVER_CONFIRMED_ATTEMPTS, (started_after, limit)).fetchall()
        ]

    # --- Adjustments and unmatched payments -------------------------------------------------

    def record_adjustment(
        self,
        conn: Conn,
        gift_id: GiftId,
        *,
        kind: AdjustmentKind,
        amount_cents: SignedCents,
        processor_ref: str,
        occurred_at: datetime,
        zone: str,
        at: datetime,
    ) -> AdjustmentId | None:
        """Record one correction (decision D20). Never changes the gift. ``None`` if this
        ``(kind, processor_ref)`` is already recorded for the same gift and amount; the
        same reference with a different gift or amount is ``Conflict``."""
        amount = signed_cents(amount_cents)
        if amount == 0 or (amount > 0) != (ADJUSTMENT_SIGN[kind] > 0):
            raise InvalidInput(f"a {kind.value} has the sign of ADJUSTMENT_SIGN and is not 0")
        require_aware(at, "at")
        effective = local_date(occurred_at, zone)
        # The gift's row lock keeps two corrections of one gift apart, so the sum below is
        # the sum the new one joins (review ledger M6).
        gift = self._lock_gift(conn, gift_id)
        existing = conn.execute(sql.ADJUSTMENT_BY_REF, (kind.value, processor_ref)).fetchone()
        if existing is not None:
            _same_correction(existing, gift_id, amount)
            return None
        if gift.status is not GiftStatus.SUCCEEDED:
            raise Conflict("only a succeeded gift can be corrected")
        if abs(amount) > gift.total_cents:
            raise Conflict("a correction cannot be larger than the gift")
        before = returned(conn.execute(sql.ADJUSTMENTS_SUM_OF_GIFT, (gift_id,)).fetchone())[0]
        if gift.total_cents + before + amount < 0:
            raise Conflict("the corrections would take back more than the gift")
        church = church_of(conn)
        with savepoint(conn, "the correction"):
            row = conn.execute(
                sql.INSERT_ADJUSTMENT,
                (church, gift_id, kind.value, amount, processor_ref, occurred_at, at, effective),
            ).fetchone()
        if row is not None:
            return AdjustmentId(row[0])
        # A correction with the same reference was committed since the check above (review
        # ledger M5). It is for another gift: one for this gift would have waited for this
        # gift's lock. So it is recorded differently, never a repeat.
        raise Conflict("this correction is already recorded differently")

    def record_unmatched_payment(
        self,
        conn: Conn,
        *,
        provider_account_id: ProviderAccountId,
        payment_ref: str,
        amount_cents: Cents,
        claimed_gift_id: GiftId | None,
        reason: UnmatchedReason,
        at: datetime,
    ) -> UnmatchedPaymentId | None:
        """Record a payment that can be no gift's; its id, or ``None`` if this payment is
        already recorded (contract-gaps 17: the caller alerts with this id as the subject).
        Which payments come here is the callers' one rule (contract-gaps 16)."""
        if cents(amount_cents) == 0:
            raise InvalidInput("an unmatched payment is above zero")
        require_aware(at, "at")
        church = church_of(conn)
        with savepoint(conn, "the unmatched payment"):
            row = conn.execute(
                sql.INSERT_UNMATCHED,
                (
                    church,
                    provider_account_id,
                    payment_ref,
                    amount_cents,
                    claimed_gift_id,
                    reason.value,
                    at,
                ),
            ).fetchone()
        return None if row is None else UnmatchedPaymentId(row[0])

    def resolve_unmatched_payment(
        self,
        conn: Conn,
        payment_ref: str,
        *,
        resolution: UnmatchedResolution,
        by: UserId,
        at: datetime,
    ) -> None:
        """Record what an officer decided. Decided once: a second decision is ``Conflict``."""
        require_aware(at, "at")
        row = conn.execute(sql.UNMATCHED_FOR_UPDATE, (payment_ref,)).fetchone()
        if row is None:
            raise NotFound("no such unmatched payment")
        if row[0] != "open":
            raise Conflict("this payment has already been decided")
        with savepoint(conn, "the decision"):
            conn.execute(sql.RESOLVE_UNMATCHED, (resolution.value, at, by, payment_ref))

    # --- Authorizations ---------------------------------------------------------------------

    def record_authorization(
        self,
        conn: Conn,
        giver_id: GiverId,
        *,
        kind: AuthorizationKind,
        wording_version: str,
        text: str,
        schedule_id: ScheduleId | None,
        payment_method_id: PaymentMethodId | None,
        accepted_at: datetime,
        vault: KeyVault,
    ) -> AuthorizationId:
        """Seal ``text`` (exactly what was shown) and store it with its SHA-256 and the key
        version that sealed it. The text itself is never stored in plain."""
        if not text:
            raise InvalidInput("an authorization has the text that was shown")
        if kind in _RECURRING_KINDS and schedule_id is None:
            raise InvalidInput("a recurring authorization is for one schedule")
        require_aware(accepted_at, "accepted_at")
        church = church_of(conn)
        if conn.execute(sql.GIVER_EXISTS, (giver_id,)).fetchone() is None:
            raise NotFound("no such giver")
        # authorizations.schedule_id has no foreign key (it is set before the schedule is
        # active); the ledger checks the schedule is this giver's.
        if schedule_id is not None and (
            conn.execute(sql.SCHEDULE_OF_GIVER, (schedule_id, giver_id)).fetchone() is None
        ):
            raise NotFound("no such schedule of this giver")
        plain = text.encode("utf-8")
        new_id = AuthorizationId(uuid.uuid4())
        sealed = self._seal(
            plain,
            tenant_id=church,
            purpose=SealPurpose.AUTHORIZATION_TEXT,
            vault=vault,
            conn=conn,
            bind=place(SealPurpose.AUTHORIZATION_TEXT, new_id),
        )
        with savepoint(conn, "the authorization"):
            row = conn.execute(
                sql.INSERT_AUTHORIZATION,
                (
                    new_id,
                    church,
                    giver_id,
                    payment_method_id,
                    schedule_id,
                    kind.value,
                    wording_version,
                    sealed.encode(),
                    sealed.key_version,
                    hashlib.sha256(plain).digest(),
                    accepted_at,
                ),
            ).fetchone()
        row = returned(row)
        return AuthorizationId(row[0])

    def attach_authorization_method(
        self, conn: Conn, authorization_id: AuthorizationId, payment_method_id: PaymentMethodId
    ) -> None:
        """Name the method once. Naming the same one again changes nothing; another one, or
        any method on a revoked authorization, is ``Conflict``."""
        row = conn.execute(sql.AUTHORIZATION_FOR_UPDATE, (authorization_id,)).fetchone()
        if row is None:
            raise NotFound("no such authorization")
        current, revoked_at, _accepted = row
        if current == payment_method_id:
            return
        if current is not None:
            raise Conflict("the authorization already names its payment method")
        if revoked_at is not None:
            raise Conflict("a revoked authorization takes no payment method")
        with savepoint(conn, "the payment method"):
            conn.execute(sql.ATTACH_AUTHORIZATION_METHOD, (payment_method_id, authorization_id))

    def revoke_authorization(
        self,
        conn: Conn,
        authorization_id: AuthorizationId,
        *,
        reason: RevocationReason,
        at: datetime,
    ) -> None:
        """End the giver's permission. Revoked once: a second revocation changes nothing
        (the first reason and time stand)."""
        require_aware(at, "at")
        row = conn.execute(sql.AUTHORIZATION_FOR_UPDATE, (authorization_id,)).fetchone()
        if row is None:
            raise NotFound("no such authorization")
        _method, revoked_at, accepted_at = row
        if revoked_at is not None:
            return
        if at < accepted_at:
            raise InvalidInput("a permission cannot end before it was given")
        conn.execute(sql.REVOKE_AUTHORIZATION, (at, reason.value, authorization_id))

    def authorization_text(
        self, conn: Conn, authorization_id: AuthorizationId, *, vault: KeyVault
    ) -> str:
        """The exact wording accepted, checked against the hash stored beside it."""
        row = conn.execute(sql.AUTHORIZATION_TEXT, (authorization_id,)).fetchone()
        if row is None:
            raise NotFound("no such authorization")
        sealed_bytes, digest = row
        plain = self._open(
            Sealed.decode(bytes(sealed_bytes)),
            tenant_id=church_of(conn),
            purpose=SealPurpose.AUTHORIZATION_TEXT,
            vault=vault,
            conn=conn,
            bind=place(SealPurpose.AUTHORIZATION_TEXT, authorization_id),
        )
        if not hmac.compare_digest(hashlib.sha256(plain).digest(), bytes(digest)):
            raise Conflict("the authorization text does not match its hash")
        return plain.decode("utf-8")

    def list_adjustments(
        self, conn: Conn, *, payment_ref: str | None = None, gift_id: GiftId | None = None
    ) -> list[AdjustmentRecord]:
        """Corrections of the gift paid by ``payment_ref``, or of ``gift_id`` (exactly one),
        in the order they were recorded."""
        if (payment_ref is None) == (gift_id is None):
            raise InvalidInput("name a payment or a gift, not both")
        if gift_id is not None:
            rows = conn.execute(sql.ADJUSTMENTS_OF_GIFT, (gift_id,))
        else:
            rows = conn.execute(sql.ADJUSTMENTS_OF_PAYMENT, (payment_ref,))
        return [sql.adjustment_record(row) for row in rows.fetchall()]

    # --- Totals -----------------------------------------------------------------------------

    def totals_by_fund(self, conn: Conn, *, start: date, end: date) -> Sequence[FundTotal]:
        """Totals for ``start <= effective_date < end``, one row per fund with money: the
        succeeded gifts (their totals, covered fee included) and the corrections dated in
        the period. No decision about what may be shown is made here (P10)."""
        if start > end:
            raise InvalidInput("a period ends after it starts")
        rows = conn.execute(sql.TOTALS_BY_FUND, {"start": start, "end": end}).fetchall()
        return [
            FundTotal(
                fund_id=FundId(fund),
                gifts_cents=Cents(gifts),
                adjustments_cents=SignedCents(adjusted),
                net_cents=SignedCents(gifts + adjusted),
                gift_count=count,
                giver_count=givers,
            )
            for fund, gifts, adjusted, count, givers in rows
        ]

    def breakdown(
        self,
        conn: Conn,
        *,
        year: int,
        zone: str,
        recorded_after: datetime | None,
        recorded_until: datetime,
    ) -> Sequence[BreakdownCell]:
        """The standard breakdown's fund-month cells of ``year`` in the church's ``zone``
        (decision 12, review ledger gap 48): money **recorded** in ``(recorded_after,
        recorded_until]``, a gift by the moment its move to ``succeeded`` was recorded, a
        correction by its ``recorded_at``. Each cell carries the exact set of givers behind
        it, never a lower bound. Only cells with something recorded."""
        _require_year(year)
        local = clock_zone(zone)
        require_aware(recorded_until, "recorded_until")
        if recorded_after is not None and require_aware(recorded_after, "recorded_after") >= (
            recorded_until
        ):
            raise InvalidInput("a window ends after it starts")
        rows = conn.execute(
            sql.BREAKDOWN,
            {
                "year_start": datetime(year, 1, 1, tzinfo=local),
                "year_end": datetime(year + 1, 1, 1, tzinfo=local),
                "after": recorded_after,
                "until": recorded_until,
                "zone": zone,
            },
        ).fetchall()
        cells: dict[tuple[FundId, int], tuple[int, set[GiverId]]] = {}
        for fund, month, giver, amount in rows:
            net, givers = cells.setdefault((FundId(fund), int(month)), (0, set()))
            givers.add(GiverId(giver))
            cells[(FundId(fund), int(month))] = (net + int(amount), givers)
        return [
            BreakdownCell(
                fund_id=fund,
                month=month,
                net_cents=SignedCents(net),
                giver_ids=frozenset(givers),
            )
            for (fund, month), (net, givers) in cells.items()
        ]

    def paid_breakdown(
        self, conn: Conn, *, year: int, zone: str, payout_ids: Sequence[PayoutId]
    ) -> Mapping[PayoutId, Sequence[BreakdownCell]]:
        """``contracts.ledger.LedgerApi.paid_breakdown`` (fix-round-2 C1; fix-round-3 item
        3): the breakdown of the money each payout holds, from its charge and correction
        lines, all of it in the month its deposit is dated (its arrival date). ``zone`` is
        not needed: an arrival date is already a calendar date."""
        _require_year(year)
        del zone
        rows = conn.execute(
            sql.PAID_BREAKDOWN,
            {
                "payouts": [str(p) for p in payout_ids],
                "year_start": date(year, 1, 1),
                "year_end": date(year + 1, 1, 1),
            },
        ).fetchall()
        cells: dict[PayoutId, dict[tuple[FundId, int], tuple[int, set[GiverId]]]] = {}
        for payout, fund, month, giver, amount in rows:
            mine = cells.setdefault(PayoutId(payout), {})
            net, givers = mine.setdefault((FundId(fund), int(month)), (0, set()))
            givers.add(GiverId(giver))
            mine[(FundId(fund), int(month))] = (net + int(amount), givers)
        return {
            payout: [
                BreakdownCell(
                    fund_id=fund,
                    month=month,
                    net_cents=SignedCents(net),
                    giver_ids=frozenset(givers),
                )
                for (fund, month), (net, givers) in mine.items()
            ]
            for payout, mine in cells.items()
        }

    def unsettled_gifts_in_year(self, conn: Conn, *, year: int, zone: str) -> int:
        """How many ``pending``, ``processing`` or ``unknown`` gifts, or gifts with an open
        attempt (being charged now), could still be dated in ``year`` (decision 11: no
        statement for the year while any could). A gift's date
        falls between the day it was created and ``UNSETTLED_SLACK`` after its latest attempt
        started; a gift counts for every year that window touches, so the count errs towards
        holding a statement back."""
        _require_year(year)
        local = clock_zone(zone)
        row = conn.execute(
            sql.UNSETTLED_IN_YEAR,
            {
                "year_start": datetime(year, 1, 1, tzinfo=local),
                "year_end": datetime(year + 1, 1, 1, tzinfo=local),
                "slack": UNSETTLED_SLACK,
            },
        ).fetchone()
        return int(returned(row)[0])

    def statement_lines(self, conn: Conn, giver_id: GiverId, year: int) -> list[StatementLine]:
        """A giver's succeeded gifts dated in ``year`` (by ``effective_date``), each after
        its corrections; a gift wholly refunded, disputed or returned is left out."""
        _require_year(year)
        rows = conn.execute(
            sql.STATEMENT_LINES,
            {"giver": giver_id, "start": date(year, 1, 1), "end": date(year + 1, 1, 1)},
        ).fetchall()
        return [
            StatementLine(
                gift_id=GiftId(gift),
                effective_date=day,
                amount_cents=Cents(amount),
                fund_id=FundId(fund),
            )
            for gift, day, fund, amount in rows
            if amount > 0
        ]

    # --- Inside -----------------------------------------------------------------------------

    def _lock_gift(self, conn: Conn, gift_id: GiftId) -> GiftRecord:
        row = conn.execute(sql.GIFT_BY_ID_FOR_UPDATE, (gift_id,)).fetchone()
        if row is None:
            raise NotFound("no such gift")
        return sql.gift_record(row)

    def _move(
        self,
        conn: Conn,
        gift_id: GiftId,
        to: GiftStatus,
        *,
        reason: GiftEventReason,
        at: datetime,
        zone: str,
        attempt_id: AttemptId | None,
        provider_event_id: str | None = None,
        payment: PaymentFacts | None,
    ) -> GiftRecord:
        """``move_gift`` for any reason (``settle_unknown`` writes ``person_decided``)."""
        check_reason_target(reason, to)
        require_aware(at, "at")
        if payment is not None:
            _require_payment_times(payment)
        gift = self._lock_gift(conn, gift_id)
        if payment is not None and self._other_live_payment(conn, gift, payment):
            raise Conflict("the gift already has another payment")
        if gift.status is to:
            return gift
        check_reason(reason, gift.status, to)
        check_gift_move(gift.status, to)
        succeeded = to is GiftStatus.SUCCEEDED
        effective = None
        if succeeded:
            if payment is None:
                raise InvalidInput("a gift succeeds only with the payment that paid it")
            if payment.amount_cents != gift.total_cents:
                raise Conflict("the processor took another amount than the gift's total")
            effective = effective_date_for(
                payment.method_kind, payment.payment_created_at, payment.succeeded_at, zone
            )
        elif payment is not None and to in _NO_PAYMENT_FOR:
            raise InvalidInput(f"a move to {to.value} carries no payment")
        late = self._check_attempts(conn, gift, to, attempt_id, payment)
        values = self._paid_by(conn, gift, payment)
        church = church_of(conn)
        with savepoint(conn, "the gift's move"):
            if late is not None and attempt_id is not None and payment is not None:
                # The attempt that needed the giver (integration-seams 6.2; migration 0004),
                # or one closed "outcome never confirmed" (fix-round-2 C2; migration 0007),
                # took the money after all: it moves to succeeded with its gift, so the gift
                # and the attempt never disagree.
                self.finish_attempt(
                    conn,
                    attempt_id,
                    AttemptOutcome(AttemptStatus.SUCCEEDED, payment_ref=payment.payment_ref),
                    at=at,
                    expect=late,
                )
            conn.execute(
                sql.INSERT_EVENT,
                (
                    church,
                    gift_id,
                    gift.status.value,
                    to.value,
                    at,
                    reason.value,
                    attempt_id,
                    provider_event_id,
                ),
            )
            conn.execute(
                sql.MOVE_GIFT,
                (
                    to.value,
                    at,
                    *values,
                    payment.succeeded_at if succeeded and payment is not None else None,
                    effective,
                    gift_id,
                ),
            )
            if succeeded and payment is not None and self._payer_key is not None:
                # R3 F5: who paid, as a keyed hash, for counting people (authz.people). Set
                # once, with the success (migration 0011's trigger refuses a change).
                key, version = self._payer_key(payment.fingerprint, tenant_id=church, conn=conn)
                if key is not None:
                    conn.execute(sql.SET_PAYER_KEY, (key, version, gift_id))
        return self.get_gift(conn, gift_id)

    def _other_live_payment(self, conn: Conn, gift: GiftRecord, payment: PaymentFacts) -> bool:
        """Whether the gift already has a different payment that may still take money
        (review ledger M1, whatever the move). A payment is spent once the gift ``failed``
        or an attempt that carried it ended without money; a retry then brings a new one."""
        if gift.payment_ref is None or gift.payment_ref == payment.payment_ref:
            return False
        if gift.status is GiftStatus.FAILED:
            return False
        spent = conn.execute(sql.SPENT_PAYMENT_OF_GIFT, (gift.id, gift.payment_ref)).fetchone()
        return spent is None

    def _check_attempts(
        self,
        conn: Conn,
        gift: GiftRecord,
        to: GiftStatus,
        attempt_id: AttemptId | None,
        payment: PaymentFacts | None,
    ) -> AttemptStatus | None:
        """A move agrees with the gift's attempts (review ledger M3, webhooks F9): money
        taken only through an attempt that took it, with no other attempt still open; an
        attempt that took money moves its gift nowhere but ``succeeded``; and a gift does
        not fail or stop while an attempt of it may still take money.

        Two finished attempts may still turn out to have taken money; when that very payment
        succeeds the money is recorded through it (R4), never refused, and the attempt is
        moved to ``succeeded`` with the gift:

        * one that ended ``requires_action`` carrying the payment (the giver authenticated
          late; this is why it blocks a new attempt, M2);
        * one closed ``not_sent`` (outcome never confirmed, decision 2) while its gift is
          ``failed`` (fix-round-2 C2): the payment names this attempt (the caller checked),
          the amount is the gift's total (checked below), and an attempt that names another
          payment is refused by ``finish_attempt``. Never a new charge: this only records
          money already taken.

        Returns the status such a late success moves the attempt from, else ``None``."""
        gift_id = gift.id
        late: AttemptStatus | None = None
        if attempt_id is not None:
            row = conn.execute(sql.ATTEMPT_STATUS_OF_GIFT, (attempt_id, gift_id)).fetchone()
            if row is None:
                raise NotFound("no such attempt of this gift")
            status = AttemptStatus(row[0])
            if payment is not None and to is GiftStatus.SUCCEEDED:
                needed_giver = (
                    status is AttemptStatus.REQUIRES_ACTION and row[1] == payment.payment_ref
                )
                never_confirmed = (
                    status is AttemptStatus.NOT_SENT and gift.status is GiftStatus.FAILED
                )  # (another payment than one it names: refused by finish_attempt)
                if needed_giver or never_confirmed:
                    late = status
            if to is GiftStatus.SUCCEEDED and status not in _TOOK_MONEY and late is None:
                raise Conflict(f"a {status.value} attempt did not take the money")
            if to is not GiftStatus.SUCCEEDED and status is AttemptStatus.SUCCEEDED:
                raise Conflict("the attempt took the money; the gift succeeded")
        open_ids = {
            AttemptId(row[0])
            for row in conn.execute(sql.OPEN_ATTEMPTS_OF_GIFT, (gift_id,)).fetchall()
        }
        if to is GiftStatus.SUCCEEDED and open_ids - {attempt_id}:
            raise Conflict("another attempt of the gift is still open")
        if to in _SETTLED and open_ids:
            raise Conflict("an attempt of the gift is still open")
        return late

    def _paid_by(
        self, conn: Conn, gift: GiftRecord, payment: PaymentFacts | None
    ) -> tuple[object, ...]:
        """``payment_ref, method_kind, payment_method_id, funding, card_brand`` for the
        gift after a move that reports ``payment`` (or as they are, with none)."""
        funding_row = conn.execute(sql.GIFT_PAID_BY, (gift.id,)).fetchone()
        funding_row = returned(funding_row)
        funding, brand = funding_row
        method = None if gift.method_kind is None else gift.method_kind.value
        if payment is None:
            return (gift.payment_ref, method, gift.payment_method_id, funding, brand)
        if gift.method_kind is not None and gift.method_kind is not payment.method_kind:
            raise Conflict("the gift was set up for another method")
        method_id = gift.payment_method_id
        if payment.payment_method_id is not None:
            if gift.status not in _IN_FLIGHT:
                method_id = payment.payment_method_id
            elif method_id not in {None, payment.payment_method_id}:
                raise Conflict("the method of a charge in flight never changes")
        card = payment.method_kind is MethodKind.CARD
        return (
            payment.payment_ref,
            payment.method_kind.value,
            method_id,
            payment.funding.value if card and payment.funding is not None else None,
            payment.card_brand.value if card and payment.card_brand is not None else None,
        )


def _require_payment_times(payment: PaymentFacts) -> None:
    """The processor's times are aware; ``succeeded_at`` is required (decision 1)."""
    require_aware(payment.payment_created_at, "payment")
    if not isinstance(payment.succeeded_at, datetime):
        raise InvalidInput("a payment carries the processor's time of success")
    require_aware(payment.succeeded_at, "payment")
