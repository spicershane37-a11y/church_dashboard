# SPDX-License-Identifier: AGPL-3.0-or-later
"""Year-end statements (PLAN 4.5; BUILD.md P11; ``contracts.email.StatementsApi``).

* One statement per giver per year: every gift with its date, amount and fund, the total,
  and the required sentence. The gifts come from ``LedgerApi.statement_lines`` (succeeded,
  by ``effective_date`` in the church's time zone, each less every refund, return and lost
  dispute whatever its date; a gift wholly taken back is left off; decision 11). A statement
  therefore counts a correction against the gift's year, while the year's totals count it
  when it was recorded: the two can differ by later corrections, and that is the rule.
* **Not before the year has settled** (decision 11, review N2): ``issue_year`` refuses while
  the year has not ended in the church's zone, or while any gift that would be dated in it is
  still pending, processing or unknown (``LedgerApi.unsettled_gifts_in_year``).
* What was sent is kept: the exact text, sealed under the church's key, with its SHA-256
  and total, in ``statements`` (one row per version; rows never change except to record,
  once, how and when the version went out).
* **Corrected versions** (review N1). Re-issuing a giver's years (``reissue_for_giver``,
  after every correction and every gift that succeeds into a year that has statements;
  ``reissue_all`` for the daily job) makes a new version whenever the content would differ
  from the latest one, **whether the latest was queued or sent**. If an earlier version has
  gone out, the new one says it is a correction and goes out as ``corrected_statement``. The
  queued email of a version that is replaced is cancelled at once (and again, under the lock,
  if delivery meets it): never sent stale.
* **One (giver, year) at a time** (review N3): making, sending and printing a statement take
  ``LockName.STATEMENT`` for that giver and year and read the versions under it.
* **Never abandoned** (review N4): a statement whose email was given up (and alerted by
  delivery) is queued again by the next ``issue_year`` or re-issue, under the key plus
  ``:t<try>``.
* **One giver never stops the others** (review N14, R2): each giver is made in a savepoint
  (``issue_year``) or a transaction of its own (``issue_year_in_turns``); a failure is
  recorded in ``stuck_items`` (``STATEMENT``, ``<giver>:<year>``) and alerted
  (``STATEMENT_UNSENT``), and the run carries on.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime

from giving.contracts.authz import (
    Action,
    Decision,
    Field,
    Resource,
    ResourceKind,
    require_decision_for,
)
from giving.contracts.email import AlertCode, OutboxStatus, Recipient, RecipientKind, TemplateKind
from giving.contracts.ledger import GiverStatus, StatementLine
from giving.contracts.stuck import StuckKind
from giving.contracts.vault import KeyVault, Sealed, SealPurpose, place
from giving.core.clock import local_date
from giving.core.errors import Conflict, InvalidInput, PermissionDenied
from giving.core.ids import GiverId, OutboxEmailId, StatementId, TenantId, parse_id
from giving.db.pool import Conn, Pool
from giving.db.stuck import stuck_items
from giving.db.tx import tenant_tx
from giving.notify import repository as repo
from giving.notify import templates as t
from giving.notify.delivery import error_code_of
from giving.notify.deps import NotifyDeps, require_send
from giving.notify.outbox import Outbox

_STATEMENT_EMAILS = (TemplateKind.YEAR_END_STATEMENT, TemplateKind.CORRECTED_STATEMENT)
_WAITING = frozenset({OutboxStatus.QUEUED, OutboxStatus.SENT})


@dataclass(frozen=True, slots=True)
class PreparedStatement:
    """The latest version of one giver's statement for one year after ``prepare``."""

    statement_id: StatementId
    version: int
    total_cents: int
    created: bool  # a new version was made just now
    corrected: bool  # it replaces a version that already went out
    sent: bool = False  # this version has gone out (by email or print)


@dataclass
class YearReport:
    year: int = 0
    created: int = 0
    unchanged: int = 0
    queued: int = 0
    total_cents: int = 0  # the sum of every giver's latest statement for the year
    statements: list[PreparedStatement] = field(default_factory=list)
    failed: list[GiverId] = field(default_factory=list)  # set aside for this run (N14)


class Statements:
    """``contracts.email.StatementsApi``."""

    def __init__(self, deps: NotifyDeps, outbox: Outbox) -> None:
        self._deps = deps
        self._outbox = outbox

    # --- One giver ----------------------------------------------------------------------

    def prepare(
        self, conn: Conn, giver_id: GiverId, year: int, *, vault: KeyVault, at: datetime
    ) -> PreparedStatement | None:
        """Make this giver's statement for ``year`` if it does not exist or its content has
        changed; otherwise return the latest version as it is. ``None`` when the giver gave
        nothing that year and was never sent a statement for it, or has been erased. Takes
        the (giver, year) lock first."""
        tenant_id = repo.current_church(conn)
        repo.lock_statement(conn, tenant_id, giver_id, year)
        if self._deps.givers.get_giver(conn, giver_id).status is GiverStatus.ERASED:
            return None
        versions = repo.statement_versions(conn, giver_id, year)
        lines = self._deps.ledger.statement_lines(conn, giver_id, year)
        waiting = repo.unconfirmed_gifts_in_year(conn, giver_id, year)
        if not lines and not versions and not waiting:
            return None
        manage = self._deps.links.manage_giving(tenant_id)
        profile = self._deps.tenancy.get_profile(conn)
        if not profile.is_complete():
            raise Conflict("the church's details must be complete before statements are made")
        rows = self._rows(conn, lines, year)
        name = self._giver_name(conn, tenant_id, giver_id, vault)
        sent_before = any(v.sent_at is not None for v in versions)
        if versions:
            latest = versions[-1]
            latest_corrected = any(v.sent_at is not None for v in versions[:-1])
            as_latest = t.statement_content(
                profile, year=year, giver_name=name, rows=rows, corrected=latest_corrected,
                waiting=waiting, manage_url=manage,
            )  # fmt: skip
            if _sha(as_latest) == latest.content_sha256:
                return PreparedStatement(
                    latest.id,
                    latest.version,
                    latest.total_cents,
                    created=False,
                    corrected=latest_corrected,
                    sent=latest.sent_at is not None,
                )
        content = t.statement_content(
            profile, year=year, giver_name=name, rows=rows, corrected=sent_before,
            waiting=waiting, manage_url=manage,
        )  # fmt: skip
        version = versions[-1].version + 1 if versions else 1
        total = sum(row.amount_cents for row in rows)
        statement_id = StatementId(uuid.uuid4())
        sealed = self._deps.seal(
            content.encode(),
            tenant_id=tenant_id,
            purpose=SealPurpose.STATEMENT_CONTENT,
            vault=vault,
            conn=conn,
            bind=place(SealPurpose.STATEMENT_CONTENT, statement_id),
        )
        repo.insert_statement(
            conn,
            statement_id=statement_id,
            tenant_id=tenant_id,
            giver_id=giver_id,
            year=year,
            version=version,
            total_cents=total,
            content_sha256=_sha(content),
            content_sealed=sealed.encode(),
            at=at,
        )
        self._cancel_older(conn, versions)
        return PreparedStatement(statement_id, version, total, created=True, corrected=sent_before)

    def _cancel_older(self, conn: Conn, versions: list[repo.StatementRecord]) -> None:
        """A replaced version's queued email is cancelled now (decision 11)."""
        keys = [
            key
            for v in versions
            for kind in _STATEMENT_EMAILS
            for key, status in repo.keys_like(conn, f"{kind.value}:{v.id}")
            if status is OutboxStatus.QUEUED
        ]
        if keys:
            repo.cancel_queued(conn, keys, error_code="statement_superseded")

    def send(
        self,
        conn: Conn,
        giver_id: GiverId,
        prepared: PreparedStatement,
        *,
        vault: KeyVault,
        at: datetime,
        send_after: datetime | None = None,
    ) -> bool:
        """Queue the email for the latest version unless it has gone out or is already
        queued. A first statement with no gifts (every gift was taken back before anything
        went out) is kept but not sent. A version whose emails were all given up is queued
        again with the next try number (review N4). True if queued."""
        if prepared.sent or not (prepared.total_cents or prepared.corrected):
            return False
        kind = _STATEMENT_EMAILS[1] if prepared.corrected else _STATEMENT_EMAILS[0]
        rows = repo.keys_like(conn, f"{kind.value}:{prepared.statement_id}")
        if any(status in _WAITING for _, status in rows):
            return False
        args = {
            "kind": kind,
            "recipient": Recipient(RecipientKind.GIVER, giver_id=giver_id),
            "params": {"statement_id": str(prepared.statement_id)},
            "vault": vault,
            "at": at,
            "send_after": send_after,
        }
        if rows:
            queued = self._outbox.queue_again(conn, tag=f"t{len(rows) + 1}", **args)  # type: ignore[arg-type]
        else:
            queued = self._outbox(conn, **args)  # type: ignore[arg-type]
        return queued is not None

    # --- A whole year -------------------------------------------------------------------

    def issue_year(
        self,
        conn: Conn,
        year: int,
        *,
        vault: KeyVault,
        at: datetime,
        send_after: datetime | None = None,
    ) -> int:
        """``StatementsApi.issue_year``: make (or correct) and queue every giver's statement
        for ``year``; returns how many emails were queued. See ``run_year``."""
        return self.run_year(conn, year, vault=vault, at=at, send_after=send_after).queued

    def run_year(
        self,
        conn: Conn,
        year: int,
        *,
        vault: KeyVault,
        at: datetime,
        send_after: datetime | None = None,
    ) -> YearReport:
        """``issue_year`` with its full report. Refused (``Conflict``) until the year has
        ended in the church's zone and settled, and while the church's details are
        incomplete. Safe to run again: unchanged statements are left alone, changed ones get
        a new version, given-up ones are queued again. Each giver in a savepoint."""
        self._check_year(conn, year, at)
        report = YearReport(year=year)
        for giver_id, status in repo.givers_with_status(conn):
            if status is not GiverStatus.ERASED:
                self._isolated(
                    conn, giver_id, year, report, vault=vault, at=at, send_after=send_after
                )
        return report

    def issue_year_in_turns(
        self,
        pool: Pool,
        tenant_id: TenantId,
        year: int,
        *,
        vault: KeyVault,
        at: datetime,
        send_after: datetime | None = None,
    ) -> YearReport:
        """``run_year`` with one transaction per giver (review N14), so no lock is held for
        the whole church's run. For the January job."""
        with tenant_tx(pool, tenant_id) as conn:
            self._check_year(conn, year, at)
            givers = [g for g, s in repo.givers_with_status(conn) if s is not GiverStatus.ERASED]
        report = YearReport(year=year)
        for giver_id in givers:
            with tenant_tx(pool, tenant_id) as conn:
                self._isolated(
                    conn, giver_id, year, report, vault=vault, at=at, send_after=send_after
                )
        return report

    def _check_year(self, conn: Conn, year: int, at: datetime) -> None:
        zone = self._deps.tenancy.get_settings(conn).time_zone
        if local_date(at, zone).year <= year:
            raise Conflict("a year's statements are made only after the year has ended")
        if not self._deps.tenancy.get_profile(conn).is_complete():
            raise Conflict("the church's details must be complete before statements are made")
        if self._deps.ledger.unsettled_gifts_in_year(conn, year=year, zone=zone):
            raise Conflict("some gifts of that year have not settled yet; statements must wait")

    def _isolated(
        self,
        conn: Conn,
        giver_id: GiverId,
        year: int,
        report: YearReport,
        *,
        vault: KeyVault,
        at: datetime,
        send_after: datetime | None,
    ) -> None:
        subject = f"{giver_id}:{year}"
        try:
            with conn.transaction():
                prepared = self.prepare(conn, giver_id, year, vault=vault, at=at)
                queued = prepared is not None and self.send(
                    conn, giver_id, prepared, vault=vault, at=at, send_after=send_after
                )
        except Exception as exc:  # noqa: BLE001 - R2: one giver never stops the others
            report.failed.append(giver_id)
            self._giver_failed(conn, giver_id, subject, error_code_of(exc), vault=vault, at=at)
            return
        stuck_items.resolve(conn, kind=StuckKind.STATEMENT, subject_id=subject, at=at)
        if prepared is None:
            return
        report.statements.append(prepared)
        report.total_cents += prepared.total_cents
        if prepared.created:
            report.created += 1
        else:
            report.unchanged += 1
        if queued:
            report.queued += 1

    def _giver_failed(
        self,
        conn: Conn,
        giver_id: GiverId,
        subject: str,
        code: str,
        *,
        vault: KeyVault,
        at: datetime,
    ) -> None:
        """Record the failure and tell the officers (R1), once a day per giver."""
        stuck_items.record_failure(
            conn, kind=StuckKind.STATEMENT, subject_id=subject, error_code=code, at=at
        )
        try:
            with conn.transaction():
                zone = self._deps.tenancy.get_settings(conn).time_zone
                self._outbox(
                    conn,
                    kind=TemplateKind.OFFICER_ALERT,
                    recipient=Recipient(RecipientKind.OFFICERS),
                    params={
                        "alert": AlertCode.STATEMENT_UNSENT.value,
                        "subject_id": str(giver_id),
                        "day": local_date(at, zone).isoformat(),
                    },
                    vault=vault,
                    at=at,
                )
        except Exception as exc:  # noqa: BLE001 - recorded, never silent
            stuck_items.record_failure(
                conn,
                kind=StuckKind.STATEMENT,
                subject_id=f"{subject}:alert",
                error_code=error_code_of(exc),
                at=at,
            )

    # --- Corrections ----------------------------------------------------------------------

    def reissue_for_giver(
        self, conn: Conn, giver_id: GiverId, *, vault: KeyVault, at: datetime
    ) -> list[int]:
        """``StatementsApi.reissue_for_giver``: re-make every year in which this giver has a
        statement, queued or sent (review N1), and queue the new version (corrected if an
        earlier one went out). Also queues again a version whose email was given up. Returns
        the years that got a new version."""
        made = []
        for year in sorted({s.year for s in repo.statements_for_giver(conn, giver_id)}):
            prepared = self.prepare(conn, giver_id, year, vault=vault, at=at)
            if prepared is None:
                continue
            self.send(conn, giver_id, prepared, vault=vault, at=at)
            if prepared.created:
                made.append(year)
        return made

    def reissue_all(self, conn: Conn, *, vault: KeyVault, at: datetime) -> list[YearReport]:
        """The daily job (contract-gaps 78, review N2): for every year that has statements,
        every giver's statement is made again if it changed (a correction, or a gift that
        succeeded into the year after it was issued, including a giver who had none) and any
        given-up email is queued again. Each giver in a savepoint; unchanged ones cost a
        read. Refuses nothing: a year is only here once ``issue_year`` passed its checks."""
        reports = []
        for year in repo.statement_years(conn):
            report = YearReport(year=year)
            for giver_id, status in repo.givers_with_status(conn):
                if status is not GiverStatus.ERASED:
                    self._isolated(
                        conn, giver_id, year, report, vault=vault, at=at, send_after=None
                    )
            reports.append(report)
        return reports

    def resend_statement(
        self, conn: Conn, statement_id: str, *, audit_seq: int, vault: KeyVault, at: datetime
    ) -> OutboxEmailId | None:
        """``StatementsApi.resend_statement``: queue ``STATEMENT_RESEND`` of the latest
        version, keyed by the steward's ``resend_statement`` entry in the record, which must
        name this statement (contract-gaps 77). Each deliberate re-send is one email."""
        asked = repo.get_statement(conn, parse_id(statement_id))
        entry = repo.audit_entry(conn, audit_seq)
        data = json.loads(entry.data)
        if entry.action != Action.RESEND_STATEMENT.value or data.get("statement_id") != str(
            asked.id
        ):
            raise PermissionDenied("a re-send needs its own entry in the record")
        tenant_id = repo.current_church(conn)
        repo.lock_statement(conn, tenant_id, asked.giver_id, asked.year)
        latest = repo.statement_versions(conn, asked.giver_id, asked.year)[-1]
        return self._outbox(
            conn,
            kind=TemplateKind.STATEMENT_RESEND,
            recipient=Recipient(RecipientKind.GIVER, giver_id=asked.giver_id),
            params={"statement_id": str(latest.id), "audit_seq": audit_seq},
            vault=vault,
            at=at,
        )

    # --- Print and download -------------------------------------------------------------

    def mark_printed(self, conn: Conn, statement_id: StatementId, *, at: datetime) -> None:
        """The church printed and posted this version (a giver without email, PLAN 4.5).
        Only the latest version, and only once; under the (giver, year) lock, so a print and
        an email never both go out (reviews N10, N13)."""
        tenant_id = repo.current_church(conn)
        asked = repo.get_statement(conn, statement_id)
        repo.lock_statement(conn, tenant_id, asked.giver_id, asked.year)
        versions = repo.statement_versions(conn, asked.giver_id, asked.year)
        if versions[-1].id != statement_id:
            raise Conflict("only the latest version of a statement is printed")
        if not repo.mark_statement_sent(
            conn, statement_id, at=at, delivery="print", outbox_id=None
        ):
            raise Conflict("this statement has already gone out")

    def open_statement(
        self,
        conn: Conn,
        statement_id: StatementId,
        *,
        decision: Decision,
        vault: KeyVault,
    ) -> str:
        """The exact text kept for a version (for the giver's download, or the steward's
        look-up). ``decision`` is ``authz.decide`` for ``VIEW_OWN_STATEMENTS`` or
        ``RESEND_STATEMENT`` on this statement (``ResourceKind.STATEMENT``, its giver, its id
        as ``ref``); the text names the giver and their amounts, so a decision for another
        statement, or one that withholds either, is refused (decision 14)."""
        tenant_id = repo.current_church(conn)
        statement = repo.get_statement(conn, statement_id)
        require_decision_for(
            decision,
            tenant_id=tenant_id,
            actions=frozenset({Action.VIEW_OWN_STATEMENTS, Action.RESEND_STATEMENT}),
            kind=ResourceKind.STATEMENT,
            owner_giver_id=statement.giver_id,
            ref=str(statement.id),
            unredacted=frozenset({Field.GIVER_NAME, Field.INDIVIDUAL_AMOUNT}),
        )
        return (
            self._deps.open_sealed(
                Sealed.decode(statement.content_sealed),
                tenant_id=tenant_id,
                purpose=SealPurpose.STATEMENT_CONTENT,
                vault=vault,
                conn=conn,
                bind=place(SealPurpose.STATEMENT_CONTENT, statement.id),
            )
        ).decode()

    # --- Pieces -------------------------------------------------------------------------

    def _rows(self, conn: Conn, lines: list[StatementLine], year: int) -> list[t.StatementRow]:
        funds = {f.id: f.name for f in self._deps.ledger.list_funds(conn, include_archived=True)}
        for line in lines:
            if line.effective_date.year != year or line.amount_cents <= 0:
                raise InvalidInput("a statement line is a gift of that year, above zero")
            if line.fund_id not in funds:
                raise InvalidInput("a statement line names an unknown fund")
        ordered = sorted(lines, key=lambda line: (line.effective_date, str(line.gift_id)))
        return [
            t.StatementRow(line.effective_date, line.amount_cents, funds[line.fund_id])
            for line in ordered
        ]

    def _giver_name(
        self, conn: Conn, tenant_id: TenantId, giver_id: GiverId, vault: KeyVault
    ) -> str:
        decision = require_send(
            self._deps,
            conn,
            Resource(
                kind=ResourceKind.GIVER_RECORD,
                tenant_id=tenant_id,
                owner_giver_id=giver_id,
                ref=str(giver_id),
            ),
        )
        return self._deps.givers.read_identity(conn, giver_id, decision=decision, vault=vault).name


def _sha(content: str) -> bytes:
    return hashlib.sha256(content.encode()).digest()
