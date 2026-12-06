# SPDX-License-Identifier: AGPL-3.0-or-later
"""Deposits for church screens: ``contracts.authz.DepositsApi`` (decision 13; review F2).

``view_deposit`` (officers and the bookkeeper, ``view_deposits``) shows one payout as totals
by fund, fees, corrections and what the books cannot explain, **never gift by gift, never a
name or a giver id**. The fund rows obey the small-group rule within the payout: a fund given
to by fewer than ``k`` (``policy.small_group_threshold``) distinct givers in this payout is
merged into "other funds" (``fund_id`` ``None``); if "other funds" itself comes from fewer
than ``k`` givers, the smallest shown fund is merged into it too, until it does not or it is
the only row left. The rows split the payout's gifts with no overlap, so a sum or difference
of rows is a union of rows, each from at least ``k`` givers.

``deposit_lines`` (the steward, ``view_deposit_lines``: reason and fresh code) returns P08's
lines as they are, with each line's fund and giver. Both reads write their audit entry in
their own committed transaction **before** anything is read (decision 15).

How the lines add up (``DepositLine``; the payout's own ``payout`` line is left out):

* ``charge`` lines with a fund: the fund rows (gross);
* ``refund``, ``refund_failure``, ``dispute``, ``dispute_reversal``, ``return``, and any other
  line an officer has acknowledged (decision 8): ``corrections_cents`` (gross);
* every line's ``fee_cents``, and the gross of ``fee`` lines with its sign turned:
  ``fees_cents`` (so the payout is ``funds + corrections - fees + unexplained``);
* anything else not acknowledged (reserves, the processor's adjustments, re-sent payouts,
  charges the books do not know): ``unexplained_cents``.

**A payout whose gifts come from fewer than ``k`` givers in all** (one gift, two givers
with ``k`` = 3, or no gift at all) is shown **total only** (``DepositView.total_only``): its
arrival date and its amount, which the church's bank statement shows the bookkeeper anyway,
and nothing else. Its fund rows are not shown (merging leaves a single row, the one gift's
gross), nor its fees, corrections or unexplained amount (with the amount, any of them gives
the gross of the gift or of one correction). ``deposit_givers`` counts the givers of the
payout's charge lines that have a fund; lines with no giver count as one between them, never
as several, so the count is never higher than the truth. Join note item 5 records what an
officer can still infer from such a deposit.

Sums and differences: the fund rows of one payout split its gifts with no overlap, each from
at least ``k`` givers; a gift is in exactly one payout, so rows of different payouts never
overlap either, and a total-only payout adds only its bank amount. What this does **not**
cover: comparing deposit rows with the totals screen is not part of the totals proof
(deposits count gross by payout; totals count net by the date recorded); see the join note
for the inference that remains (the fund of a lone gift, by difference with a month's total).
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Final

from giving.authz.decide import decide
from giving.authz.guard import raise_for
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
_UNKNOWN_GIVER: Final = GiverId(uuid.UUID(int=0))
_LINE_FIELDS: Final = frozenset({Field.INDIVIDUAL_AMOUNT, Field.GIVER_ID})
_PAYOUT = "select arrival_date, amount_cents from payouts where id = %s"


def _payout_id(text: str) -> PayoutId:
    try:
        return PayoutId(uuid.UUID(text))
    except ValueError as exc:
        raise NotFound("not found") from exc


def fund_rows(lines: Sequence[DepositLine], k: int) -> tuple[DepositFundRow, ...]:
    """The fund rows of one payout's ``charge`` lines, small funds merged (module notes).
    Lines with no giver count as one giver between them, never as several."""
    gross: dict[FundId, int] = {}
    givers: dict[FundId, set[GiverId]] = {}
    for line in lines:
        if line.category is _C.CHARGE and line.fund_id is not None:
            gross[line.fund_id] = gross.get(line.fund_id, 0) + line.gross_cents
            givers.setdefault(line.fund_id, set()).add(line.giver_id or _UNKNOWN_GIVER)
    shown = {fund for fund in gross if len(givers[fund]) >= k}
    other = set(gross) - shown

    def other_givers() -> int:
        return len(set().union(*(givers[fund] for fund in other)))

    while other and other_givers() < k and shown:
        smallest = min(shown, key=lambda fund: (len(givers[fund]), gross[fund], str(fund)))
        shown.remove(smallest)
        other.add(smallest)
    rows = [
        DepositFundRow(fund_id=fund, gross_cents=SignedCents(gross[fund]))
        for fund in sorted(shown, key=str)
    ]
    if other:
        rows.append(
            DepositFundRow(fund_id=None, gross_cents=SignedCents(sum(gross[f] for f in other)))
        )
    return tuple(rows)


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


class Deposits:
    """``contracts.authz.DepositsApi`` (module docstring). ``reconcile`` supplies
    ``ReconcileApi.deposit_lines``."""

    def __init__(
        self, *, pool: Pool, reconcile: ReconcileApi, audit: AuditFunction, vault: KeyVault
    ) -> None:
        self._reconcile = reconcile
        self._log = CommittedLog(pool=pool, audit=audit, vault=vault)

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
        lines = [
            line
            for line in self._reconcile.deposit_lines(conn, payout)
            if line.category is not _C.PAYOUT
        ]
        if deposit_givers(lines) < policy.small_group_threshold:
            return DepositView(
                payout_id=str(payout),
                arrival_date=row[0],
                amount_cents=row[1],
                funds=(),
                fees_cents=None,
                corrections_cents=None,
                unexplained_cents=None,
                total_only=True,
            )
        fees = corrections = unexplained = 0
        for line in lines:
            fees += line.fee_cents
            if line.category is _C.CHARGE and line.fund_id is not None:
                continue
            if line.category is _C.FEE:
                fees -= line.gross_cents
            elif line.category in CORRECTIONS or line.acknowledged:
                corrections += line.gross_cents
            else:
                unexplained += line.gross_cents
        return DepositView(
            payout_id=str(payout),
            arrival_date=row[0],
            amount_cents=row[1],
            funds=fund_rows(lines, policy.small_group_threshold),
            fees_cents=SignedCents(fees),
            corrections_cents=SignedCents(corrections),
            unexplained_cents=SignedCents(unexplained),
        )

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
