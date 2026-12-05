# SPDX-License-Identifier: AGPL-3.0-or-later
"""An officer explains what the books cannot (decision 8; contract-gaps 34), the deposit lines
``authz`` reads (D13), and P08's resealer for the officers' notes (contracts.vault)."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, date, datetime
from typing import cast

import psycopg
import pytest

from giving.contracts.authz import Principal, PrincipalKind
from giving.contracts.provider import PayoutLine, PayoutStatus
from giving.contracts.provider import PayoutLineCategory as C
from giving.contracts.reasons import LineAcknowledgement
from giving.contracts.states import ReconcileStatus
from giving.contracts.vault import KeyVault
from giving.core.errors import Conflict, InvalidInput, NotFound
from giving.core.ids import PayoutId, PayoutLineId, UserId, new_uuid
from giving.db.pool import Conn
from giving.db.tx import tenant_tx
from giving.reconcile import repository
from giving.reconcile.matching import LineMatch, LineProblem, PayoutVerdict
from giving.reconcile.resealer import SEALED_COLUMNS, AckNoteResealer
from giving.reconcile.service import Reconciler
from giving.vault import open_sealed, seal
from giving.vault.rotation import SEALED_COLUMNS as ALL_SEALED_COLUMNS
from tests.integration.reconcile.conftest import Church, World, pl

pytestmark = pytest.mark.db

NOV = date(2026, 11, 1)
SINCE = date(2026, 10, 1)
NOTE = b"sealed-officer-note"
CODE = LineAcknowledgement.PROCESSOR_RESERVE


def reserve_payout(world: World, church: Church) -> tuple[str, str, str]:
    """A paid payout of a gift and a reserve the books cannot explain: payout ref, the
    charge's line ref, the reserve's line ref."""
    _, pay = world.gift(church, 1_000)
    charge, reserve = pl(C.CHARGE, 1_000, 59, payment=pay), pl(C.RESERVE, -100)
    summary = church.processor.add_payout([charge, reserve], arrival=date(2026, 11, 10))
    world.reconciler.pull_payouts(church.tenant_id, since=SINCE)
    return summary.payout_ref, charge.line_ref, reserve.line_ref


def line_id(world: World, church: Church, ref: str) -> PayoutLineId:
    with tenant_tx(world.pool, church.tenant_id) as conn:
        found = repository.line_by_ref(conn, ref)
    assert found is not None
    return found.id


def status_of(world: World, church: Church, ref: str) -> str:
    with tenant_tx(world.pool, church.tenant_id) as conn:
        found = repository.payout_by_ref(conn, ref)
    assert found is not None
    return found.reconcile_status.value


def acknowledge(
    world: World,
    church: Church,
    line: PayoutLineId,
    by: UserId,
    *,
    code: LineAcknowledgement = CODE,
    note: bytes = NOTE,
) -> None:
    with tenant_tx(world.pool, church.tenant_id) as conn:
        world.reconciler.acknowledge_line(
            conn,
            line,
            code=code,
            note_sealed=note,
            by=world.acting(church, by),
            at=world.clock.now(),
        )


def test_an_acknowledged_reserve_lets_the_payout_match_and_the_month_be_signed(
    world: World,
) -> None:
    church = world.church()
    officer = world.officer(church)
    payout_ref, _, reserve_ref = reserve_payout(world, church)
    assert status_of(world, church, payout_ref) == "mismatch"
    acknowledge(world, church, line_id(world, church, reserve_ref), officer)
    assert status_of(world, church, payout_ref) == "matched"
    with tenant_tx(world.pool, church.tenant_id) as conn:
        row = conn.execute(
            "select ack_code, ack_note_sealed, ack_by from payout_lines where processor_ref = %s",
            (reserve_ref,),
        ).fetchone()
    assert row == (CODE.value, NOTE, officer)
    # Reconcile writes the audit entry itself, in the same transaction (lead decision).
    with tenant_tx(world.pool, church.tenant_id) as conn:
        logged = conn.execute(
            "select actor_id, data from audit_log where action = 'acknowledge_deposit_line'"
        ).fetchall()
    reserve = line_id(world, church, reserve_ref)
    assert [
        (str(a), d["line_id"], d["ack_code"]) for a, d in ((a, json.loads(d)) for a, d in logged)
    ] == [(str(officer), str(reserve), CODE.value)]
    # The acknowledgement is not a pull: the month still needs one after it settled.
    world.settle(church)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        assert world.reconciler.sign_off_month(conn, NOV, by=officer, at=world.clock.now()) == 1
        totals = conn.execute("select totals from month_signoffs").fetchone()
    assert totals is not None
    assert totals[0]["unlinked_net_cents"] == -100


def test_an_acknowledgement_is_refused_when_it_should_be(world: World) -> None:
    church = world.church()
    officer = world.officer(church)
    payout_ref, charge_ref, reserve_ref = reserve_payout(world, church)
    reserve = line_id(world, church, reserve_ref)
    with pytest.raises(InvalidInput):  # a gift's money is never acknowledged
        acknowledge(world, church, line_id(world, church, charge_ref), officer)
    with pytest.raises(InvalidInput):  # the officer's own words are required
        acknowledge(world, church, reserve, officer, note=b"")
    with pytest.raises(NotFound):
        acknowledge(world, church, PayoutLineId(new_uuid()), officer)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        conn.execute("update users set status = 'disabled' where id = %s", (officer,))
    with pytest.raises(Conflict):
        acknowledge(world, church, reserve, officer)
    other = world.officer(church)
    acknowledge(world, church, reserve, other)
    with pytest.raises(Conflict, match="already acknowledged"):  # once, said plainly
        acknowledge(world, church, reserve, other, code=LineAcknowledgement.OTHER)
    assert status_of(world, church, payout_ref) == "matched"


def test_a_line_already_explained_or_a_payout_that_arrived_is_not_acknowledged(
    world: World,
) -> None:
    church = world.church()
    officer = world.officer(church)
    gift, pay = world.gift(church, 1_000)
    world.adjust(church, gift, "refund", -100, "re_FAKE_ok")
    refund = pl(C.REFUND, -100, payment=pay, source="re_FAKE_ok")
    summary = church.processor.add_payout(
        [pl(C.CHARGE, 1_000, 59, payment=pay), refund, pl(C.RESERVE, -5)],
        arrival=date(2026, 11, 10),
    )
    church.processor.lines[summary.payout_ref].append(
        _own_line(summary.payout_ref, summary.amount_cents)
    )
    world.reconciler.pull_payouts(church.tenant_id, since=SINCE)
    with pytest.raises(Conflict, match="explained"):
        acknowledge(world, church, line_id(world, church, refund.line_ref), officer)
    own_ref = church.processor.lines[summary.payout_ref][-1].line_ref
    with pytest.raises(Conflict, match="never arrived"):
        acknowledge(
            world,
            church,
            line_id(world, church, own_ref),
            officer,
            code=LineAcknowledgement.PAYOUT_FAILED,
        )


def _own_line(payout_ref: str, amount: int) -> PayoutLine:
    """The payout's own balance line, as the processor reports it (= -amount)."""
    return replace(pl(C.PAYOUT, -amount), payout_ref=payout_ref)


def test_a_failed_payout_is_acknowledged_only_as_payout_failed(world: World) -> None:
    church = world.church()
    officer = world.officer(church)
    summary = church.processor.add_payout(
        [pl(C.FEE, -5, billed_separately=True)],
        arrival=date(2026, 11, 10),
        status=PayoutStatus.FAILED,
    )
    church.processor.lines[summary.payout_ref].append(_own_line(summary.payout_ref, -5))
    world.reconciler.pull_payouts(church.tenant_id, since=SINCE)
    own = line_id(world, church, church.processor.lines[summary.payout_ref][-1].line_ref)
    with pytest.raises(InvalidInput):
        acknowledge(world, church, own, officer, code=LineAcknowledgement.OTHER)
    assert status_of(world, church, summary.payout_ref) == "mismatch"
    acknowledge(world, church, own, officer, code=LineAcknowledgement.PAYOUT_FAILED)
    assert status_of(world, church, summary.payout_ref) == "matched"


def test_a_payout_the_processor_reported_differently_is_pulled_again_first(world: World) -> None:
    # The stored verdict saw a change the rows cannot show (here a changed arrival date):
    # an acknowledgement must not clear it.
    church = world.church()
    officer = world.officer(church)
    payout_ref, _, reserve_ref = reserve_payout(world, church)
    lines = church.processor.lines[payout_ref]
    church.processor.add_payout(lines, arrival=date(2026, 11, 11), ref=payout_ref, amount=900)
    world.reconciler.pull_payouts(church.tenant_id, since=SINCE)
    with pytest.raises(Conflict, match="pulled again"):
        acknowledge(world, church, line_id(world, church, reserve_ref), officer)


def test_a_signed_months_line_is_never_acknowledged(world: World) -> None:
    church = world.church()
    officer = world.officer(church)
    fee = pl(C.FEE, -5, billed_separately=True)
    church.processor.add_payout([fee], arrival=date(2026, 11, 10))
    world.settle(church)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        world.reconciler.sign_off_month(conn, NOV, by=officer, at=world.clock.now())
    with pytest.raises(Conflict, match="signed"):
        acknowledge(world, church, line_id(world, church, fee.line_ref), officer)


def test_the_database_refusal_becomes_a_conflict(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Two officers at once: the second's check passed, then the 0002 trigger refuses it.
    church = world.church()
    officer = world.officer(church)
    _, _, reserve_ref = reserve_payout(world, church)
    reserve = line_id(world, church, reserve_ref)
    acknowledge(world, church, reserve, officer)
    real = repository.line_by_id

    def as_if_unacknowledged(conn: Conn, wanted: PayoutLineId) -> repository.StoredLine:
        return replace(real(conn, wanted), acknowledged=False)

    def still_open(self: Reconciler, conn: Conn, payout_id: PayoutId) -> PayoutVerdict:
        stored = repository.payout_by_id(conn, payout_id)
        return PayoutVerdict(
            status=ReconcileStatus(stored.reconcile_status),
            mismatch_cents=stored.mismatch_cents,
            lines=(LineMatch(reserve_ref, problem=LineProblem.UNEXPLAINED_CATEGORY),),
        )

    monkeypatch.setattr(repository, "line_by_id", as_if_unacknowledged)
    monkeypatch.setattr(Reconciler, "payout_verdict", still_open)
    with pytest.raises(Conflict, match="refused"):
        acknowledge(world, church, reserve, officer, code=LineAcknowledgement.OTHER)


def test_a_status_change_is_acknowledged_once(world: World) -> None:
    church = world.church()
    officer = world.officer(church)
    summary = church.processor.add_payout([], arrival=date(2026, 11, 10))
    world.settle(church)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        world.reconciler.sign_off_month(conn, NOV, by=officer, at=world.clock.now())
    church.processor.add_payout(
        [], arrival=date(2026, 11, 10), ref=summary.payout_ref, status=PayoutStatus.FAILED
    )
    world.reconciler.pull_payouts(church.tenant_id, since=SINCE)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        row = conn.execute("select id, payout_id from payout_status_changes").fetchone()
    assert row is not None
    change, payout_id = row

    def answer(by: UserId, note: bytes = NOTE) -> object:
        with tenant_tx(world.pool, church.tenant_id) as conn:
            return world.reconciler.acknowledge_status_change(
                conn,
                change,
                code=LineAcknowledgement.PAYOUT_FAILED,
                note_sealed=note,
                by=world.acting(church, by),
                at=world.clock.now(),
            )

    with pytest.raises(InvalidInput):
        answer(officer, b"")
    system = Principal(kind=PrincipalKind.SYSTEM, tenant_id=church.tenant_id, label="tests")
    with pytest.raises(InvalidInput), tenant_tx(world.pool, church.tenant_id) as conn:
        world.reconciler.acknowledge_status_change(  # a person's answer, never the program's
            conn, change, code=LineAcknowledgement.PAYOUT_FAILED, note_sealed=NOTE,
            by=system, at=world.clock.now(),
        )  # fmt: skip
    stranger = world.officer(world.church())
    with pytest.raises(Conflict):
        answer(stranger)
    # A principal of another church naming this church's officer is refused before anything
    # is written (the audit entry would name the wrong church).
    elsewhere = replace(world.acting(church, officer), tenant_id=world.church().tenant_id)
    with (
        pytest.raises(Conflict, match="only a user of this church"),
        tenant_tx(world.pool, church.tenant_id) as conn,
    ):
        world.reconciler.acknowledge_status_change(
            conn, change, code=LineAcknowledgement.PAYOUT_FAILED, note_sealed=NOTE,
            by=elsewhere, at=world.clock.now(),
        )  # fmt: skip
    assert answer(officer) == payout_id
    with tenant_tx(world.pool, church.tenant_id) as conn:
        logged = conn.execute(
            "select actor_id, data from audit_log"
            " where action = 'payout.status_change_acknowledged'"
        ).fetchall()
    assert [
        (str(a), d["change_id"], d["payout_id"]) for a, d in ((a, json.loads(d)) for a, d in logged)
    ] == [(str(officer), str(change), str(payout_id))]
    with pytest.raises(NotFound):
        answer(officer)
    assert world.reconciler.self_check(church.tenant_id) is True


def test_deposit_lines_name_the_fund_and_giver_of_each_line(world: World) -> None:
    # D13: for authz's DepositsApi (by fund; lines only for the steward).
    church = world.church()
    officer = world.officer(church)
    gift, pay = world.gift(church, 1_000)
    world.adjust(church, gift, "refund", -300, "re_FAKE_dl")
    charge = pl(C.CHARGE, 1_000, 59, payment=pay)
    refund = pl(C.REFUND, -300, payment=pay, source="re_FAKE_dl")
    reserve = pl(C.RESERVE, -10)
    summary = church.processor.add_payout([charge, refund, reserve], arrival=date(2026, 11, 10))
    world.reconciler.pull_payouts(church.tenant_id, since=SINCE)
    acknowledge(world, church, line_id(world, church, reserve.line_ref), officer)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        payout = repository.payout_by_ref(conn, summary.payout_ref)
        assert payout is not None
        lines = {d.category: d for d in world.reconciler.deposit_lines(conn, payout.id)}
    assert set(lines) == {C.CHARGE, C.REFUND, C.RESERVE}
    assert (lines[C.CHARGE].fund_id, lines[C.CHARGE].giver_id) == (church.fund_id, church.giver_id)
    assert (lines[C.REFUND].fund_id, lines[C.REFUND].giver_id) == (church.fund_id, church.giver_id)
    assert (lines[C.RESERVE].fund_id, lines[C.RESERVE].giver_id) == (None, None)
    assert [lines[c].acknowledged for c in (C.CHARGE, C.REFUND, C.RESERVE)] == [
        False,
        False,
        True,
    ]
    assert (lines[C.CHARGE].gross_cents, lines[C.CHARGE].fee_cents) == (1_000, 59)
    assert lines[C.CHARGE].net_cents == 941
    # Another church cannot read them.
    other = world.church()
    with tenant_tx(world.pool, other.tenant_id) as conn, pytest.raises(NotFound):
        world.reconciler.deposit_lines(conn, payout.id)


def test_the_resealer_covers_both_note_columns_and_skips_a_note_that_will_not_open(
    world: World,
) -> None:
    """The resealer names both of P08's sealed columns (``vault.rotation`` lists them). A
    note that will not open (this world's notes are placeholder bytes) is counted once,
    skipped, and left out of later batches; the database still refuses any other rewrite
    of an acknowledged note (migration 0003 allows only a re-seal under the current key).
    The re-seal itself runs on the real vault in ``test_reconcile_real_stack.py``."""
    assert set(SEALED_COLUMNS) <= set(ALL_SEALED_COLUMNS)
    church = world.church()
    officer = world.officer(church)
    _, _, reserve_ref = reserve_payout(world, church)
    acknowledge(world, church, line_id(world, church, reserve_ref), officer)
    resealer = AckNoteResealer(seal=seal, open_sealed=open_sealed)
    assert resealer.name == "reconcile.ack_notes"
    vault = cast("KeyVault", object())  # never reached: the note does not even decode
    for dealt in (1, 0):
        with tenant_tx(world.pool, church.tenant_id) as conn:
            assert (
                resealer.reseal_batch(conn, church.tenant_id, vault=vault, version=2, limit=10)
                == dealt
            )
    with (
        pytest.raises(psycopg.errors.RaiseException),
        tenant_tx(world.pool, church.tenant_id) as conn,
    ):
        conn.execute(
            "update payout_lines set ack_note_sealed = %s where processor_ref = %s",
            (b"resealed", reserve_ref),
        )


def test_an_acknowledgement_after_the_month_settled_is_not_taken_for_a_pull(
    world: World,
) -> None:
    # Review F5: only a pull proves the processor's list was read after the month ended.
    church = world.church()
    officer = world.officer(church)
    _, _, reserve_ref = reserve_payout(world, church)  # pulled on 1 December
    world.clock.set(datetime(2026, 12, 3, 12, tzinfo=UTC))
    acknowledge(world, church, line_id(world, church, reserve_ref), officer)
    with tenant_tx(world.pool, church.tenant_id) as conn, pytest.raises(Conflict, match="pulled"):
        world.reconciler.sign_off_month(conn, NOV, by=officer, at=world.clock.now())


def test_a_signed_months_payout_that_failed_explains_its_money_sent_again(world: World) -> None:
    # Review F4 with decision 8: the failed payout is known by its latest status (recorded
    # beside the frozen month), and the next payout's reversal line is explained by it.
    church = world.church()
    officer = world.officer(church)
    failed = church.processor.add_payout([pl(C.RESERVE, 0)], arrival=date(2026, 11, 10))
    church.processor.lines[failed.payout_ref][0] = replace(
        pl(C.FEE, -5, billed_separately=True), payout_ref=failed.payout_ref
    )
    church.processor.add_payout(
        church.processor.lines[failed.payout_ref], arrival=date(2026, 11, 10), ref=failed.payout_ref
    )
    world.settle(church)
    with tenant_tx(world.pool, church.tenant_id) as conn:
        world.reconciler.sign_off_month(conn, NOV, by=officer, at=world.clock.now())
    church.processor.add_payout(
        church.processor.lines[failed.payout_ref],
        arrival=date(2026, 11, 10),
        ref=failed.payout_ref,
        status=PayoutStatus.FAILED,
    )
    resent = church.processor.add_payout(
        [pl(C.PAYOUT_REVERSAL, -5, source=failed.payout_ref)], arrival=date(2026, 12, 4)
    )
    world.reconciler.pull_payouts(church.tenant_id, since=SINCE)
    assert status_of(world, church, resent.payout_ref) == "matched"
