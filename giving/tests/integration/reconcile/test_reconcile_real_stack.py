# SPDX-License-Identifier: AGPL-3.0-or-later
"""P08 against the real neighbours (DECISIONS-AFTER-REVIEW R6): a gift paid on a hosted page of
the real ``FakeProvider`` (P04), recorded by the real ledger (P03), paid out by the Fake,
pulled and matched; alerts through the real outbox (P11), audit entries through the real
writer (P10), settings from the real tenancy (P01). (The gift is recorded with the ledger
directly rather than through P05's checkout, whose ``start`` is being changed by its own fix.)

Every test runs on the stack exactly as wired: P04's ``accounts_to_visit`` and the Fake's
``fail_payout``/``add_reserve`` are real since the integration (the fix-phase stand-in and
marks are gone).
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from typing import Any

import psycopg
import pytest

from giving.contracts.ledger import GiftStatus, NewGift, PaymentFacts
from giving.contracts.provider import (
    CheckoutMode,
    CheckoutRequest,
    MethodKind,
    PayoutLineCategory,
    PayoutStatus,
)
from giving.contracts.reasons import GiftEventReason, LineAcknowledgement
from giving.contracts.settings import FeeRate
from giving.contracts.stuck import StuckKind
from giving.contracts.vault import Sealed, SealPurpose, bind
from giving.core.ids import new_uuid
from giving.core.money import BasisPoints, Cents
from giving.db.pool import Conn
from giving.db.tx import tenant_tx
from giving.providers.fake import FakeProvider
from giving.reconcile import Reconciler, repository
from giving.reconcile.resealer import AckNoteResealer
from giving.vault import open_sealed, seal
from giving.vault.rotation import reseal_all, rotate_seal_key
from tests.fixtures.factories import insert_giver
from tests.fixtures.real_stack import ReadyChurch, RealStack, ready_church
from tests.integration.reconcile.conftest import card_payment

pytestmark = pytest.mark.db


def reconciler(stack: RealStack) -> Reconciler:
    """P08 as the stack wires it: the real factory, outbox, audit writer and tenancy."""
    return stack.reconciler


def fake_of(stack: RealStack, church: ReadyChurch) -> FakeProvider:
    with tenant_tx(stack.pool, church.tenant_id) as conn:
        stack.factory.provider_for(church.tenant_id, conn)  # makes the Fake for the account
    return stack.fakes.get(church.tenant_id, church.account_id)


def give(stack: RealStack, church: ReadyChurch, amount: int) -> str:
    """A one-time card gift: paid on the Fake's hosted page, recorded by the real ledger as
    P05 does (created, pending, succeeded with the processor's facts); returns its payment."""
    clock, zone = stack.clock, "America/New_York"
    with tenant_tx(stack.pool, church.tenant_id) as conn:
        funds = [f.id for f in stack.ledger.list_funds(conn) if f.name == "General"]
        fund = (
            funds[0]
            if funds
            else stack.ledger.create_fund(conn, name="General", description=None, at=clock.now())
        )  # a second gift goes to the same fund
        giver = insert_giver(conn, church.tenant_id, clock)
        gift = stack.ledger.create_gift(
            conn,
            NewGift(
                giver_id=giver,
                fund_id=fund,
                provider_account_id=church.account_id,
                amount_cents=Cents(amount),
            ),
            at=clock.now(),
        )
    fake = fake_of(stack, church)
    redirect = fake.create_checkout(
        CheckoutRequest(
            mode=CheckoutMode.PAYMENT,
            amount_cents=Cents(amount),
            method_kinds=(MethodKind.CARD,),
            reference=str(gift.id),
            attempt_reference=str(new_uuid()),
            customer_ref=None,
            success_url="https://giving.example.test/thanks",
            cancel_url="https://giving.example.test/give",
            description="Gift to General",
            save_method=False,
        ),
        idempotency_key=f"checkout-{gift.id}",
    )
    result = fake.complete_checkout(redirect.checkout_ref, method_kind=MethodKind.CARD)
    assert result.payment_ref is not None
    payment = fake.fetch_payment(result.payment_ref)
    with tenant_tx(stack.pool, church.tenant_id) as conn:
        stack.ledger.move_gift(
            conn,
            gift.id,
            GiftStatus.PENDING,
            reason=GiftEventReason.CHECKOUT_OPENED,
            at=clock.now(),
            zone=zone,
        )
        stack.ledger.move_gift(
            conn,
            gift.id,
            GiftStatus.SUCCEEDED,
            reason=GiftEventReason.PAYMENT_SUCCEEDED,
            at=clock.now(),
            zone=zone,
            payment=PaymentFacts(
                payment_ref=payment.payment_ref,
                method_kind=MethodKind.CARD,
                payment_created_at=payment.created_at,
                succeeded_at=payment.succeeded_at or payment.created_at,
                amount_cents=payment.amount_cents,
                card_brand=payment.card_brand,
            ),
        )
    return payment.payment_ref


def paid_out(stack: RealStack, church: ReadyChurch) -> str:
    fake = fake_of(stack, church)
    ref = fake.add_payout()
    stack.clock.advance(timedelta(days=3))
    fake.advance()
    return ref


def _pull_and_check(stack: RealStack, p08: Reconciler, church: ReadyChurch) -> None:
    _ = give(stack, church, 2_500)
    ref = paid_out(stack, church)
    since = stack.clock.now().date() - timedelta(days=40)
    assert p08.pull_payouts(church.tenant_id, since=since) == 1
    with tenant_tx(stack.pool, church.tenant_id) as conn:
        payout = repository.payout_by_ref(conn, ref)
        assert payout is not None
        assert payout.processor_status is PayoutStatus.PAID
        assert payout.reconcile_status.value == "matched", p08.payout_verdict(conn, payout.id)
        lines = p08.deposit_lines(conn, payout.id)
        actions = [r[0] for r in conn.execute("select action from audit_log order by seq")]
    assert [line.fund_id is not None for line in lines if line.category.value == "charge"] == [True]
    assert "provider.key_opened" in actions  # the real factory, audited by the real writer


def test_a_real_gift_is_paid_out_pulled_and_matched(real_stack: RealStack) -> None:
    church = ready_church(real_stack)
    _pull_and_check(real_stack, reconciler(real_stack), church)


def test_the_stack_as_wired_pulls_payouts(real_stack: RealStack) -> None:
    church = ready_church(real_stack)
    _pull_and_check(real_stack, reconciler(real_stack), church)


def test_alerts_and_the_audit_entry_go_through_the_real_outbox_and_writer(
    real_stack: RealStack,
) -> None:
    # P11 accepts every alert P08 queues (its parameters, its de-duplication), and P10's
    # writer accepts payout.reopened with its registered keys.
    stack = real_stack
    church = ready_church(stack)
    p08 = reconciler(stack)
    _ = give(stack, church, 2_500)
    ref = paid_out(stack, church)
    since = stack.clock.now().date() - timedelta(days=40)
    p08.pull_payouts(church.tenant_id, since=since)
    with tenant_tx(stack.pool, church.tenant_id) as conn:
        payout = repository.payout_by_ref(conn, ref)
        assert payout is not None
        p08._signed_payout(  # the branch a failed payout of a signed month takes
            conn,
            church.tenant_id,
            payout,
            _with_status(fake_of(stack, church), ref, PayoutStatus.FAILED),
            at=stack.clock.now(),
        )
        p08._failed(
            conn, (StuckKind.PAYOUT_ACCOUNT, str(church.account_id)), "provider_error",
            at=stack.clock.now(),
        )  # fmt: skip
        for _ in range(5):
            p08._failed(
                conn, (StuckKind.PAYOUT, "po_FAKE_stuck"), "signed_month", at=stack.clock.now()
            )
        p08.record_rate_decision(
            conn,
            entered_card_rate=FeeRate(BasisPoints(220), Cents(30)),
            approved_on=stack.clock.now().date() - timedelta(days=2),
            at=stack.clock.now(),
        )
        p08.observe_payment_fee(
            conn,
            card_payment("pi_FAKE_rate", 1_000, stack.clock, fee_cents=Cents(59)),
            at=stack.clock.now(),
        )
        kinds = conn.execute(
            "select count(*) from outbox_emails where kind = 'officer_alert'"
            " and dedupe_key not like 'officer_alert:account_connected:%%'"
        ).fetchone()
        audit = conn.execute(
            "select data::text from audit_log where action = 'payout.reopened'"
        ).fetchone()
    assert kinds == (5,)  # reopened, account, stuck (first), stuck set aside, rate
    assert audit is not None
    assert json.loads(audit[0])["to_status"] == "failed"
    assert not p08.self_check(church.tenant_id)  # the reopened payout and the stuck item
    with tenant_tx(stack.pool, church.tenant_id) as conn:
        alerts = conn.execute(
            "select count(*) from outbox_emails where kind = 'officer_alert'"
            " and dedupe_key not like 'officer_alert:account_connected:%%'"
        ).fetchone()
    assert alerts == (6,)  # and self_check_failed


def _with_status(fake: FakeProvider, ref: str, status: PayoutStatus) -> object:
    from dataclasses import replace

    (summary,) = [s for s in fake.list_payouts(date(2000, 1, 1)) if s.payout_ref == ref]
    return replace(summary, status=status)


def test_a_payout_that_fails_after_sign_off_reopens_the_question(real_stack: RealStack) -> None:
    # Decision 8 with the Fake's own failed payout: the signed month is recorded as reopened
    # and the re-sent money in the next payout is explained by the failed one.
    stack = real_stack
    church = ready_church(stack)
    p08 = reconciler(stack)
    _ = give(stack, church, 2_500)
    ref = paid_out(stack, church)  # arrives in December
    stack.clock.set(datetime(2027, 1, 3, 12, tzinfo=UTC))
    since = date(2026, 11, 1)
    p08.pull_payouts(church.tenant_id, since=since)
    with tenant_tx(stack.pool, church.tenant_id) as conn:
        p08.sign_off_month(conn, date(2026, 12, 1), by=church.officer, at=stack.clock.now())
    fake = fake_of(stack, church)
    fake.fail_payout(ref)
    _ = give(stack, church, 1_000)
    resent = paid_out(stack, church)
    p08.pull_payouts(church.tenant_id, since=since)
    with tenant_tx(stack.pool, church.tenant_id) as conn:
        rows = conn.execute("select from_status, to_status from payout_status_changes").fetchall()
        later = repository.payout_by_ref(conn, resent)
    assert rows == [("paid", "failed")]
    assert later is not None
    assert later.reconcile_status.value == "matched"


def test_a_reserve_keeps_the_payout_open_until_acknowledged(real_stack: RealStack) -> None:
    stack = real_stack
    church = ready_church(stack)
    p08 = reconciler(stack)
    _ = give(stack, church, 2_500)
    fake = fake_of(stack, church)
    fake.add_reserve(-500)
    ref = paid_out(stack, church)
    p08.pull_payouts(church.tenant_id, since=stack.clock.now().date() - timedelta(days=40))
    with tenant_tx(stack.pool, church.tenant_id) as conn:
        payout = repository.payout_by_ref(conn, ref)
        assert payout is not None
        assert payout.reconcile_status.value == "mismatch"
        (reserve,) = [
            line
            for line in p08.deposit_lines(conn, payout.id)
            if line.category is PayoutLineCategory.RESERVE
        ]
        p08.acknowledge_line(
            conn,
            reserve.line_id,
            code=LineAcknowledgement.PROCESSOR_RESERVE,
            note_sealed=b"sealed-note",
            by=church.officer_principal(),
            at=stack.clock.now(),
        )
        assert repository.payout_by_id(conn, payout.id).reconcile_status.value == "matched"


def _note(
    stack: RealStack, church: ReadyChurch, conn: Conn, words: bytes, table: str, row: object
) -> bytes:
    return seal(
        words, tenant_id=church.tenant_id, purpose=SealPurpose.AUDIT_REASON_NOTE,
        vault=stack.vault, conn=conn, bind=bind(table, "ack_note_sealed", row),
    ).encode()  # fmt: skip


def _notes(stack: RealStack, church: ReadyChurch) -> dict[str, tuple[int, bytes]]:
    """Each acknowledgement note's key version and words, by table."""
    found: dict[str, tuple[int, bytes]] = {}
    with tenant_tx(stack.pool, church.tenant_id) as conn:
        for table in ("payout_lines", "payout_status_changes"):
            (row, stored) = conn.execute(
                f"select id, ack_note_sealed from {table} where ack_note_sealed is not null"  # noqa: S608
            ).fetchone()  # type: ignore[misc]
            sealed = Sealed.decode(bytes(stored))
            words = open_sealed(
                sealed, tenant_id=church.tenant_id, purpose=SealPurpose.AUDIT_REASON_NOTE,
                vault=stack.vault, conn=conn, bind=bind(table, "ack_note_sealed", row),
            )  # fmt: skip
            found[table] = (sealed.key_version, words)
    return found


def test_both_acknowledgement_notes_are_resealed_under_a_new_key_even_in_a_signed_month(
    real_stack: RealStack,
) -> None:
    """The reconcile marker once in ``vault/rotation.py``, finished: migration 0003 lets an
    acknowledged note be re-sealed under the church's current key (and nothing else), in a
    signed month too, and P08's resealer does it with P02's real rotation."""
    stack = real_stack
    church = ready_church(stack)
    p08 = reconciler(stack)
    _ = give(stack, church, 2_500)
    fake = fake_of(stack, church)
    fake.add_reserve(-500)
    ref = paid_out(stack, church)  # arrives in December
    since = date(2026, 11, 1)
    p08.pull_payouts(church.tenant_id, since=since)
    with tenant_tx(stack.pool, church.tenant_id) as conn:
        payout = repository.payout_by_ref(conn, ref)
        assert payout is not None
        (reserve,) = [
            line
            for line in p08.deposit_lines(conn, payout.id)
            if line.category is PayoutLineCategory.RESERVE
        ]
        p08.acknowledge_line(
            conn, reserve.line_id, code=LineAcknowledgement.PROCESSOR_RESERVE,
            note_sealed=_note(
                stack, church, conn, b"held for disputes", "payout_lines", reserve.line_id
            ),
            by=church.officer_principal(), at=stack.clock.now(),
        )  # fmt: skip
    stack.clock.set(datetime(2027, 1, 3, 12, tzinfo=UTC))
    p08.pull_payouts(church.tenant_id, since=since)
    with tenant_tx(stack.pool, church.tenant_id) as conn:
        p08.sign_off_month(conn, date(2026, 12, 1), by=church.officer, at=stack.clock.now())
    fake.fail_payout(ref)
    p08.pull_payouts(church.tenant_id, since=since)
    with tenant_tx(stack.pool, church.tenant_id) as conn:
        (change,) = conn.execute("select id from payout_status_changes").fetchone()  # type: ignore[misc]
        p08.acknowledge_status_change(
            conn, change, code=LineAcknowledgement.PAYOUT_FAILED,
            note_sealed=_note(
                stack, church, conn, b"bank closed the account", "payout_status_changes", change
            ),
            by=church.officer_principal(), at=stack.clock.now(),
        )  # fmt: skip
        old_line_note = conn.execute(
            "select ack_note_sealed from payout_lines where ack_note_sealed is not null"
        ).fetchone()
        new = rotate_seal_key(conn, church.tenant_id, vault=stack.vault, at=stack.clock.now())
    before = _notes(stack, church)
    reseal_all(
        stack.pool, church.tenant_id, vault=stack.vault,
        resealers=[AckNoteResealer(seal=seal, open_sealed=open_sealed)],
    )  # fmt: skip
    after = _notes(stack, church)
    assert {t: v for t, (v, _) in after.items()} == {
        "payout_lines": new,
        "payout_status_changes": new,
    }
    assert {t: w for t, (_, w) in after.items()} == {t: w for t, (_, w) in before.items()}
    # Nothing else gets through: the old (older-key) note back, or another code.
    assert old_line_note is not None
    for change_sql, args in (
        ("update payout_lines set ack_note_sealed = %s where ack_note_sealed is not null",
         (bytes(old_line_note[0]),)),
        ("update payout_lines set ack_code = 'other' where ack_code is not null", ()),
        ("update payout_status_changes set ack_code = 'other'", ()),
    ):  # fmt: skip
        with (
            pytest.raises(psycopg.errors.RaiseException),
            tenant_tx(stack.pool, church.tenant_id) as conn,
        ):
            conn.execute(change_sql, args)


def test_a_note_resealed_meanwhile_by_another_run_is_left_and_nothing_fails(
    real_stack: RealStack,
) -> None:
    """Compare and swap: another re-seal run moves the note to the current key while this
    one is between reading and writing it. The database would refuse this run's write (not
    newer), so without the swap the whole batch fails; with it, the row is simply left."""
    stack = real_stack
    church = ready_church(stack)
    p08 = reconciler(stack)
    _ = give(stack, church, 2_500)
    fake = fake_of(stack, church)
    fake.add_reserve(-500)
    ref = paid_out(stack, church)
    p08.pull_payouts(church.tenant_id, since=stack.clock.now().date() - timedelta(days=40))
    with tenant_tx(stack.pool, church.tenant_id) as conn:
        payout = repository.payout_by_ref(conn, ref)
        assert payout is not None
        (reserve,) = [
            line
            for line in p08.deposit_lines(conn, payout.id)
            if line.category is PayoutLineCategory.RESERVE
        ]
        p08.acknowledge_line(
            conn, reserve.line_id, code=LineAcknowledgement.PROCESSOR_RESERVE,
            note_sealed=_note(
                stack, church, conn, b"held for disputes", "payout_lines", reserve.line_id
            ),
            by=church.officer_principal(), at=stack.clock.now(),
        )  # fmt: skip
        new = rotate_seal_key(conn, church.tenant_id, vault=stack.vault, at=stack.clock.now())
    other_run = AckNoteResealer(seal=seal, open_sealed=open_sealed)

    def open_while_another_run_reseals(sealed: Sealed, **kw: Any) -> bytes:
        reseal_all(stack.pool, church.tenant_id, vault=stack.vault, resealers=[other_run])
        return open_sealed(sealed, **kw)

    slow = AckNoteResealer(seal=seal, open_sealed=open_while_another_run_reseals)
    with tenant_tx(stack.pool, church.tenant_id) as conn:
        assert slow.reseal_batch(
            conn, church.tenant_id, vault=stack.vault, version=new, limit=10
        ) == 1  # fmt: skip
    notes = _notes_of(stack, church, "payout_lines")
    assert notes == (new, b"held for disputes")


def _notes_of(stack: RealStack, church: ReadyChurch, table: str) -> tuple[int, bytes]:
    with tenant_tx(stack.pool, church.tenant_id) as conn:
        (row, stored) = conn.execute(
            f"select id, ack_note_sealed from {table} where ack_note_sealed is not null"  # noqa: S608
        ).fetchone()  # type: ignore[misc]
        sealed = Sealed.decode(bytes(stored))
        words = open_sealed(
            sealed, tenant_id=church.tenant_id, purpose=SealPurpose.AUDIT_REASON_NOTE,
            vault=stack.vault, conn=conn, bind=bind(table, "ack_note_sealed", row),
        )  # fmt: skip
    return sealed.key_version, words
