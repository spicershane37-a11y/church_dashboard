# SPDX-License-Identifier: AGPL-3.0-or-later
"""Year-end statements (PLAN 4.5; BUILD.md P11).

* One statement per giver per year: every gift with its date, amount and fund, the total,
  and the required sentence. The gifts come from ``LedgerApi.statement_lines`` (succeeded,
  by ``effective_date`` in the church's time zone, after refunds and returns; a gift wholly
  refunded or returned is left off).
* What was sent is kept: the exact text, sealed under the church's key, with its SHA-256
  and total, in ``statements`` (one row per version; rows never change except to record,
  once, how and when the version went out).
* **Corrected versions.** Running a year again makes a new version only when the content
  would differ from the latest one. If an earlier version has gone out, the new one says it
  is a correction and goes out as ``corrected_statement``. A version that was replaced
  before it went out is never sent (its email is cancelled at sending time).
* Nothing is sent twice: the outbox key is the statement's id.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime

from giving.contracts.authz import Decision, Field, Resource, ResourceKind
from giving.contracts.email import Recipient, RecipientKind, TemplateKind
from giving.contracts.ledger import GiverStatus, StatementLine
from giving.contracts.vault import KeyVault, Sealed, SealPurpose
from giving.core.clock import local_date
from giving.core.errors import Conflict, InvalidInput, PermissionDenied
from giving.core.ids import GiverId, StatementId, TenantId
from giving.db.pool import Conn
from giving.notify import repository as repo
from giving.notify import templates as t
from giving.notify.deps import NotifyDeps, require_send
from giving.notify.outbox import Outbox


@dataclass(frozen=True, slots=True)
class PreparedStatement:
    """The latest version of one giver's statement for one year after ``prepare``."""

    statement_id: StatementId
    version: int
    total_cents: int
    created: bool  # a new version was made just now
    corrected: bool  # it replaces a version that already went out


@dataclass
class YearReport:
    created: int = 0
    unchanged: int = 0
    queued: int = 0
    total_cents: int = 0  # the sum of every giver's latest statement for the year
    statements: list[PreparedStatement] = field(default_factory=list)


# FIX-PHASE(notify): StatementsApi: issue_year(conn, year, *, vault, at), reissue_for_giver,
#   resend_statement (decision 11).
class Statements:
    def __init__(self, deps: NotifyDeps, outbox: Outbox) -> None:
        self._deps = deps
        self._outbox = outbox

    # --- One giver ----------------------------------------------------------------------

    def prepare(
        self, conn: Conn, giver_id: GiverId, year: int, *, vault: KeyVault, at: datetime
    ) -> PreparedStatement | None:
        """Make this giver's statement for ``year`` if it does not exist or its content has
        changed; otherwise return the latest version as it is. ``None`` when the giver gave
        nothing that year and was never sent a statement for it, or has been erased."""
        if self._deps.givers.get_giver(conn, giver_id).status is GiverStatus.ERASED:
            return None
        versions = repo.statement_versions(conn, giver_id, year)
        lines = self._deps.ledger.statement_lines(conn, giver_id, year)
        if not lines and not versions:
            return None
        profile = self._deps.tenancy.get_profile(conn)
        if not profile.is_complete():
            raise Conflict("the church's details must be complete before statements are made")
        tenant_id = repo.current_church(conn)
        rows = self._rows(conn, lines, year)
        name = self._giver_name(conn, tenant_id, giver_id, vault)
        sent_before = any(v.sent_at is not None for v in versions)
        if versions:
            latest = versions[-1]
            latest_corrected = any(v.sent_at is not None for v in versions[:-1])
            as_latest = t.statement_content(
                profile, year=year, giver_name=name, rows=rows, corrected=latest_corrected
            )
            if _sha(as_latest) == latest.content_sha256:
                return PreparedStatement(
                    latest.id,
                    latest.version,
                    latest.total_cents,
                    created=False,
                    corrected=latest_corrected,
                )
        content = t.statement_content(
            profile, year=year, giver_name=name, rows=rows, corrected=sent_before
        )
        version = versions[-1].version + 1 if versions else 1
        total = sum(row.amount_cents for row in rows)
        sealed = self._deps.seal(
            content.encode(),
            tenant_id=tenant_id,
            purpose=SealPurpose.STATEMENT_CONTENT,
            vault=vault,
            conn=conn,
        )
        statement_id = repo.insert_statement(
            conn,
            tenant_id=tenant_id,
            giver_id=giver_id,
            year=year,
            version=version,
            total_cents=total,
            content_sha256=_sha(content),
            content_sealed=sealed.encode(),
            at=at,
        )
        return PreparedStatement(statement_id, version, total, created=True, corrected=sent_before)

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
        """Queue the email for a version just made. A first statement with no gifts (every
        gift was refunded before anything went out) is kept but not sent. True if queued."""
        if not prepared.created or not (prepared.total_cents or prepared.corrected):
            return False
        kind = (
            TemplateKind.CORRECTED_STATEMENT
            if prepared.corrected
            else TemplateKind.YEAR_END_STATEMENT
        )
        queued = self._outbox(
            conn,
            kind=kind,
            recipient=Recipient(RecipientKind.GIVER, giver_id=giver_id),
            params={"statement_id": str(prepared.statement_id)},
            vault=vault,
            at=at,
            send_after=send_after,
        )
        return queued is not None

    # --- A whole year, and corrections --------------------------------------------------

    def issue_year(
        self,
        conn: Conn,
        year: int,
        *,
        vault: KeyVault,
        at: datetime,
        send_after: datetime | None = None,
    ) -> YearReport:
        """Make (or correct) and queue every giver's statement for ``year``. Refused until
        the year has ended in the church's time zone. Safe to run again: unchanged
        statements are left alone, changed ones get a corrected version."""
        zone = self._deps.tenancy.get_settings(conn).time_zone
        if local_date(at, zone).year <= year:
            raise Conflict("a year's statements are made only after the year has ended")
        report = YearReport()
        for giver_id, status in repo.givers_with_status(conn):
            if status is GiverStatus.ERASED:
                continue
            prepared = self.prepare(conn, giver_id, year, vault=vault, at=at)
            if prepared is None:
                continue
            report.statements.append(prepared)
            report.total_cents += prepared.total_cents
            if prepared.created:
                report.created += 1
            else:
                report.unchanged += 1
            if self.send(conn, giver_id, prepared, vault=vault, at=at, send_after=send_after):
                report.queued += 1
        return report

    def correct_for_giver(
        self, conn: Conn, giver_id: GiverId, *, vault: KeyVault, at: datetime
    ) -> list[PreparedStatement]:
        """After a refund, return or other correction to one giver's gifts: re-make each year
        whose statement already went out, and queue a corrected one where it changed. The
        integrator calls this when an adjustment is recorded (hand-back)."""
        sent_years = sorted(
            {s.year for s in repo.statements_for_giver(conn, giver_id) if s.sent_at is not None}
        )
        made = []
        for year in sent_years:
            prepared = self.prepare(conn, giver_id, year, vault=vault, at=at)
            if prepared is not None and prepared.created:
                self.send(conn, giver_id, prepared, vault=vault, at=at)
                made.append(prepared)
        return made

    # --- Print and download -------------------------------------------------------------

    def mark_printed(self, conn: Conn, statement_id: StatementId, *, at: datetime) -> None:
        """The church printed and posted this version (a giver without email, PLAN 4.5).
        Only the latest version, and only once."""
        statement = repo.get_statement(conn, statement_id)
        latest = repo.statement_versions(conn, statement.giver_id, statement.year)[-1]
        if latest.id != statement_id:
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
        ``RESEND_STATEMENT`` on this statement; the text names the giver and their amounts,
        so a decision that withholds either is refused."""
        if not decision.allowed or decision.redact & {
            Field.GIVER_NAME,
            Field.INDIVIDUAL_AMOUNT,
        }:
            raise PermissionDenied("not allowed to open this statement")
        statement = repo.get_statement(conn, statement_id)
        return (
            self._deps.open_sealed(
                Sealed.decode(statement.content_sealed),
                tenant_id=repo.current_church(conn),
                purpose=SealPurpose.STATEMENT_CONTENT,
                vault=vault,
                conn=conn,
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
