# SPDX-License-Identifier: AGPL-3.0-or-later
"""``Deposits`` (``contracts.authz.DepositsApi``, decision 13; review F2): a deposit by fund
for officers and the bookkeeper, its lines for the steward alone, each read logged and
committed before anything is read.

P08's ``deposit_lines`` is a narrow stand-in that obeys its docstring (one payout's lines,
with fund and giver), so a test can set each line exactly; the payout row itself is real. The
same flow against the real ``Reconciler`` is the test at the end."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import date

import pytest

from giving.audit import AuditRow, AuditWriter, read_rows
from giving.authz import Deposits
from giving.authz.deposits import Split
from giving.contracts.authz import ChurchPolicy, DepositFundRow, Role
from giving.contracts.provider import PayoutLineCategory
from giving.contracts.reasons import AccessReason
from giving.contracts.reconcile import DepositLine
from giving.core.clock import FakeClock
from giving.core.errors import NotFound, PermissionDenied
from giving.core.ids import FundId, GiverId, PayoutId, PayoutLineId, TenantId
from giving.core.money import SignedCents
from giving.db import tenant_tx
from giving.db.pool import Conn, Pool
from tests.fixtures.factories import insert_payout, make_church
from tests.fixtures.real_stack import RealStack, ready_church
from tests.integration.audit.fakes import FakeSeal, FakeVault, church_user

POLICY = ChurchPolicy()
C = PayoutLineCategory
FUNDS = [FundId(uuid.UUID(int=0x100 + n)) for n in range(3)]


def line(
    category: PayoutLineCategory,
    gross: int,
    fee: int = 0,
    *,
    fund: int | None = None,
    giver: GiverId | None = None,
    acknowledged: bool = False,
) -> DepositLine:
    return DepositLine(
        line_id=PayoutLineId(uuid.uuid4()),
        category=category,
        gross_cents=SignedCents(gross),
        fee_cents=SignedCents(fee),
        net_cents=SignedCents(gross - fee),
        fund_id=None if fund is None else FUNDS[fund],
        giver_id=giver,
        acknowledged=acknowledged,
    )


@dataclass
class LinesReconcile:
    """``ReconcileApi.deposit_lines``: the lines of one payout of this church, nothing else."""

    lines: dict[PayoutId, list[DepositLine]] = field(default_factory=dict)
    asked: list[PayoutId] = field(default_factory=list)

    def deposit_lines(self, conn: Conn, payout_id: PayoutId) -> list[DepositLine]:
        self.asked.append(payout_id)
        found = conn.execute("select 1 from payouts where id = %s", (payout_id,)).fetchone()
        return list(self.lines.get(payout_id, [])) if found else []


def deposits(app_pool: Pool, reconcile: LinesReconcile) -> Deposits:
    return Deposits(
        pool=app_pool, reconcile=reconcile, audit=AuditWriter(seal=FakeSeal()), vault=FakeVault()
    )


def payout(app_pool: Pool, clock: FakeClock) -> tuple[TenantId, PayoutId, LinesReconcile]:
    tid = make_church(app_pool, clock).tenant_id
    with tenant_tx(app_pool, tid) as conn:
        pid = PayoutId(
            insert_payout(conn, tid, clock, arrival=date(2026, 11, 30), amount_cents=5_475)
        )  # type: ignore[arg-type]
    g = [GiverId(uuid.uuid4()) for _ in range(6)]
    lines = [
        *(line(C.CHARGE, 1_000, 30, fund=0, giver=x) for x in g[:3]),
        line(C.CHARGE, 2_500, 75, fund=1, giver=g[3]),
        line(C.CHARGE, 500, 15, fund=2, giver=g[4]),
        line(C.CHARGE, 500, 15, fund=2, giver=g[5]),
        line(C.REFUND, -400),
        line(C.FEE, -1_500),
        line(C.RESERVE, -200),
        line(C.ADJUSTMENT, 100, acknowledged=True),
        line(C.CHARGE, 1_200, 30),  # a payment the books do not know
        line(C.PAYOUT, -5_475),
    ]
    return tid, pid, LinesReconcile({pid: lines})


def decided(
    app_pool: Pool, tid: TenantId, pid: PayoutId, split: Split, clock: FakeClock, k: int = 3
) -> None:
    """The split as ``Deposits.decide_splits`` stores it (its rule is tested on its own:
    ``test_authz_deposit_splits.py`` and the oracle); these tests are about the view."""
    with tenant_tx(app_pool, tid) as conn:
        conn.execute(
            "insert into deposit_splits (tenant_id, payout_id, split, threshold, decided_at)"
            " values (%s, %s, %s, %s, %s)",
            (tid, pid, split.value, k, clock.now()),
        )


def own_rows(conn: Conn) -> list[AuditRow]:
    """The church's entries, less those of connecting its first processor account
    (``change.*``, migration 0009), which the set-up writes."""
    return [r for r in read_rows(conn) if not r.action.startswith("change.")]


def entries(app_pool: Pool, tid: TenantId) -> list[tuple[str, str, str]]:
    with tenant_tx(app_pool, tid) as conn:
        return [(r.action, r.subject_kind, r.subject_id) for r in own_rows(conn)]


def refusals(rows: list[AuditRow]) -> list[tuple[str, str]]:
    """Each refusal's ``(refused action, deny reason)`` (``access.denied``, migration 0004)."""
    found = [json.loads(r.data) for r in rows if r.action == "access.denied"]
    return [(d["action"], d["deny_reason"]) for d in found]


def test_a_deposit_is_shown_by_fund_never_gift_by_gift(app_pool: Pool, clock: FakeClock) -> None:
    tid, pid, reconcile = payout(app_pool, clock)
    decided(app_pool, tid, pid, Split.SHOWN_CORRECTIONS_APART, clock)
    for who in (church_user(tid, Role.OFFICER), church_user(tid, Role.BOOKKEEPER)):
        with tenant_tx(app_pool, tid) as conn:
            view = deposits(app_pool, reconcile).view_deposit(
                conn, who, str(pid), policy=POLICY, at=clock.now()
            )
        assert view.payout_id == str(pid)
        assert view.arrival_date == date(2026, 11, 30)
        assert view.amount_cents == 5_475
        # Fund 0 from three givers; funds 1 and 2 from one and two: merged into "other".
        assert view.funds == (
            DepositFundRow(FUNDS[0], SignedCents(3_000)),
            DepositFundRow(None, SignedCents(3_500)),
        )
        assert view.fees_cents == 30 * 3 + 75 + 15 * 2 + 30 + 1_500
        assert view.corrections_cents == -400 + 100
        assert view.unexplained_cents == -200 + 1_200
        gross = sum(row.gross_cents for row in view.funds)
        total = gross + view.corrections_cents - view.fees_cents + view.unexplained_cents
        assert total == view.amount_cents
        assert "giver" not in repr(view)
    assert entries(app_pool, tid) == [("view_deposits", "payout", str(pid))] * 2


def test_corrections_from_few_givers_are_folded_into_their_funds(
    app_pool: Pool, clock: FakeClock
) -> None:
    """Follow-ups item 2: shown folded, each refund is in its fund's row (net) and no
    corrections figure is shown; the figures still add up to the amount."""
    tid = make_church(app_pool, clock).tenant_id
    with tenant_tx(app_pool, tid) as conn:
        pid = PayoutId(
            insert_payout(conn, tid, clock, arrival=date(2026, 11, 30), amount_cents=2_510)
        )  # type: ignore[arg-type]
    g = [GiverId(uuid.uuid4()) for _ in range(3)]
    lines = [
        *(line(C.CHARGE, 1_000, 30, fund=0, giver=x) for x in g),
        line(C.REFUND, -400, fund=0, giver=g[0]),
        line(C.PAYOUT, -2_510),
    ]
    reconcile = LinesReconcile({pid: lines})
    decided(app_pool, tid, pid, Split.SHOWN, clock)
    with tenant_tx(app_pool, tid) as conn:
        view = deposits(app_pool, reconcile).view_deposit(
            conn, church_user(tid, Role.OFFICER), str(pid), policy=POLICY, at=clock.now()
        )
    assert view.funds == (DepositFundRow(FUNDS[0], SignedCents(2_600)),)
    assert view.corrections_cents is None
    assert (view.fees_cents, view.unexplained_cents) == (90, 0)
    assert view.funds[0].gross_cents - view.fees_cents == view.amount_cents
    # An acknowledged line (no giver's money) is still shown with the corrections.
    reconcile.lines[pid].append(line(C.ADJUSTMENT, 100, acknowledged=True))
    with tenant_tx(app_pool, tid) as conn:
        view = deposits(app_pool, reconcile).view_deposit(
            conn, church_user(tid, Role.OFFICER), str(pid), policy=POLICY, at=clock.now()
        )
    assert view.corrections_cents == 100


@pytest.mark.parametrize(
    "givers",
    [
        [0],  # one gift
        [0, 1],  # two givers, two gifts
        [0, 0, 0],  # three gifts from one giver
        [0, 1, 1, 0],  # four gifts from two givers, in two funds
    ],
)
def test_a_deposit_from_fewer_givers_than_the_threshold_shows_its_total_only(
    app_pool: Pool, clock: FakeClock, givers: list[int]
) -> None:
    """Join note item 5: merging small funds into "other funds" leaves one row, the one gift's
    gross; and the fees or corrections, with the amount, give it too. Only the date and the
    amount the bank shows are given."""
    tid = make_church(app_pool, clock).tenant_id
    with tenant_tx(app_pool, tid) as conn:
        pid = PayoutId(insert_payout(conn, tid, clock, arrival=date(2026, 11, 30), amount_cents=1))  # type: ignore[arg-type]
    people = [GiverId(uuid.uuid4()) for _ in range(2)]
    lines = [
        line(C.CHARGE, 7_113 + n, 186, fund=n % 2, giver=people[g]) for n, g in enumerate(givers)
    ]
    lines += [line(C.REFUND, -500), line(C.RESERVE, -100)]
    reconcile = LinesReconcile({pid: lines})
    for who in (church_user(tid, Role.OFFICER), church_user(tid, Role.BOOKKEEPER)):
        with tenant_tx(app_pool, tid) as conn:
            view = deposits(app_pool, reconcile).view_deposit(
                conn, who, str(pid), policy=POLICY, at=clock.now()
            )
        assert view.total_only
        assert (view.arrival_date, view.amount_cents, view.funds) == (date(2026, 11, 30), 1, ())
        assert (view.fees_cents, view.corrections_cents, view.unexplained_cents) == (None,) * 3
    # Decided hidden for good: still total only.
    decided(app_pool, tid, pid, Split.HIDDEN, clock)
    with tenant_tx(app_pool, tid) as conn:
        view = deposits(app_pool, reconcile).view_deposit(
            conn, church_user(tid, Role.OFFICER), str(pid), policy=POLICY, at=clock.now()
        )
    assert view.total_only


def test_a_shown_split_merges_funds_by_the_threshold_it_was_decided_with(
    app_pool: Pool, clock: FakeClock
) -> None:
    """The rows are those the decision checked: a later change of the church's threshold
    never reshapes a split already shown."""
    tid, pid, reconcile = payout(app_pool, clock)
    decided(app_pool, tid, pid, Split.SHOWN_CORRECTIONS_APART, clock, k=5)
    with tenant_tx(app_pool, tid) as conn:
        view = deposits(app_pool, reconcile).view_deposit(
            conn, church_user(tid, Role.OFFICER), str(pid), policy=POLICY, at=clock.now()
        )
    assert view.funds == (DepositFundRow(None, SignedCents(6_500)),)


def test_the_viewing_is_logged_first_and_others_are_refused_with_a_trace(
    app_pool: Pool, clock: FakeClock
) -> None:
    tid, pid, reconcile = payout(app_pool, clock)
    with pytest.raises(PermissionDenied), tenant_tx(app_pool, tid) as conn:
        deposits(app_pool, reconcile).view_deposit(
            conn, church_user(tid, Role.LEADER), str(pid), policy=POLICY, at=clock.now()
        )
    for missing in (str(uuid.uuid4()), "not-an-id"):
        with pytest.raises(NotFound), tenant_tx(app_pool, tid) as conn:
            deposits(app_pool, reconcile).view_deposit(
                conn, church_user(tid, Role.OFFICER), missing, policy=POLICY, at=clock.now()
            )
    logged = entries(app_pool, tid)
    assert logged[0] == ("access.denied", "deposit", str(pid))
    with tenant_tx(app_pool, tid) as conn:
        assert refusals(own_rows(conn))[0] == ("view_deposits", "not_permitted")
    assert logged[1][0:2] == ("view_deposits", "payout")  # a missing payout: still logged
    assert len(logged) == 2  # a malformed id is refused before anything


def test_only_the_steward_sees_the_lines_with_a_reason_and_it_is_logged_first(
    app_pool: Pool, clock: FakeClock
) -> None:
    tid, pid, reconcile = payout(app_pool, clock)
    steward = church_user(tid, Role.STEWARD, code=AccessReason.FIX_FAILED_GIFT)
    with tenant_tx(app_pool, tid) as conn:
        lines = deposits(app_pool, reconcile).deposit_lines(
            conn, steward, str(pid), policy=POLICY, at=clock.now()
        )
    assert list(lines) == reconcile.lines[pid]
    refused = [
        church_user(tid, Role.OFFICER, code=AccessReason.FIX_FAILED_GIFT),
        church_user(tid, Role.STEWARD),  # no reason
        church_user(tid, Role.STEWARD, code=AccessReason.FIX_FAILED_GIFT, stepped_up=False),
    ]
    for who in refused:
        with pytest.raises(PermissionDenied), tenant_tx(app_pool, tid) as conn:
            deposits(app_pool, reconcile).deposit_lines(
                conn, who, str(pid), policy=POLICY, at=clock.now()
            )
    # An officer the church's policy widened with the lines still never sees them.
    widened = ChurchPolicy(widen={Role.OFFICER: frozenset({*POLICY.permissions(Role.STEWARD)})})
    with pytest.raises(PermissionDenied), tenant_tx(app_pool, tid) as conn:
        deposits(app_pool, reconcile).deposit_lines(
            conn, refused[0], str(pid), policy=widened, at=clock.now()
        )
    with tenant_tx(app_pool, tid) as conn:
        rows = own_rows(conn)
    assert reconcile.asked == [pid]
    first = rows[0]
    assert (first.action, first.subject_kind, first.data) == (
        "view_deposit_lines",
        "payout",
        f'{{"payout_id":"{pid}","shown_fields":["giver_id","individual_amount"]}}',
    )
    assert {(r.action, r.subject_kind, r.subject_id) for r in rows[1:]} == {
        ("access.denied", "deposit", str(pid))
    }
    assert [reason for _, reason in refusals(rows[1:])] == [
        "not_permitted",
        "reason_required",
        "step_up_required",
        "not_permitted",
    ]


def test_only_the_steward_explains_a_payment_with_a_reason_and_it_is_logged_first(
    app_pool: Pool, clock: FakeClock
) -> None:
    """Fix-round-3 item 4: ``explain_payment`` is decided and logged as the lines are."""
    tid, pid, reconcile = payout(app_pool, clock)
    steward = church_user(tid, Role.STEWARD, code=AccessReason.FIX_FAILED_GIFT)
    line_id = str(uuid.uuid4())

    def explain(who: object, policy: ChurchPolicy = POLICY) -> PayoutId:
        with tenant_tx(app_pool, tid) as conn:
            return deposits(app_pool, reconcile).explain_payment(
                conn, who, str(pid), line_id=line_id, resolution="not_a_gift",  # type: ignore[arg-type]
                policy=policy, at=clock.now(),
            )  # fmt: skip

    assert explain(steward) == pid
    refused = [
        church_user(tid, Role.OFFICER, code=AccessReason.FIX_FAILED_GIFT),
        church_user(tid, Role.BOOKKEEPER, code=AccessReason.FIX_FAILED_GIFT),
        church_user(tid, Role.STEWARD),  # no reason
        church_user(tid, Role.STEWARD, code=AccessReason.FIX_FAILED_GIFT, stepped_up=False),
    ]
    for who in refused:
        with pytest.raises(PermissionDenied):
            explain(who)
    # An officer the church's policy widened with the steward's actions still cannot.
    widened = ChurchPolicy(widen={Role.OFFICER: frozenset({*POLICY.permissions(Role.STEWARD)})})
    with pytest.raises(PermissionDenied):
        explain(refused[0], widened)
    with tenant_tx(app_pool, tid) as conn:
        rows = own_rows(conn)
    assert (rows[0].action, rows[0].subject_kind, json.loads(rows[0].data)) == (
        "explain_unmatched_payment",
        "payout",
        {"payout_id": str(pid), "line_id": line_id, "resolution": "not_a_gift"},
    )
    assert [reason for _, reason in refusals(rows[1:])] == [
        "not_permitted",
        "not_permitted",
        "reason_required",
        "step_up_required",
        "not_permitted",
    ]
    assert reconcile.asked == []  # nothing is read here: the caller reads the line after


def test_a_deposit_from_the_real_reconciler(real_stack: RealStack) -> None:
    church = ready_church(real_stack)
    tid, clock = church.tenant_id, real_stack.clock
    with tenant_tx(real_stack.pool, tid) as conn:
        pid = insert_payout(conn, tid, clock, arrival=date(2026, 11, 30), amount_cents=0)
    real = Deposits(
        pool=real_stack.pool,
        reconcile=real_stack.reconciler,
        audit=real_stack.audit,
        vault=real_stack.vault,
    )
    with tenant_tx(real_stack.pool, tid) as conn:
        view = real.view_deposit(
            conn, church.officer_principal(), str(pid), policy=POLICY, at=clock.now()
        )
    assert view.funds == ()
    assert view.total_only  # no gift at all: fewer givers than the threshold


def test_a_deposit_that_does_not_match_says_so_without_an_amount(
    app_pool: Pool, clock: FakeClock
) -> None:
    """End-to-end tester, leak 2: what the books cannot explain may be one giver's second
    payment. A total-only deposit shows only that something is to explain; a shown split's
    "unexplained" holds no giver's money (a split is shown only when every money line is a
    recorded gift or correction)."""
    tid, pid, reconcile = payout(app_pool, clock)
    with tenant_tx(app_pool, tid) as conn:
        conn.execute("update payouts set reconcile_status = 'mismatch' where id = %s", (pid,))
        hidden = deposits(app_pool, reconcile).view_deposit(
            conn, church_user(tid, Role.OFFICER), str(pid), policy=POLICY, at=clock.now()
        )
    assert (hidden.total_only, hidden.to_explain, hidden.unexplained_cents) == (True, True, None)
    decided(app_pool, tid, pid, Split.SHOWN_CORRECTIONS_APART, clock)
    with tenant_tx(app_pool, tid) as conn:
        shown = deposits(app_pool, reconcile).view_deposit(
            conn, church_user(tid, Role.OFFICER), str(pid), policy=POLICY, at=clock.now()
        )
    assert (shown.total_only, shown.to_explain) == (False, True)
