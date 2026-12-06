# SPDX-License-Identifier: AGPL-3.0-or-later
"""Deposits for church screens: ``contracts.authz.DepositsApi`` (decision 13; review F2;
follow-ups note items 1 and 2).

``view_deposit`` (officers and the bookkeeper, ``view_deposits``) shows one payout **never
gift by gift, never a name or a giver id**: either its **split** (totals by fund, fees,
corrections and what the books cannot explain) or, until the split is decided shown, its
**total only** (the arrival date and the amount the bank statement shows anyway).
``deposit_lines`` (the steward, ``view_deposit_lines``: reason and fresh code) returns P08's
lines as they are. Both reads write their audit entry in their own committed transaction
**before** anything is read (decision 15).

**Why a split is not simply shown when the deposit is big enough.** The totals screen shows,
for every published snapshot, each fund's total by month, so each *window* between two
snapshots shows each fund-month's change (``authz.totals``). A deposit's fund rows cover the
same gifts cut another way (by payout, not by the time recorded). A fund-month's change minus
the shown rows of every other deposit in it leaves the rest: if that rest is one gift (a
deposit from one giver, shown total only), it names that gift's fund; if a deposit straddles
two windows, its part in each can be worked out the same way (join note section 7 items 1
and 2; the follow-ups note gives worked examples).

**The rule as built** (``plan_splits``; *k* is ``policy.small_group_threshold``). The
gifts and corrections the ledger has recorded are *entries*; each lies in one *cell*: the
published window that counted the payout holding it (a totals snapshot's window is a set of
whole pulled payouts, fix-round-2 C1, so no deposit straddles two windows) and its month in
the church's zone. A window is *settled* once every entry in it is on a pulled payout, which
it now always is (kept as a check).
Each deposit's split is decided **once** and stored (``deposit_splits``, migration 0006;
sticky both ways), and only when it is *ready*: the payout is ``paid``, every charge and
correction line on it is one of the ledger's entries, and every such entry lies in a
published, settled window. Until then it is shown total only. Ready deposits are decided in
order, most givers first, ties by id (so the smallest are hidden first), and one is shown
only if, with it and every split shown before:

1. **its rows hold no small part**: each fund's part of it (gifts, and its corrections when
   folded), cut by cell, comes from at least *k* distinct givers, and so do its corrections
   when shown apart, together and fund by fund (a gross row less its fund's net total),
   unless it has none. (So no shown deposit has an "other funds" row: a fund's part of a
   merged row can come out by difference with the totals, which show each fund.)
2. **what stays hidden in each cell it touches is no small group**: the entries of the cell
   (all funds together) not in a shown split come from at least *k* givers, or there are none;
   and the same for each whole window it touches (the totals' quarter and year figures add a
   window's months together; found by soaking the oracle);
3. **nor in each of its fund-cells**: the entries of the cell in one fund not in a shown split,
   leaving out hidden deposits lying wholly inside that fund-cell (their bank amounts already
   are their part of it), come from at least *k* givers, or there are none.

Otherwise its split is hidden for good. Rules 2 and 3 are the lead's complementary hiding
("the hidden deposits of a period together come from at least *k* givers, or are all of
them"), taken cell by cell and fund by fund; rule 1 closes the windows a deposit straddles.
A shown split's entries all lie in published windows, so a later snapshot never meets them.

**Corrections (follow-ups item 2).** A shown deposit's corrections (refunds, returns,
disputes and their reversals) are shown apart only when they come from at least *k* givers
and pass rule 1 as a row; otherwise each is folded into its fund's row (the rows are then
net of corrections) and ``corrections_cents`` is ``None``. Either way
``funds + corrections - fees + unexplained`` is the amount.

**What is proved, and what is not**: ``tests/property/authz/test_authz_deposits_oracle.py``
and the follow-ups note.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Final

from giving.authz.decide import decide
from giving.authz.guard import raise_for
from giving.authz.people import church_tokens, people, small, token_of
from giving.authz.readlog import CommittedLog, church_of
from giving.contracts.audit import AuditFunction, JsonValue, SubjectRef
from giving.contracts.authz import (
    Action,
    ChurchPolicy,
    Decision,
    DenyReason,
    DepositFundRow,
    DepositView,
    Effect,
    Field,
    Principal,
    Resource,
    ResourceKind,
    require_decision_for,
)
from giving.contracts.provider import PayoutLineCategory
from giving.core.errors import NotFound
from giving.core.ids import FundId, GiverId, PayoutId, TenantId
from giving.core.money import SignedCents

if TYPE_CHECKING:
    from giving.contracts.reconcile import DepositLine, ReconcileApi
    from giving.contracts.vault import KeyVault
    from giving.db.pool import Conn, Pool

_C = PayoutLineCategory
CORRECTIONS: Final = frozenset(
    {_C.REFUND, _C.REFUND_FAILURE, _C.DISPUTE, _C.DISPUTE_REVERSAL, _C.RETURN}
)
MONEY_LINES: Final = CORRECTIONS | {_C.CHARGE}
"""Lines that are some giver's money: a split is shown only when each is a ledger entry."""
_UNKNOWN_GIVER: Final = GiverId(uuid.UUID(int=0))
_LINE_FIELDS: Final = frozenset({Field.INDIVIDUAL_AMOUNT, Field.GIVER_ID})


class Split(StrEnum):
    """How a deposit is shown, decided once (``deposit_splits.split``, migration 0006)."""

    HIDDEN = "hidden"  # total only, for good
    SHOWN = "shown"  # by fund, corrections folded into the fund rows
    SHOWN_CORRECTIONS_APART = "shown_corrections_apart"  # by fund, corrections on their own


type Cell = tuple[int, int, int]
"""``(year, snapshot seq, month)``: the published window an entry was recorded in, and its
month in the church's zone."""


@dataclass(frozen=True, slots=True)
class Entry:
    """One gift or correction the ledger recorded (a totals entry), as the planner sees it
    (never shown). ``cell`` is ``None`` while its window is not published."""

    key: str
    giver: GiverId
    fund: FundId
    cell: Cell | None
    correction: bool


@dataclass(frozen=True, slots=True)
class Payout:
    """One payout as the planner sees it: its entries, and whether it is ``ready``: paid,
    and every charge and correction line on it one of the ledger's entries."""

    payout_id: PayoutId
    entries: tuple[Entry, ...]
    ready: bool


def _payout_id(text: str) -> PayoutId:
    try:
        return PayoutId(uuid.UUID(text))
    except ValueError as exc:
        raise NotFound("not found") from exc


# --- Rows -----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Rows:
    """One deposit's rows by fund (``merged_funds``): the funds shown each on its own, in
    order, and the funds merged into "other funds" (empty: no such row)."""

    alone: tuple[FundId, ...]
    other: frozenset[FundId]


def merged_funds(givers: Mapping[FundId, set[GiverId]], k: int) -> Rows:
    """A fund given to by fewer than ``k`` givers is merged into "other funds"; while
    "other" itself comes from fewer than ``k``, the smallest fund shown alone (fewest givers,
    then its id) joins it, until it does not or it is the only row left."""
    alone = {fund for fund, who in givers.items() if people(who) >= k}
    other = set(givers) - alone

    def other_givers() -> int:
        return people(set().union(*(givers[fund] for fund in other)))

    while other and other_givers() < k and alone:
        smallest = min(alone, key=lambda fund: (people(givers[fund]), str(fund)))
        alone.remove(smallest)
        other.add(smallest)
    return Rows(alone=tuple(sorted(alone, key=str)), other=frozenset(other))


def _in_rows(line: DepositLine, fold: bool) -> bool:
    return line.fund_id is not None and (
        line.category is _C.CHARGE or (fold and line.category in CORRECTIONS)
    )


def fund_rows(
    lines: Sequence[DepositLine], k: int, *, fold_corrections: bool = False
) -> tuple[DepositFundRow, ...]:
    """The fund rows of one payout: the gross of its ``charge`` lines with a fund and, with
    ``fold_corrections``, its corrections added to their funds' rows (``merged_funds``).
    Lines with no giver count as one giver between them, never as several."""
    gross: dict[FundId, int] = defaultdict(int)
    givers: dict[FundId, set[GiverId]] = defaultdict(set)
    for line in lines:
        if _in_rows(line, fold_corrections) and line.fund_id is not None:
            gross[line.fund_id] += line.gross_cents
            givers[line.fund_id].add(line.giver_id or _UNKNOWN_GIVER)
    rows = merged_funds(givers, k)
    shown = [
        DepositFundRow(fund_id=fund, gross_cents=SignedCents(gross[fund])) for fund in rows.alone
    ]
    if rows.other:
        shown.append(
            DepositFundRow(fund_id=None, gross_cents=SignedCents(sum(gross[f] for f in rows.other)))
        )
    return tuple(shown)


def deposit_givers(lines: Sequence[DepositLine]) -> int:
    """How many distinct givers the payout's charge lines with a fund come from; lines with
    no giver count as one between them (``fund_rows``' rule)."""
    return len(
        {
            line.giver_id or _UNKNOWN_GIVER
            for line in lines
            if line.category is _C.CHARGE and line.fund_id is not None
        }
    )


# --- The plan -------------------------------------------------------------------------------


def _givers(entries: Iterable[Entry]) -> set[GiverId]:
    return {entry.giver for entry in entries}


def _parts_ok(groups: Iterable[Iterable[Entry]], k: int) -> bool:
    """Rule 1: each group, cut by cell, comes from ``k`` givers or more."""
    for group in groups:
        by_cell: dict[Cell | None, set[GiverId]] = defaultdict(set)
        for entry in group:
            by_cell[entry.cell].add(entry.giver)
        if any(people(who) < k for who in by_cell.values()):
            return False
    return True


def split_for(payout: Payout, k: int) -> Split:
    """How ``payout`` would be shown on its own (rule 1 and the corrections rule): corrections
    apart if they pass; folded into their funds if that passes; else hidden. Each fund is
    checked on its own, cut by cell: the totals show each fund, so a fund's part of a row
    that merges funds can come out by difference (the oracle found it); a deposit shown by
    fund therefore never holds a fund from fewer than ``k`` givers, and has no "other
    funds" row."""
    gifts = [e for e in payout.entries if not e.correction]
    corrections = [e for e in payout.entries if e.correction]

    def by_fund(entries: Sequence[Entry]) -> list[list[Entry]]:
        funds = sorted({e.fund for e in entries}, key=str)
        return [[e for e in entries if e.fund == fund] for fund in funds]

    if (
        corrections
        # Apart: the corrections from k givers in each cell (so from k givers in all; no
        # separate count, removal proof D5), and fund by fund, since a fund's gross row less
        # its net total is its corrections.
        and _parts_ok([*by_fund(gifts), corrections, *by_fund(corrections)], k)
    ):
        return Split.SHOWN_CORRECTIONS_APART
    if gifts and _parts_ok(by_fund(payout.entries), k):
        return Split.SHOWN
    return Split.HIDDEN


def _small(who: set[GiverId], k: int) -> bool:
    return small(who, k)


def plan_splits(
    payouts: Sequence[Payout],
    entries: Sequence[Entry],
    decided: Mapping[PayoutId, Split],
    k: int,
) -> dict[PayoutId, Split]:
    """The splits to decide now (module docstring: the rule as built), for the payouts not
    in ``decided`` that are ready; ``entries`` are every entry the ledger recorded. Pure and
    deterministic; used by ``Deposits.decide_splits`` and by the oracle test."""
    paid = {entry.key for payout in payouts for entry in payout.entries}
    unsettled = {
        (e.cell[0], e.cell[1]) for e in entries if e.cell is not None and e.key not in paid
    }
    shown_keys = {
        entry.key
        for payout in payouts
        if decided.get(payout.payout_id, Split.HIDDEN) is not Split.HIDDEN
        for entry in payout.entries
    }
    by_cell: dict[Cell, list[Entry]] = defaultdict(list)
    for entry in entries:
        if entry.cell is not None:
            by_cell[entry.cell].append(entry)
    homes = {
        entry.key: payout for payout in payouts for entry in payout.entries
    }  # each entry's payout

    def ready(payout: Payout) -> bool:
        return (
            payout.payout_id not in decided
            and payout.ready
            and all(
                e.cell is not None and (e.cell[0], e.cell[1]) not in unsettled
                for e in payout.entries
            )
        )

    def rest_ok(place: list[Entry], within: Callable[[Entry], bool], shown: set[str]) -> bool:
        """Rules 2 and 3 for one place (a cell, or a whole window: the totals' quarter and
        year figures add the months of a window together)."""
        rest = [e for e in place if e.key not in shown]
        if _small(_givers(rest), k):  # rule 2
            return False
        for fund in {e.fund for e in rest}:  # rule 3
            crossing = [
                e
                for e in rest
                if e.fund == fund
                and not all(within(o) and o.fund == fund for o in homes[e.key].entries)
            ]
            if _small(_givers(crossing), k):
                return False
        return True

    def hidden_ok(cells: set[Cell], shown: set[str]) -> bool:
        for cell in cells:

            def in_cell(o: Entry, c: Cell = cell) -> bool:
                return o.cell == c

            if not rest_ok(by_cell[cell], in_cell, shown):
                return False
        for year, seq in {(c[0], c[1]) for c in cells}:
            place = [e for c, found in by_cell.items() if c[:2] == (year, seq) for e in found]

            def in_window(o: Entry, w: tuple[int, int] = (year, seq)) -> bool:
                return o.cell is not None and o.cell[:2] == w

            if not rest_ok(place, in_window, shown):
                return False
        return True

    plan: dict[PayoutId, Split] = {}
    candidates = sorted(
        (p for p in payouts if ready(p)),
        key=lambda p: (-people(_givers(p.entries)), str(p.payout_id)),
    )
    for payout in candidates:
        split = split_for(payout, k)
        if split is not Split.HIDDEN:
            trial = shown_keys | {e.key for e in payout.entries}
            cells = {e.cell for e in payout.entries if e.cell is not None}
            if hidden_ok(cells, trial):
                shown_keys = trial
                plan[payout.payout_id] = split
                continue
        plan[payout.payout_id] = Split.HIDDEN
    return plan


# --- Reading the books for the plan ---------------------------------------------------------

_ENTRIES = (
    "select 'g:' || e.id::text, g.giver_id, g.fund_id, e.occurred_at, false, g.id::text"
    " from gift_events e join gifts g on g.id = e.gift_id where e.to_status = 'succeeded'"
    " union all"
    " select 'a:' || a.id::text, g.giver_id, g.fund_id, a.recorded_at, true, a.id::text"
    " from adjustments a join gifts g on g.id = a.gift_id"
)
_LINES = (
    "select l.payout_id, p.processor_status, l.category, l.gift_id::text, l.adjustment_id::text"
    " from payout_lines l join payouts p on p.id = l.payout_id"
    " where not exists (select 1 from deposit_splits s where s.payout_id = l.payout_id)"
    " order by l.payout_id, l.id"
)
_COUNTED = (
    "select t.payout_id, t.year, s.seq from totals_payouts t"
    " join totals_snapshots s on s.id = t.snapshot_id"
)
_PAID_IN = (
    "select l.payout_id, l.category, l.gift_id::text, l.adjustment_id::text, p.arrival_date"
    " from payout_lines l join payouts p on p.id = l.payout_id"
    " where l.gift_id is not null or l.adjustment_id is not null"
)
_DECIDED = "select payout_id, split from deposit_splits"
_DECIDE = (
    "insert into deposit_splits (tenant_id, payout_id, split, threshold, decided_at)"
    " values (%s, %s, %s, %s, %s)"
)
_SPLIT_OF = "select split, threshold from deposit_splits where payout_id = %s"
_SHOWN = (
    "select s.payout_id, s.split, s.threshold, p.arrival_date, p.amount_cents"
    " from deposit_splits s join payouts p on p.id = s.payout_id"
    " where s.split <> 'hidden' order by p.arrival_date, s.payout_id"
)
_PAYOUT = "select arrival_date, amount_cents, reconcile_status from payouts where id = %s"


def read_entries(conn: Conn, zone: str) -> tuple[list[Entry], dict[str, str]]:
    """Every ledger entry with its cell; and, for each, the gift or adjustment it is (so a
    payout line can find it: ``g:<gift>`` for a gift's success, ``a:<adjustment>``). An
    entry's cell is the totals snapshot that counted the payout holding it
    (``totals_payouts``, fix-round-2 C1), in the year and month **the payout is dated**
    (fix-round-3 item 3: a deposit's money is counted in its own month); ``None`` while no
    published snapshot counted it (not paid out, or not yet published)."""
    counted = {(PayoutId(p), int(year)): int(seq) for p, year, seq in conn.execute(_COUNTED)}
    paid_in: dict[str, tuple[PayoutId, date]] = {}
    for payout_id, category, gift_id, adjustment_id, arrival in conn.execute(_PAID_IN):
        if _C(category) is _C.CHARGE and gift_id is not None:
            paid_in[f"g:{gift_id}"] = (PayoutId(payout_id), arrival)
        elif adjustment_id is not None:
            paid_in[f"a:{adjustment_id}"] = (PayoutId(payout_id), arrival)
    del zone  # a deposit's date is a calendar date
    entries: list[Entry] = []
    owners: dict[str, str] = {}
    # R3 F5: each giver as their person's token (authz.people), so every count below is of
    # people: one card is one person; the church's own people count as nobody.
    tokens = church_tokens(conn)
    for key, giver, fund, _, correction, owner in conn.execute(_ENTRIES):
        mine = ("a:" if correction else "g:") + str(owner)
        found = paid_in.get(mine)
        seq = None if found is None else counted.get((found[0], found[1].year))
        cell = None if seq is None or found is None else (found[1].year, seq, found[1].month)
        person = token_of(tokens, GiverId(giver))
        entries.append(Entry(str(key), person, FundId(fund), cell, bool(correction)))
        # A gift succeeds once (contracts.ledger.GIFT_TRANSITIONS: nothing leaves succeeded).
        owners[mine] = str(key)
    return entries, owners


def read_payouts(conn: Conn, entries: Sequence[Entry], owners: Mapping[str, str]) -> list[Payout]:
    """Every payout not yet decided, with its entries and whether it is ready."""
    by_key = {entry.key: entry for entry in entries}
    found: dict[PayoutId, tuple[list[Entry], bool]] = {}
    for payout_id, status, category, gift_id, adjustment_id in conn.execute(_LINES):
        pid = PayoutId(payout_id)
        held, ready = found.get(pid, ([], status == "paid"))
        if _C(category) in MONEY_LINES:
            owner = f"g:{gift_id}" if _C(category) is _C.CHARGE else f"a:{adjustment_id}"
            key = owners.get(owner)
            if key is None:
                ready = False  # money the ledger does not hold as one entry
            else:
                held.append(by_key[key])
        found[pid] = (held, ready)
    return [Payout(pid, tuple(held), ready) for pid, (held, ready) in found.items()]


class Deposits:
    """``contracts.authz.DepositsApi`` (module docstring). ``reconcile`` supplies
    ``ReconcileApi.deposit_lines``."""

    def __init__(
        self, *, pool: Pool, reconcile: ReconcileApi, audit: AuditFunction, vault: KeyVault
    ) -> None:
        self._reconcile = reconcile
        self._log = CommittedLog(pool=pool, audit=audit, vault=vault)

    def decide_splits(self, conn: Conn, *, policy: ChurchPolicy, zone: str, at: datetime) -> int:
        """Decide, once, the split of every deposit now ready (``plan_splits``), in the
        church's ``tenant_tx``; returns how many were decided. Run by the totals job right
        after it publishes (a new window may settle) and by the payouts job (a new payout
        may settle one)."""
        tenant_id = church_of(conn)
        entries, owners = read_entries(conn, zone)
        payouts = read_payouts(conn, entries, owners)
        decided = {PayoutId(p): Split(s) for p, s in conn.execute(_DECIDED)}
        everyone = payouts + self._decided_payouts(conn, decided, entries, owners)
        plan = plan_splits(everyone, entries, decided, policy.small_group_threshold)
        with conn.cursor() as cursor:
            cursor.executemany(
                _DECIDE,
                [
                    (tenant_id, payout, split.value, policy.small_group_threshold, at)
                    for payout, split in sorted(plan.items(), key=lambda item: str(item[0]))
                ],
            )
        return len(plan)

    @staticmethod
    def _decided_payouts(
        conn: Conn,
        decided: Mapping[PayoutId, Split],
        entries: Sequence[Entry],
        owners: Mapping[str, str],
    ) -> list[Payout]:
        """The payouts decided before, with their entries (the plan needs the entries of
        every split shown and every hidden payout)."""
        if not decided:
            return []
        by_key = {entry.key: entry for entry in entries}
        held: dict[PayoutId, list[Entry]] = defaultdict(list)
        rows = conn.execute(
            "select l.payout_id, l.category, l.gift_id::text, l.adjustment_id::text"
            " from payout_lines l where l.payout_id = any(%s)",
            ([str(p) for p in decided],),
        )
        for payout_id, category, gift_id, adjustment_id in rows:
            if _C(category) in MONEY_LINES:
                owner = f"g:{gift_id}" if _C(category) is _C.CHARGE else f"a:{adjustment_id}"
                key = owners.get(owner)
                if key is not None:
                    held[PayoutId(payout_id)].append(by_key[key])
        return [Payout(p, tuple(held[p]), True) for p in decided]

    def _decide(
        self,
        tenant_id: TenantId,
        principal: Principal,
        action: Action,
        resource: Resource,
        policy: ChurchPolicy,
        at: datetime,
    ) -> Decision:
        decision = decide(principal, action, resource, policy)
        if decision.effect is Effect.DENY:
            self._log.refused(tenant_id, principal, action, resource, decision, at=at)
            raise_for(decision)
        return decision

    def view_deposit(
        self,
        conn: Conn,
        principal: Principal,
        payout_id: str,
        *,
        policy: ChurchPolicy,
        at: datetime,
    ) -> DepositView:
        tenant_id = church_of(conn)
        payout = _payout_id(payout_id)
        resource = Resource(kind=ResourceKind.DEPOSIT, tenant_id=tenant_id, ref=str(payout))
        self._decide(tenant_id, principal, Action.VIEW_DEPOSITS, resource, policy, at)
        self._log.write(
            tenant_id,
            actor=principal,
            action=Action.VIEW_DEPOSITS,
            subject=SubjectRef(kind="payout", id=str(payout)),
            data={"payout_id": str(payout)},
            at=at,
        )
        row = conn.execute(_PAYOUT, (payout,)).fetchone()
        if row is None:
            raise NotFound("not found")
        decided = conn.execute(_SPLIT_OF, (payout,)).fetchone()
        if decided is None or Split(decided[0]) is Split.HIDDEN:
            return DepositView(
                payout_id=str(payout),
                arrival_date=row[0],
                amount_cents=row[1],
                funds=(),
                fees_cents=None,
                corrections_cents=None,
                unexplained_cents=None,
                total_only=True,
                to_explain=row[2] == "mismatch",
            )
        lines = [
            line
            for line in self._reconcile.deposit_lines(conn, payout)
            if line.category is not _C.PAYOUT
        ]
        view = split_view(str(payout), row[0], row[1], lines, Split(decided[0]), k=int(decided[1]))
        return replace(view, to_explain=row[2] == "mismatch")

    def export_rows(self, conn: Conn, *, decision: Decision) -> list[DepositView]:
        """Every deposit whose split was decided shown, as the deposit screen shows it (fund
        rows, fees, corrections when apart), for the church export (fix-round-2 C5): never
        a deposit shown total only, so the hiding rule holds in the download too.
        ``decision`` is the export's own (``EXPORT_CHURCH_DATA`` on ``CHURCH_EXPORT``),
        already logged."""
        require_decision_for(
            decision,
            tenant_id=church_of(conn),
            actions=frozenset({Action.EXPORT_CHURCH_DATA}),
            kind=ResourceKind.CHURCH_EXPORT,
        )
        views = []
        for payout, split, threshold, arrival, amount in conn.execute(_SHOWN).fetchall():
            lines = [
                line
                for line in self._reconcile.deposit_lines(conn, PayoutId(payout))
                if line.category is not _C.PAYOUT
            ]
            views.append(
                split_view(str(payout), arrival, amount, lines, Split(split), k=int(threshold))
            )
        return views

    def deposit_lines(
        self,
        conn: Conn,
        principal: Principal,
        payout_id: str,
        *,
        policy: ChurchPolicy,
        at: datetime,
    ) -> Sequence[object]:
        tenant_id = church_of(conn)
        payout = _payout_id(payout_id)
        resource = Resource(kind=ResourceKind.DEPOSIT, tenant_id=tenant_id, ref=str(payout))
        decision = self._decide(
            tenant_id, principal, Action.VIEW_DEPOSIT_LINES, resource, policy, at
        )
        if decision.redact & _LINE_FIELDS:
            refusal = Decision(effect=Effect.DENY, deny_reason=DenyReason.NOT_PERMITTED)
            self._log.refused(
                tenant_id, principal, Action.VIEW_DEPOSIT_LINES, resource, refusal, at=at
            )
            raise_for(refusal)
        shown: list[JsonValue] = [field.value for field in sorted(_LINE_FIELDS)]
        self._log.write(
            tenant_id,
            actor=principal,
            action=Action.VIEW_DEPOSIT_LINES,
            subject=SubjectRef(kind="payout", id=str(payout)),
            data={"payout_id": str(payout), "shown_fields": shown},
            at=at,
        )
        return self._reconcile.deposit_lines(conn, payout)

    def explain_payment(
        self,
        conn: Conn,
        principal: Principal,
        payout_id: str,
        *,
        line_id: str,
        resolution: str,
        policy: ChurchPolicy,
        at: datetime,
    ) -> PayoutId:
        """``contracts.authz.DepositsApi.explain_payment`` (fix-round-3 item 4): the
        steward's alone, as the lines are; officers and the bookkeeper see only that the
        deposit has something to explain."""
        tenant_id = church_of(conn)
        payout = _payout_id(payout_id)
        action = Action.EXPLAIN_UNMATCHED_PAYMENT
        resource = Resource(kind=ResourceKind.DEPOSIT, tenant_id=tenant_id, ref=str(payout))
        decision = self._decide(tenant_id, principal, action, resource, policy, at)
        if decision.redact & _LINE_FIELDS:
            refusal = Decision(effect=Effect.DENY, deny_reason=DenyReason.NOT_PERMITTED)
            self._log.refused(tenant_id, principal, action, resource, refusal, at=at)
            raise_for(refusal)
        self._log.write(
            tenant_id,
            actor=principal,
            action=action,
            subject=SubjectRef(kind="payout", id=str(payout)),
            data={"payout_id": str(payout), "line_id": line_id, "resolution": resolution},
            at=at,
        )
        return payout


def split_view(
    payout_id: str,
    arrival: date,
    amount: int,
    lines: Sequence[DepositLine],
    split: Split,
    *,
    k: int,
) -> DepositView:
    """A shown deposit's figures (``split`` not ``HIDDEN``): fund rows (corrections folded
    in unless shown apart), fees, corrections (``None`` when folded) and what the books
    cannot explain (lines that are no giver's money). Lines an officer acknowledged (no
    giver's money either, decision 8) are counted with the corrections; with the corrections
    folded, that figure holds only them (``None`` when there are none). Pure; the oracle test
    reads it."""
    apart = split is Split.SHOWN_CORRECTIONS_APART
    fees = corrections = unexplained = 0
    acknowledged = False
    for line in lines:
        fees += line.fee_cents
        if line.category is _C.FEE:
            fees -= line.gross_cents
        elif _in_rows(line, not apart):
            continue
        elif line.category in CORRECTIONS or line.acknowledged:
            corrections += line.gross_cents
            acknowledged = acknowledged or line.acknowledged
        else:
            unexplained += line.gross_cents
    return DepositView(
        payout_id=payout_id,
        arrival_date=arrival,
        amount_cents=SignedCents(amount),
        funds=fund_rows(lines, k, fold_corrections=not apart),
        fees_cents=SignedCents(fees),
        corrections_cents=SignedCents(corrections) if apart or acknowledged else None,
        unexplained_cents=SignedCents(unexplained),
    )
