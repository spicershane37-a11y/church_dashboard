# SPDX-License-Identifier: AGPL-3.0-or-later
"""Notify against the real neighbours (R6): P02 givers and vault, P03 ledger, P01 tenancy, P10
decide and audit, wired by ``tests/fixtures/real_stack.py``.

* The PLAN 6.7 statement set runs on the **real ledger** (``statement_lines``,
  ``totals_by_fund``; review N9), not on notify's own fake. The real ledger does not yet
  implement ``LedgerApi.unsettled_gifts_in_year`` (``FIX-PHASE(ledger)``), so that one member
  is supplied by ``SettledLedger``, a narrow stand-in that does exactly what the contract's
  docstring says and passes everything else to the real ledger. The same run on the plain
  real stack is marked ``xfail(strict=True)`` until P03's fix is merged (rule 5).
* Receipts, erasure, officer alerts and the outbox resealer run on the plain real stack.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest

from giving.audit import AuditWriter
from giving.authz import decide
from giving.contracts.authz import Action, Principal, PrincipalKind, Resource, ResourceKind, Role
from giving.contracts.email import Recipient, RecipientKind, TemplateKind
from giving.contracts.ledger import (
    AdjustmentKind,
    FundTotal,
    GiftStatus,
    NewGift,
    PaymentFacts,
    StatementLine,
)
from giving.contracts.provider import MethodKind
from giving.contracts.reasons import GiftEventReason
from giving.contracts.vault import Sealed, SealPurpose
from giving.core.clock import local_date
from giving.core.errors import Conflict
from giving.core.ids import FundId, GiftId, GiverId, StatementId, TenantId
from giving.core.money import Cents
from giving.db import tenant_tx
from giving.db.pool import Conn
from giving.ledger import Ledger
from giving.notify import (
    BaseUrlLinks,
    ConsoleSender,
    Delivery,
    NotifyDeps,
    Outbox,
    OutboxParamsResealer,
    Statements,
    queue_weekly_digest,
)
from giving.notify import repository as repo
from giving.vault import open_sealed, seal
from giving.vault.rotation import reseal_all, rotate_seal_key
from tests.fixtures import factories as f
from tests.fixtures.real_stack import BASE_URL, PoolSlugs, ReadyChurch, RealStack, ready_church
from tests.integration.notify.fakes import at_local

pytestmark = pytest.mark.db

T = TemplateKind
NY = "America/New_York"
JAN_2027 = datetime(2027, 1, 10, 15, 0, tzinfo=UTC)


@dataclass
class SettledLedger:
    """The real ledger, plus ``unsettled_gifts_in_year`` as ``contracts.ledger`` words it
    (gifts that would be dated in ``year`` and are still pending, processing or unknown),
    until P03 implements it. Nothing else is changed."""

    real: Ledger

    def unsettled_gifts_in_year(self, conn: Conn, *, year: int, zone: str) -> int:
        row = conn.execute(
            "select count(*) from gifts where status in ('pending', 'processing', 'unknown')"
            " and extract(year from created_at at time zone %s) = %s",
            (zone, year),
        ).fetchone()
        assert row is not None
        return int(row[0])

    def __getattr__(self, name: str) -> Any:
        return getattr(self.real, name)


@dataclass
class World:
    stack: RealStack
    church: ReadyChurch
    statements: Statements
    delivery: Delivery

    @property
    def tid(self) -> TenantId:
        return self.church.tenant_id

    def tx(self) -> Any:
        return tenant_tx(self.stack.pool, self.tid)

    def now(self) -> datetime:
        return self.stack.clock.now()


def deps_of(stack: RealStack, *, ledger: Any = None) -> NotifyDeps:
    """``NotifyDeps`` exactly as the wiring map builds them, optionally with ``ledger``."""
    return NotifyDeps(
        givers=stack.givers, ledger=ledger or stack.ledger, tenancy=stack.tenancy,
        decide=decide, seal=seal, open_sealed=open_sealed,
        links=BaseUrlLinks(BASE_URL, slugs=PoolSlugs(stack.pool, stack.tenancy)),
    )  # fmt: skip


@pytest.fixture
def world(real_stack: RealStack) -> World:
    church = ready_church(real_stack)
    deps = deps_of(real_stack, ledger=SettledLedger(real_stack.ledger))
    outbox = Outbox(deps)
    return World(
        stack=real_stack,
        church=church,
        statements=Statements(deps, outbox),
        delivery=Delivery(
            deps, ConsoleSender(real_stack.sent), clock=real_stack.clock, vault=real_stack.vault
        ),
    )


def giver(w: World, conn: Conn, n: int) -> GiverId:
    record = w.stack.givers.find_or_create_by_email(
        conn, email=f.giver_email(n), name=f.giver_name(n), vault=w.stack.vault, at=w.now()
    )
    return record.id


def fund(w: World, conn: Conn, name: str) -> FundId:
    return w.stack.ledger.create_fund(conn, name=name, description=None, at=w.now())


def gift(
    w: World,
    conn: Conn,
    giver_id: GiverId,
    fund_id: FundId,
    amount: int,
    *,
    succeeded: datetime | None,
    started: datetime | None = None,
    method: MethodKind = MethodKind.CARD,
) -> GiftId:
    """A gift made and moved by the real ledger: begun at ``started`` (or ``succeeded``),
    succeeded at ``succeeded`` by the processor's clock (``None``: still processing)."""
    begun = started or succeeded or w.now()
    made = w.stack.ledger.create_gift(
        conn,
        NewGift(giver_id=giver_id, fund_id=fund_id, provider_account_id=w.church.account_id,
                amount_cents=Cents(amount), method_kind=method),
        at=begun,
    )  # fmt: skip
    ref = f.fake_ref("pi")
    if method is MethodKind.BANK:
        w.stack.ledger.move_gift(conn, made.id, GiftStatus.PROCESSING, at=begun, zone=NY,
                                 reason=GiftEventReason.PROCESSOR_ACCEPTED)  # fmt: skip
    if succeeded is not None:
        w.stack.ledger.move_gift(
            conn, made.id, GiftStatus.SUCCEEDED, reason=GiftEventReason.PAYMENT_SUCCEEDED,
            at=succeeded, zone=NY,
            payment=PaymentFacts(payment_ref=ref, method_kind=method, payment_created_at=begun,
                                 succeeded_at=succeeded, amount_cents=Cents(amount)),
        )  # fmt: skip
    return made.id


def refund(w: World, conn: Conn, gift_id: GiftId, amount: int, when: datetime) -> None:
    w.stack.ledger.record_adjustment(
        conn, gift_id, kind=AdjustmentKind.REFUND, amount_cents=-amount,  # type: ignore[arg-type]
        processor_ref=f.fake_ref("re"), occurred_at=when, zone=NY, at=when,
    )  # fmt: skip


def statement_total(lines: Sequence[StatementLine]) -> int:
    return sum(line.amount_cents for line in lines)


def year_totals(totals: Sequence[FundTotal]) -> int:
    return sum(t.net_cents for t in totals)


def latest_text(w: World, conn: Conn, giver_id: GiverId) -> tuple[repo.StatementRecord, str]:
    statement = repo.statement_versions(conn, giver_id, 2026)[-1]
    text = open_sealed(
        Sealed.decode(statement.content_sealed), tenant_id=w.tid,
        purpose=SealPurpose.STATEMENT_CONTENT, vault=w.stack.vault, conn=conn,
    ).decode()  # fmt: skip
    return statement, text


# --- PLAN 6.7 on the real ledger (N9) ------------------------------------------------------


def test_the_plan_statement_set_against_the_real_ledger(world: World) -> None:
    w = world
    with w.tx() as conn:
        general, missions = fund(w, conn, "General Fund"), fund(w, conn, "Missions")
        late, bank, refunded, weekly = (giver(w, conn, n) for n in (1, 2, 3, 4))
        # A card gift at 11:50 p.m. on December 31, church time: 2026.
        gift(w, conn, late, general, 1111, succeeded=at_local(date(2026, 12, 31), 23, 50, NY))
        # A bank gift begun December 30, taken January 5: dated the day it began.
        gift(w, conn, bank, general, 2222, method=MethodKind.BANK,
             started=at_local(date(2026, 12, 30), 10, 0, NY),
             succeeded=at_local(date(2027, 1, 5), 10, 0, NY))  # fmt: skip
        to_refund = gift(w, conn, refunded, missions, 3333,
                         succeeded=at_local(date(2026, 6, 1), 12, 0, NY))  # fmt: skip
        gift(w, conn, refunded, general, 4444, succeeded=at_local(date(2026, 7, 1), 12, 0, NY))
        for week in range(52):
            sunday = date(2026, 1, 4) + timedelta(weeks=week)
            gift(w, conn, weekly, general if week % 2 else missions, 1000 + week,
                 succeeded=at_local(sunday, 9, 30, NY))  # fmt: skip
    w.stack.clock.set(JAN_2027)
    givers = (late, bank, refunded, weekly)
    with w.tx() as conn:
        report = w.statements.run_year(conn, 2026, vault=w.stack.vault, at=w.now())
        assert (report.created, report.queued, report.failed) == (4, 4, [])
        ledger_year = w.stack.ledger.totals_by_fund(
            conn, start=date(2026, 1, 1), end=date(2027, 1, 1)
        )
        # Every statement equals the real ledger's lines for that giver, and together they
        # equal the ledger's year (no correction yet dated in another year).
        for g in givers:
            statement, _ = latest_text(w, conn, g)
            lines = w.stack.ledger.statement_lines(conn, g, 2026)
            assert statement.total_cents == statement_total(lines)
        assert report.total_cents == year_totals(ledger_year)
        _, late_text = latest_text(w, conn, late)
        assert "December 31, 2026. $11.11. General Fund." in late_text
        _, bank_text = latest_text(w, conn, bank)
        assert "December 30, 2026. $22.22. General Fund." in bank_text
    assert w.delivery.deliver_due(w.stack.pool, w.tid).sent == 4
    # The refund arrives in March 2027: the 2026 statement takes it back (decision 11), the
    # 2026 totals do not (they count it in 2027): the two differ by exactly that refund.
    w.stack.clock.set(datetime(2027, 3, 3, 15, 0, tzinfo=UTC))
    with w.tx() as conn:
        refund(w, conn, to_refund, 3333, w.now())
        assert w.statements.reissue_for_giver(conn, refunded, vault=w.stack.vault, at=w.now()) == [
            2026
        ]
        statement, text = latest_text(w, conn, refunded)
        assert statement.total_cents == statement_total(
            w.stack.ledger.statement_lines(conn, refunded, 2026)
        ) == 4444  # fmt: skip
        assert "Corrected giving statement for 2026" in text
        statements_sum = sum(repo.statement_versions(conn, g, 2026)[-1].total_cents for g in givers)
        ledger_year = w.stack.ledger.totals_by_fund(
            conn, start=date(2026, 1, 1), end=date(2027, 1, 1)
        )
        assert year_totals(ledger_year) - statements_sum == 3333
    report = w.delivery.deliver_due(w.stack.pool, w.tid)
    assert report.sent == 1
    assert "Corrected: your 2026" in w.stack.sent.getvalue()


@pytest.mark.xfail(strict=True, reason="needs ledger fix: LedgerApi.unsettled_gifts_in_year")
def test_issue_year_on_the_plain_real_stack(real_stack: RealStack) -> None:
    church = ready_church(real_stack)
    w = World(real_stack, church, real_stack.statements, real_stack.delivery)
    with w.tx() as conn:
        gift(w, conn, giver(w, conn, 1), fund(w, conn, "General Fund"), 1000,
             succeeded=w.now())  # fmt: skip
    real_stack.clock.set(JAN_2027)
    with w.tx() as conn:
        assert real_stack.statements.issue_year(conn, 2026, vault=real_stack.vault, at=w.now()) == 1


def test_statements_wait_for_a_bank_gift_still_processing_on_the_real_ledger(
    world: World,
) -> None:
    """Review N2 (E3) on the real ledger's statuses."""
    w = world
    with w.tx() as conn:
        g = giver(w, conn, 1)
        general = fund(w, conn, "General Fund")
        gift(w, conn, g, general, 1000, succeeded=at_local(date(2026, 6, 1), 9, 0, NY))
        gift(w, conn, g, general, 2222, method=MethodKind.BANK,
             started=at_local(date(2026, 12, 30), 10, 0, NY), succeeded=None)  # fmt: skip
    w.stack.clock.set(at_local(date(2027, 1, 1), 0, 5, NY))
    with w.tx() as conn, pytest.raises(Conflict):
        w.statements.issue_year(conn, 2026, vault=w.stack.vault, at=w.now())


# --- Receipts, erasure and alerts on the plain real stack ----------------------------------


def test_a_receipt_through_the_real_neighbours(real_stack: RealStack) -> None:
    church = ready_church(real_stack)
    w = World(real_stack, church, real_stack.statements, real_stack.delivery)
    with w.tx() as conn:
        g = giver(w, conn, 7)
        made = gift(w, conn, g, fund(w, conn, "General Fund"), 4321, succeeded=w.now())
        real_stack.outbox(conn, kind=T.GIFT_RECEIPT,
                          recipient=Recipient(RecipientKind.GIVER, giver_id=g),
                          params={"gift_id": str(made).upper()}, vault=real_stack.vault,
                          at=w.now())  # fmt: skip
    report = real_stack.delivery.deliver_due(real_stack.pool, church.tenant_id)
    assert report.sent == 1
    out = real_stack.sent.getvalue()
    assert "To: g***@example.test" in out
    assert f"Thank you. {f.church_name(int(church.slug[-3:]))} received your gift." in out
    assert "Amount: $43.21. Fund: General Fund. Paid by: card." in out


def test_a_giver_erased_by_p02_is_sent_nothing_queued_before(real_stack: RealStack) -> None:
    """Review N6 (E4) with P02's real ``erase``."""
    church = ready_church(real_stack)
    w = World(real_stack, church, real_stack.statements, real_stack.delivery)
    with w.tx() as conn:
        g = giver(w, conn, 8)
        made = gift(w, conn, g, fund(w, conn, "General Fund"), 500, succeeded=w.now())
        real_stack.outbox(conn, kind=T.GIFT_RECEIPT,
                          recipient=Recipient(RecipientKind.GIVER, giver_id=g),
                          params={"gift_id": str(made)}, vault=real_stack.vault,
                          at=w.now())  # fmt: skip
    with w.tx() as conn:
        real_stack.givers.erase(conn, g, vault=real_stack.vault, at=w.now())
    report = real_stack.delivery.deliver_due(real_stack.pool, church.tenant_id)
    assert (report.sent, report.cancelled, report.codes) == (0, 1, ["giver_erased"])
    assert real_stack.sent.getvalue() == ""


def give_officer_a_real_identity(w: World, n: int) -> None:
    """``ready_church`` makes its officer with a placeholder identity no vault can open (see
    the hand-back, shared problems); seal a real one the way P09 does."""
    with w.tx() as conn:
        sealed = seal(
            json.dumps({"name": f.user_name(n), "email": f.user_email(n)}).encode(),
            tenant_id=w.tid, purpose=SealPurpose.USER_IDENTITY, vault=w.stack.vault, conn=conn,
        )  # fmt: skip
        conn.execute(
            "update users set identity_sealed = %s where id = %s",
            (sealed.encode(), w.church.officer),
        )


def test_an_alert_reaches_the_real_officer_with_the_real_chain_head(
    real_stack: RealStack,
) -> None:
    church = ready_church(real_stack)
    w = World(real_stack, church, real_stack.statements, real_stack.delivery)
    with w.tx() as conn:  # ready_church's officer cannot be opened: the contact gets it
        real_stack.outbox(conn, kind=T.OFFICER_ALERT, recipient=Recipient(RecipientKind.OFFICERS),
                          params={"alert": "deposit_mismatch", "subject_id": "po_FAKE1",
                                  "day": "2026-12-01"}, vault=real_stack.vault,
                          at=w.now())  # fmt: skip
        keys = [k for k, _ in repo.keys_like(conn, "officer_alert:deposit_mismatch:po_FAKE1")]
    assert keys == ["officer_alert:deposit_mismatch:po_FAKE1:2026-12-01:contact"]
    give_officer_a_real_identity(w, 1)
    audit = AuditWriter(seal=seal)
    with w.tx() as conn:
        queue_weekly_digest(real_stack.outbox, conn, "2026-W49", audit=audit,
                            vault=real_stack.vault, at=w.now())  # fmt: skip
        seq, digest = conn.execute(
            "select seq, hash from audit_log order by seq desc limit 1"
        ).fetchone()  # type: ignore[misc]
        (action,) = conn.execute("select action from audit_log where seq = %s", (seq,)).fetchone()  # type: ignore[misc]
    assert action == "audit.head_sent"  # the real writer accepts notify's entry
    assert real_stack.delivery.deliver_due(real_stack.pool, church.tenant_id).sent == 2
    out = real_stack.sent.getvalue()
    assert "To: o***@example.test" in out
    assert f"the latest entry is number {seq}, fingerprint {bytes(digest).hex()[:16]}" in out


def test_the_outbox_parameters_are_resealed_under_a_new_key(real_stack: RealStack) -> None:
    """Review N16: notify's ``Resealer`` with P02's real rotation."""
    church = ready_church(real_stack)
    w = World(real_stack, church, real_stack.statements, real_stack.delivery)
    with w.tx() as conn:
        g = giver(w, conn, 9)
        made = gift(w, conn, g, fund(w, conn, "General Fund"), 700, succeeded=w.now())
        real_stack.outbox(conn, kind=T.GIFT_RECEIPT,
                          recipient=Recipient(RecipientKind.GIVER, giver_id=g),
                          params={"gift_id": str(made)}, vault=real_stack.vault,
                          at=w.now())  # fmt: skip
        new = rotate_seal_key(conn, church.tenant_id, vault=real_stack.vault, at=w.now())
    resealer = OutboxParamsResealer(seal=seal, open_sealed=open_sealed)
    reseal_all(real_stack.pool, church.tenant_id, vault=real_stack.vault, resealers=[resealer])
    with w.tx() as conn:
        (version,) = conn.execute(
            "select sealed_key_version(params_sealed) from outbox_emails"
        ).fetchone()  # type: ignore[misc]
    assert version == new
    assert resealer.name == "outbox_emails.params_sealed"
    assert resealer.skipped == {church.tenant_id: set()}
    assert real_stack.delivery.deliver_due(real_stack.pool, church.tenant_id).sent == 1


def test_a_value_that_will_not_open_is_skipped_and_the_run_finishes(real_stack: RealStack) -> None:
    church = ready_church(real_stack)
    w = World(real_stack, church, real_stack.statements, real_stack.delivery)
    with w.tx() as conn:
        g = giver(w, conn, 10)
        general = fund(w, conn, "General Fund")
        for amount in (100, 200):
            made = gift(w, conn, g, general, amount, succeeded=w.now())
            real_stack.outbox(conn, kind=T.GIFT_RECEIPT,
                              recipient=Recipient(RecipientKind.GIVER, giver_id=g),
                              params={"gift_id": str(made)}, vault=real_stack.vault,
                              at=w.now())  # fmt: skip
        damaged = seal(b"{}", tenant_id=church.tenant_id, purpose=SealPurpose.OUTBOX_RECIPIENT,
                       vault=real_stack.vault, conn=conn)  # fmt: skip
        first = conn.execute("select id from outbox_emails order by id limit 1").fetchone()
        assert first is not None
        conn.execute(
            "update outbox_emails set params_sealed = %s where id = %s",
            (damaged.encode(), first[0]),
        )
        new = rotate_seal_key(conn, church.tenant_id, vault=real_stack.vault, at=w.now())
    resealer = OutboxParamsResealer(seal=seal, open_sealed=open_sealed)
    reseal_all(real_stack.pool, church.tenant_id, vault=real_stack.vault, resealers=[resealer],
               limit=1)  # fmt: skip
    with w.tx() as conn:
        versions = sorted(
            int(r[0])
            for r in conn.execute("select sealed_key_version(params_sealed) from outbox_emails")
        )
    assert versions == [new - 1, new]
    assert resealer.skipped == {church.tenant_id: {first[0]}}


def test_a_statement_needs_a_bound_decision_from_the_real_decide(world: World) -> None:
    w = world
    with w.tx() as conn:
        g = giver(w, conn, 1)
        gift(w, conn, g, fund(w, conn, "General Fund"), 900, succeeded=w.now())
    w.stack.clock.set(JAN_2027)
    with w.tx() as conn:
        w.statements.issue_year(conn, 2026, vault=w.stack.vault, at=w.now())
        statement = repo.statement_versions(conn, g, 2026)[-1]
        assert local_date(w.now(), NY).year == 2027
    # The real ``decide`` for the giver's own statement, bound to it, opens it.
    me = Principal(
        kind=PrincipalKind.GIVER, tenant_id=w.tid, giver_id=g, roles=frozenset({Role.GIVER})
    )
    resource = Resource(ResourceKind.STATEMENT, w.tid, owner_giver_id=g, ref=str(statement.id))
    with w.tx() as conn:
        policy = w.stack.tenancy.get_policy(conn)
        decision = decide(me, Action.VIEW_OWN_STATEMENTS, resource, policy)
        text = w.statements.open_statement(
            conn, StatementId(statement.id), decision=decision, vault=w.stack.vault
        )
    assert "Total: $9.00 (1 gift)." in text
