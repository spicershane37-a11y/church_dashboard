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
from collections.abc import Sequence
from datetime import date, datetime

from giving.contracts.common import Page, PageRequest, decode_cursor, encode_cursor
from giving.contracts.ledger import (
    ADJUSTMENT_SIGN,
    ATTEMPT_TRANSITIONS,
    OPEN_ATTEMPT_STATUSES,
    AdjustmentKind,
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
from giving.contracts.vault import KeyVault, OpenFunction, Sealed, SealFunction, SealPurpose
from giving.core.clock import local_date
from giving.core.errors import Conflict, InvalidInput, NotFound
from giving.core.ids import (
    AdjustmentId,
    AttemptId,
    AuthorizationId,
    FundId,
    GiftId,
    GiverId,
    PaymentMethodId,
    ProviderAccountId,
    ScheduleId,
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


# FIX-PHASE(ledger): implement LedgerApi.get_attempt, latest_attempt, settle_unknown,
#   list_adjustments, breakdown, unsettled_gifts_in_year; check PaymentFacts.amount_cents and use
#   succeeded_at in move_gift (decisions 1, 6).
class Ledger:
    """``LedgerApi``. Built once with P02's ``seal`` and ``open_sealed`` (the ledger seals
    only authorization text and never opens anything else)."""

    def __init__(self, *, seal: SealFunction, open_sealed: OpenFunction) -> None:
        self._seal = seal
        self._open = open_sealed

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
        if FundStatus(row[0]) is FundStatus.ACTIVE:
            conn.execute(sql.ARCHIVE_FUND, (at, fund_id))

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
        self, conn: Conn, gift_id: GiftId, checkout_ref: str, *, at: datetime | None = None
    ) -> None:
        """Name the hosted checkout of a gift (and of its open checkout attempt). Allowed
        until the gift is final; naming the same checkout again changes nothing."""
        # FIX-PHASE(ledger): make ``at`` required and stamp updated_at with it; refuse a
        # different page while the open attempt names one (contract, review M4).
        gift = self._lock_gift(conn, gift_id)
        if gift.checkout_ref == checkout_ref:
            return
        if gift.status in {GiftStatus.SUCCEEDED, GiftStatus.CANCELLED}:
            raise Conflict("a final gift's checkout cannot change")
        with savepoint(conn, "the checkout reference"):
            conn.execute(sql.SET_GIFT_CHECKOUT_REF, (checkout_ref, gift_id))
            conn.execute(sql.SET_OPEN_ATTEMPT_CHECKOUT_REF, (checkout_ref, gift_id))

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
        move and its reason, writes the event, then the gift, in the caller's transaction.
        A move to the status the gift already has returns it unchanged."""
        check_reason_target(reason, to)
        require_aware(at, "at")
        gift = self._lock_gift(conn, gift_id)
        if gift.status is to:
            return gift
        check_reason(reason, gift.status, to)
        check_gift_move(gift.status, to)
        succeeded = to is GiftStatus.SUCCEEDED
        effective = None
        if succeeded:
            if payment is None:
                raise InvalidInput("a gift succeeds only with the payment that paid it")
            effective = effective_date_for(
                payment.method_kind,
                require_aware(payment.payment_created_at, "payment"),
                at,
                zone,
            )
        elif payment is not None and to in _NO_PAYMENT_FOR:
            raise InvalidInput(f"a move to {to.value} carries no payment")
        if attempt_id is not None and (
            conn.execute(sql.ATTEMPT_OF_GIFT, (attempt_id, gift_id)).fetchone() is None
        ):
            raise NotFound("no such attempt of this gift")
        values = self._paid_by(conn, gift, payment)
        church = church_of(conn)
        with savepoint(conn, "the gift's move"):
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
                    at if succeeded else None,
                    effective,
                    gift_id,
                ),
            )
        return self.get_gift(conn, gift_id)

    def set_next_attempt(
        self, conn: Conn, gift_id: GiftId, on: date | None, *, at: datetime | None = None
    ) -> None:
        """The date of the next retry of a ``failed`` gift, or ``None`` for no more."""
        # FIX-PHASE(ledger): make ``at`` required and stamp updated_at with it.
        gift = self._lock_gift(conn, gift_id)
        if on is not None and gift.status is not GiftStatus.FAILED:
            raise Conflict("only a failed gift has a next try")
        conn.execute(sql.SET_NEXT_ATTEMPT, (on, gift_id))

    # --- Attempts ---------------------------------------------------------------------------

    def start_attempt(
        self, conn: Conn, gift_id: GiftId, *, kind: AttemptKind, at: datetime
    ) -> AttemptRecord:
        """Write the next attempt **before** the processor is asked. Its number, its
        idempotency key, its amount (the gift's total) and its account come from the gift.
        ``Conflict`` while another attempt of the gift is open, or once the gift cannot
        take money."""
        require_aware(at, "at")
        gift = self._lock_gift(conn, gift_id)
        if gift.status not in {GiftStatus.CREATED, GiftStatus.PENDING, GiftStatus.FAILED}:
            raise Conflict(f"a {gift.status.value} gift takes no new attempt")
        if conn.execute(sql.OPEN_ATTEMPT_OF_GIFT, (gift_id,)).fetchone() is not None:
            raise Conflict("the gift already has an open attempt")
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
        self, conn: Conn, attempt_id: AttemptId, outcome: AttemptOutcome, *, at: datetime
    ) -> AttemptRecord:
        """Record what became of an attempt. The same outcome recorded again changes
        nothing; any other move outside ``ATTEMPT_TRANSITIONS`` is ``Conflict``."""
        require_aware(at, "at")
        row = conn.execute(sql.ATTEMPT_BY_ID_FOR_UPDATE, (attempt_id,)).fetchone()
        if row is None:
            raise NotFound("no such attempt")
        attempt = sql.attempt_record(row)
        processor_code = row[16]
        new = outcome.status
        if outcome.payment_ref is not None and attempt.payment_ref not in {
            None,
            outcome.payment_ref,
        }:
            raise Conflict("an attempt's payment never changes")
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
        about."""
        require_aware(now, "now")
        return [
            sql.attempt_record(row)
            for row in conn.execute(sql.UNKNOWN_ATTEMPTS_DUE, (now,)).fetchall()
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
        gift = self.get_gift(conn, gift_id)
        existing = conn.execute(sql.ADJUSTMENT_BY_REF, (kind.value, processor_ref)).fetchone()
        if existing is not None:
            if existing[0] != gift_id or existing[1] != amount:
                raise Conflict("this correction is already recorded differently")
            return None
        if gift.status is not GiftStatus.SUCCEEDED:
            raise Conflict("only a succeeded gift can be corrected")
        if abs(amount) > gift.total_cents:
            raise Conflict("a correction cannot be larger than the gift")
        church = church_of(conn)
        with savepoint(conn, "the correction"):
            row = conn.execute(
                sql.INSERT_ADJUSTMENT,
                (church, gift_id, kind.value, amount, processor_ref, occurred_at, at, effective),
            ).fetchone()
        return None if row is None else AdjustmentId(row[0])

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
    ) -> bool:
        """Record a payment that can be no gift's; ``False`` if already recorded."""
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
        return row is not None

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
        sealed = self._seal(
            plain,
            tenant_id=church,
            purpose=SealPurpose.AUTHORIZATION_TEXT,
            vault=vault,
            conn=conn,
        )
        with savepoint(conn, "the authorization"):
            row = conn.execute(
                sql.INSERT_AUTHORIZATION,
                (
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
        )
        if not hmac.compare_digest(hashlib.sha256(plain).digest(), bytes(digest)):
            raise Conflict("the authorization text does not match its hash")
        return plain.decode("utf-8")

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

    def statement_lines(self, conn: Conn, giver_id: GiverId, year: int) -> list[StatementLine]:
        """A giver's succeeded gifts dated in ``year`` (by ``effective_date``), each after
        its corrections; a gift wholly refunded, disputed or returned is left out."""
        if isinstance(year, bool) or not isinstance(year, int) or not 1 <= year <= 9998:
            raise InvalidInput("not a year")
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
        if (
            gift.status is GiftStatus.PROCESSING
            and gift.payment_ref is not None
            and gift.payment_ref != payment.payment_ref
        ):
            raise Conflict("the gift already has a payment in flight")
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
