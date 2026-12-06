# SPDX-License-Identifier: AGPL-3.0-or-later
"""The continuous self-check (ENGINEERING-STANDARDS M7): the ledger against itself and
against the processor.

Each check returns ``Finding`` values: a code and the id of what is wrong, never a name, an
email or an amount tied to a person. ``service.Reconciler.run_self_check`` runs them all in
one church transaction and alerts the officers if any real finding is made.

**The ledger against itself** (SQL over the church's own rows; most repeat a rule the
database already enforces, so that a row changed behind the program's back is still found):

* ``adjustments_exceed_gift``: the corrections of a gift add up to more than its total, or
  to more than was ever taken back (a reversal larger than what it reverses). The
  database checks each adjustment alone; the sum is checked only here, because the
  processor reports overlapping corrections in either order (review H3, L11). A gift whose
  latest correction is younger than ``ADJUSTMENT_SETTLE`` is left until the rest arrive.
* ``reversal_exceeds_original``: a refund reversal or dispute reversal larger than the
  refund or dispute of the same processor id, settled as above.
* ``adjustment_on_unsucceeded_gift``: a correction of a gift that never succeeded.
* ``gift_status_not_latest_event``, ``gift_events_broken``: a gift whose status is not its
  latest event, or whose events skip a number or do not follow one another.
* ``gift_disagrees_with_attempt``: a succeeded gift with no succeeded attempt, or a gift that
  did not succeed although one of its attempts took the money (integration-seams 6.2: a
  payment that needed the giver and later succeeded once left its attempt behind).
* ``matched_payout_does_not_add_up``: a payout marked matched whose lines no longer add up.
* ``counted_twice``: a gift or adjustment that explains more than one payout line.
* ``line_link_wrong``: a charge line linked to a gift of another payment or another total,
  or a correction line linked to an adjustment of another amount.

**What is still waiting for a person** (R1: counted every day until resolved):

* ``event_failed``: a processor event P07 could not apply (``provider_events.outcome =
  'failed'``).
* ``item_set_aside``: a ``stuck_items`` row set aside after its tries, of any package, and
  every attempt held because its failed payment could not be shown canceled
  (``StuckKind.HELD_ATTEMPT``, set aside at once, migration 0005). A held item whose attempt
  has since become final (the processor canceled the payment, or it took the money and the
  gift was recorded) is resolved first by ``release_held``, so it is counted every day until
  then and never after.
* ``payout_reopened``: a signed month's payout whose status changed and that no officer has
  acknowledged yet (decision 8).
* ``payout_mismatch`` (quiet: alerted once when its verdict changed, review F7): a payout
  still mismatched.
* ``account_not_confirmed``: a processor account marked active (or disabled after being
  active) that no confirmed change made active: its activation MAC is missing or does not
  check (``providers.activation``; CONFIRM N3). The provider factory refuses to open its key,
  so nothing is charged on it; the officers and the contact address are told
  (``ACCOUNT_NOT_CONFIRMED``) every day until it is put right.

**The ledger against the processor** (``service``): every gift that succeeded in the last
``LOOKBACK`` is still a succeeded payment of the same amount at the processor, and a
returned bank debit has its ``return`` adjustment; every payout the processor made in that
time is recorded, with the same amount and date.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Final

from giving.contracts.stuck import StuckItem, StuckItemsApi, StuckKind
from giving.db.pool import Conn

ADJUSTMENT_SETTLE: Final = timedelta(hours=24)
"""How long after a gift's latest correction its corrections are expected to be complete."""

LOOKBACK: Final = timedelta(days=35)
"""How far back the self-check compares gifts and payouts with the processor."""

PAYOUT_SETTLE: Final = timedelta(hours=24)
"""A processor payout younger than this may not have been pulled yet."""


class FindingCode(StrEnum):
    ADJUSTMENTS_EXCEED_GIFT = "adjustments_exceed_gift"
    REVERSAL_EXCEEDS_ORIGINAL = "reversal_exceeds_original"
    ADJUSTMENT_ON_UNSUCCEEDED_GIFT = "adjustment_on_unsucceeded_gift"
    GIFT_STATUS_NOT_LATEST_EVENT = "gift_status_not_latest_event"
    GIFT_EVENTS_BROKEN = "gift_events_broken"
    GIFT_DISAGREES_WITH_ATTEMPT = "gift_disagrees_with_attempt"
    MATCHED_PAYOUT_DOES_NOT_ADD_UP = "matched_payout_does_not_add_up"
    COUNTED_TWICE = "counted_twice"
    LINE_LINK_WRONG = "line_link_wrong"
    PROCESSOR_DISAGREES = "processor_disagrees"  # a succeeded gift is not so at the processor
    RETURN_NOT_RECORDED = "return_not_recorded"
    PAYOUT_NOT_RECORDED = "payout_not_recorded"
    PAYOUT_DIFFERS = "payout_differs"
    PROCESSOR_UNREACHABLE = "processor_unreachable"  # could not compare; no alert on its own
    EVENT_FAILED = "event_failed"  # R1
    ITEM_SET_ASIDE = "item_set_aside"  # R1, R2
    PAYOUT_REOPENED = "payout_reopened"  # decision 8
    PAYOUT_MISMATCH = "payout_mismatch"  # waiting for a person; alerted when it changed
    # CONFIRM N3 b: an account in use (or once in use) with no activation MAC that checks:
    # no confirmed change made it active. Its key is never opened; everyone is told.
    ACCOUNT_NOT_CONFIRMED = "account_not_confirmed"


QUIET: Final = frozenset({FindingCode.PROCESSOR_UNREACHABLE, FindingCode.PAYOUT_MISMATCH})
"""Findings that make the check fail but do not, alone, alert the officers: an outage is
not a discrepancy, and the next run compares again; a mismatched payout was alerted when its
verdict changed (review F7) and stays on the officers' page."""


@dataclass(frozen=True, slots=True, order=True)
class Finding:
    code: FindingCode
    subject_id: str  # our id (or the processor's id for a payout we never recorded)


@dataclass(frozen=True, slots=True)
class SelfCheckReport:
    findings: tuple[Finding, ...]

    @property
    def ok(self) -> bool:
        return not self.findings

    @property
    def alarming(self) -> bool:
        return any(f.code not in QUIET for f in self.findings)


def _found(
    conn: Conn, code: FindingCode, sql: str, params: tuple[object, ...] = ()
) -> list[Finding]:
    return [Finding(code, str(row[0])) for row in conn.execute(sql, params).fetchall()]


def ledger_findings(conn: Conn, *, now: datetime) -> list[Finding]:
    """Every check of the ledger against itself, for the church of ``conn``."""
    settled = now - ADJUSTMENT_SETTLE
    found: list[Finding] = []
    found += _found(
        conn,
        FindingCode.ADJUSTMENTS_EXCEED_GIFT,
        "select g.id from gifts g join adjustments a on a.gift_id = g.id"
        " group by g.id, g.total_cents"
        " having max(a.recorded_at) <= %s"
        " and (sum(a.amount_cents) < -g.total_cents or sum(a.amount_cents) > 0)"
        " order by g.id",
        (settled,),
    )
    found += _found(
        conn,
        FindingCode.REVERSAL_EXCEEDS_ORIGINAL,
        "select min(a.gift_id::text) from adjustments a"
        " group by a.processor_ref,"
        "   case when a.kind in ('refund', 'refund_reversal') then 'refund'"
        "        when a.kind in ('dispute', 'dispute_reversal') then 'dispute'"
        "        else a.kind end"
        " having max(a.recorded_at) <= %s and sum(a.amount_cents) > 0"
        " order by 1",
        (settled,),
    )
    found += _found(
        conn,
        FindingCode.ADJUSTMENT_ON_UNSUCCEEDED_GIFT,
        "select a.id from adjustments a join gifts g on g.id = a.gift_id"
        " where g.status <> 'succeeded' order by a.id",
    )
    found += _found(
        conn,
        FindingCode.GIFT_STATUS_NOT_LATEST_EVENT,
        "select g.id from gifts g"
        " left join lateral (select e.to_status from gift_events e where e.gift_id = g.id"
        "   order by e.seq desc limit 1) last on true"
        " where last.to_status is distinct from g.status order by g.id",
    )
    found += _found(
        conn,
        FindingCode.GIFT_EVENTS_BROKEN,
        "select distinct gift_id from ("
        "  select e.gift_id, e.seq, e.from_status,"
        "    lag(e.to_status) over w as previous_to,"
        "    row_number() over w as expected_seq"
        "  from gift_events e window w as (partition by e.gift_id order by e.seq)"
        ") s where s.seq <> s.expected_seq"
        "   or s.from_status is distinct from s.previous_to order by gift_id",
    )
    found += _found(
        conn,
        FindingCode.GIFT_DISAGREES_WITH_ATTEMPT,
        "select g.id from gifts g"
        " where (g.status = 'succeeded') <> exists (select 1 from gift_attempts a"
        "   where a.gift_id = g.id and a.status = 'succeeded') order by g.id",
    )
    found += _found(
        conn,
        FindingCode.MATCHED_PAYOUT_DOES_NOT_ADD_UP,
        "select p.id from payouts p left join payout_lines l"
        "   on l.payout_id = p.id and l.category <> 'payout'"
        " where p.reconcile_status = 'matched'"
        " group by p.id, p.amount_cents"
        " having coalesce(sum(l.net_cents), 0) <> p.amount_cents order by p.id",
    )
    found += _found(
        conn,
        FindingCode.COUNTED_TWICE,
        "select coalesce(gift_id, adjustment_id) from payout_lines"
        " where gift_id is not null or adjustment_id is not null"
        " group by coalesce(gift_id, adjustment_id) having count(*) > 1 order by 1",
    )
    found += _found(
        conn,
        FindingCode.LINE_LINK_WRONG,
        "select l.id from payout_lines l"
        " left join gifts g on g.id = l.gift_id"
        " left join adjustments a on a.id = l.adjustment_id"
        " where (l.gift_id is not null and (l.category <> 'charge'"
        "          or g.payment_ref is distinct from l.payment_ref"
        "          or g.total_cents <> l.gross_cents))"
        "    or (l.adjustment_id is not null and a.amount_cents <> l.gross_cents)"
        " order by l.id",
    )
    return found


_HELD_NOW_FINAL: Final = (
    "select s.subject_id from stuck_items s where s.kind = %s and s.status <> 'resolved'"
    " and not exists (select 1 from gift_attempts a where a.id::text = s.subject_id"
    "   and a.status in ('requires_action', 'processing'))"
    " order by s.subject_id"
)


def release_held(conn: Conn, stuck: StuckItemsApi, *, now: datetime) -> list[str]:
    """Resolve every held attempt (``StuckKind.HELD_ATTEMPT``) whose attempt is final now;
    returns their ids. Run before ``standing_findings`` reads the items set aside."""
    released = [
        str(row[0])
        for row in conn.execute(_HELD_NOW_FINAL, (StuckKind.HELD_ATTEMPT.value,)).fetchall()
    ]
    for subject in released:
        stuck.resolve(conn, kind=StuckKind.HELD_ATTEMPT, subject_id=subject, at=now)
    return released


def standing_findings(conn: Conn, *, set_aside: list[StuckItem]) -> list[Finding]:
    """What is still waiting for a person (module docstring; R1)."""
    found = _found(
        conn,
        FindingCode.EVENT_FAILED,
        "select id from provider_events where outcome = 'failed' order by id",
    )
    found += [
        Finding(FindingCode.ITEM_SET_ASIDE, f"{i.kind.value}:{i.subject_id}") for i in set_aside
    ]
    found += _found(
        conn,
        FindingCode.PAYOUT_REOPENED,
        "select id from payout_status_changes where ack_code is null order by id",
    )
    found += _found(
        conn,
        FindingCode.PAYOUT_MISMATCH,
        "select id from payouts where reconcile_status = 'mismatch' order by id",
    )
    return found
