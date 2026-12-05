# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sending what the outbox holds (decision D21: in this build, to the console only).

One email per transaction: the worker locks the next due row (``for update skip locked``,
so two workers never take the same one), opens its sealed address and parameters, renders
the template from the **current** rows, hands the email to the ``EmailSender`` and records
the result in the same transaction. A row is sent at most once: once it is ``sent``,
``failed`` or ``cancelled`` it is never picked again, and its key stops a second row.

What can still happen (and is written in the hand-back): if the sender succeeds and the
commit then fails, the row stays ``queued`` and is sent again. The console sender makes
that harmless here; a real mail sender must pass the row id as the message id.

A sign-in link's token is wiped from ``params_sealed`` (replaced by a sealed ``{}``) as soon
as the email is sent, given up or cancelled, and a link older than its lifetime is never
sent. A statement email marks its statement as sent, with this outbox row.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Final, TextIO, cast

from giving.contracts.auth import LOGIN_LINK_LIFETIME
from giving.contracts.email import (
    AlertCode,
    EmailSender,
    OutboxStatus,
    OutgoingEmail,
    TemplateKind,
)
from giving.contracts.ledger import GiftStatus
from giving.contracts.provider import FailureCode
from giving.contracts.settings import ChurchProfile
from giving.contracts.states import SubjectKind
from giving.contracts.vault import KeyVault, Sealed, SealPurpose
from giving.core.clock import Clock
from giving.core.errors import GivingError
from giving.core.ids import (
    AuthorizationId,
    FundId,
    GiftId,
    PaymentMethodId,
    TenantId,
    parse_id,
)
from giving.db.pool import Conn, Pool
from giving.db.tx import tenant_tx
from giving.notify import repository as repo
from giving.notify import templates as t
from giving.notify.deps import NotifyDeps
from giving.notify.outbox import SIGN_IN_KINDS

T = TemplateKind

MAX_TRIES: Final = 5
"""A sender that fails this many times gives the email up (``failed``, ``send_failed``)."""
RETRY_AFTER: Final = timedelta(minutes=5)  # doubled after each failure
WAIT_FOR_PROFILE: Final = timedelta(hours=1)


class ConsoleSender:
    """The only sender in this build (D21): writes each email to a text stream given at
    start-up (a developer's terminal). Nothing leaves the machine. The address is shown
    masked; the stream must never be the program's log (the body can hold a name, an
    amount or a sign-in link)."""

    def __init__(self, stream: TextIO) -> None:
        self._stream = stream

    def send(self, msg: OutgoingEmail) -> None:
        self._stream.write(
            f"----- outbox email {msg.outbox_id} ({msg.kind.value}, {msg.template_version})"
            f" -----\nTo: {mask_address(msg.to_address)}\nSubject: {msg.subject}\n\n"
            f"{msg.text_body}----- end of email -----\n"
        )
        self._stream.flush()


def mask_address(address: str) -> str:
    """``giver001@example.test`` -> ``g***@example.test``."""
    local, _, domain = address.partition("@")
    return f"{local[:1]}***@{domain}"


@dataclass
class DeliveryReport:
    sent: int = 0
    failed: int = 0
    cancelled: int = 0
    waiting: int = 0  # put back to try later (a sender failure or an incomplete profile)
    codes: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class _Ready:
    subject: str
    text: str
    statement: repo.StatementRecord | None = None


class Delivery:
    """Sends due outbox emails for one church at a time."""

    def __init__(
        self, deps: NotifyDeps, sender: EmailSender, *, clock: Clock, vault: KeyVault
    ) -> None:
        self._deps = deps
        self._sender = sender
        self._clock = clock
        self._vault = vault

    def deliver_due(self, pool: Pool, tenant_id: TenantId, *, limit: int = 100) -> DeliveryReport:
        """Send up to ``limit`` due emails of this church, each in its own transaction."""
        report = DeliveryReport()
        for _ in range(limit):
            with tenant_tx(pool, tenant_id) as conn:
                if not self.deliver_one(conn, report):
                    break
        return report

    def deliver_one(self, conn: Conn, report: DeliveryReport) -> bool:
        """Take the next due email in this ``tenant_tx`` and settle it. False if none."""
        row = repo.claim_next_due(conn, now=self._clock.now())
        if row is None:
            return False
        tenant_id = repo.current_church(conn)
        now = self._clock.now()
        try:
            address = self._open(
                conn, tenant_id, row.recipient_sealed, SealPurpose.OUTBOX_RECIPIENT
            )
            params = json.loads(
                self._open(conn, tenant_id, row.params_sealed, SealPurpose.OUTBOX_PARAMS)
            )
            ready = self._render(conn, tenant_id, row, params, now)
            msg = OutgoingEmail(
                outbox_id=row.id,
                tenant_id=tenant_id,
                kind=row.kind,
                template_version=row.template_version,
                dedupe_key=row.dedupe_key,
                to_address=address,
                subject=ready.subject,
                text_body=ready.text,
            )
        except t.RenderProblem as problem:
            self._problem(conn, tenant_id, row, problem, now, report)
            return True
        except GivingError:
            self._problem(
                conn, tenant_id, row, t.RenderProblem("render_error", final=True), now, report
            )
            return True
        try:
            self._sender.send(msg)
        except (GivingError, OSError):
            self._send_failed(conn, tenant_id, row, now, report)
            return True
        self._finish(conn, tenant_id, row, OutboxStatus.SENT, row.tries + 1, None, now)
        if ready.statement is not None:
            repo.mark_statement_sent(
                conn, ready.statement.id, at=now, delivery="email", outbox_id=row.id
            )
        report.sent += 1
        return True

    # --- Settling a row -----------------------------------------------------------------

    def _finish(
        self,
        conn: Conn,
        tenant_id: TenantId,
        row: repo.OutboxRow,
        status: OutboxStatus,
        tries: int,
        code: str | None,
        now: datetime,
    ) -> None:
        wiped = None
        if row.kind in SIGN_IN_KINDS:
            wiped = self._deps.seal(
                b"{}",
                tenant_id=tenant_id,
                purpose=SealPurpose.OUTBOX_PARAMS,
                vault=self._vault,
                conn=conn,
            ).encode()
        repo.finish_outbox(
            conn,
            row.id,
            status=status,
            tries=tries,
            error_code=code,
            sent_at=now if status is OutboxStatus.SENT else None,
            params_sealed=wiped,
        )

    def _problem(
        self,
        conn: Conn,
        tenant_id: TenantId,
        row: repo.OutboxRow,
        problem: t.RenderProblem,
        now: datetime,
        report: DeliveryReport,
    ) -> None:
        report.codes.append(problem.code)
        if not problem.final:
            repo.postpone_outbox(
                conn,
                row.id,
                tries=row.tries,
                error_code=problem.code,
                send_after=now + WAIT_FOR_PROFILE,
            )
            report.waiting += 1
            return
        status = OutboxStatus.CANCELLED if problem.cancel else OutboxStatus.FAILED
        self._finish(conn, tenant_id, row, status, row.tries, problem.code, now)
        if problem.cancel:
            report.cancelled += 1
        else:
            report.failed += 1

    def _send_failed(
        self,
        conn: Conn,
        tenant_id: TenantId,
        row: repo.OutboxRow,
        now: datetime,
        report: DeliveryReport,
    ) -> None:
        tries = row.tries + 1
        report.codes.append("send_failed")
        if tries >= MAX_TRIES:
            self._finish(conn, tenant_id, row, OutboxStatus.FAILED, tries, "send_failed", now)
            report.failed += 1
            return
        repo.postpone_outbox(
            conn,
            row.id,
            tries=tries,
            error_code="send_failed",
            send_after=now + RETRY_AFTER * (2 ** (tries - 1)),
        )
        report.waiting += 1

    # --- Rendering from the current rows ------------------------------------------------

    def _open(self, conn: Conn, tenant_id: TenantId, sealed: bytes, purpose: SealPurpose) -> str:
        return self._deps.open_sealed(
            Sealed.decode(sealed),
            tenant_id=tenant_id,
            purpose=purpose,
            vault=self._vault,
            conn=conn,
        ).decode()

    def _fund_name(self, conn: Conn, fund_id: FundId) -> str:
        for fund in self._deps.ledger.list_funds(conn, include_archived=True):
            if fund.id == fund_id:
                return fund.name
        raise t.RenderProblem("fund_missing", final=True)

    def _render(
        self,
        conn: Conn,
        tenant_id: TenantId,
        row: repo.OutboxRow,
        params: Mapping[str, object],
        now: datetime,
    ) -> _Ready:
        if row.template_version != t.TEMPLATE_VERSIONS[row.kind]:
            raise t.RenderProblem("unknown_template_version", final=True)
        profile = self._deps.tenancy.get_profile(conn)
        kind = row.kind
        links = self._deps.links
        if kind in {T.GIFT_RECEIPT, T.GIFT_FAILED}:
            return self._gift(conn, profile, kind, params, tenant_id)
        if kind in {T.SCHEDULE_CONFIRMATION, T.SCHEDULE_CHANGED, T.SCHEDULE_CANCELLED}:
            return self._schedule(conn, profile, kind, params, tenant_id)
        if kind is T.PAYMENT_METHOD_BLOCKED:
            method = self._deps.givers.get_payment_method(
                conn, PaymentMethodId(parse_id(str(params["payment_method_id"])))
            )
            view = t.MethodView(kind=method.kind, card_brand=method.card_brand, last4=method.last4)
            failure = FailureCode(str(params["failure_code"]))
            out = t.payment_method_blocked(profile, view, failure, links.manage_giving(tenant_id))
            return _Ready(out.subject, out.text)
        if kind in {T.YEAR_END_STATEMENT, T.CORRECTED_STATEMENT}:
            return self._statement(conn, profile, kind, params, tenant_id)
        if kind in SIGN_IN_KINDS:
            if now - row.created_at > LOGIN_LINK_LIFETIME:
                raise t.RenderProblem("link_expired", final=True, cancel=True)
            subject = SubjectKind.GIVER if kind is T.GIVER_SIGN_IN_LINK else SubjectKind.USER
            link = links.sign_in(tenant_id, subject, str(params["token"]))
            render = t.giver_sign_in_link if kind is T.GIVER_SIGN_IN_LINK else t.user_sign_in_link
            out = render(profile, link)
            return _Ready(out.subject, out.text)
        church_url = links.church_pages(tenant_id)
        if kind is T.OFFICER_ALERT:
            out = t.officer_alert(
                profile,
                AlertCode(str(params["alert"])),
                str(params["subject_id"]),
                date.fromisoformat(str(params["day"])),
                church_url,
            )
        elif kind is T.AUDIT_MONTHLY_SUMMARY:
            out = t.audit_monthly_summary(
                profile,
                str(params["month"]),
                cast(int, params["head_seq"]),
                str(params["head_hash"]),
                church_url,
            )
        else:
            out = t.operator_access_notice(profile, cast(int, params["audit_seq"]), church_url)
        return _Ready(out.subject, out.text)

    def _gift(
        self,
        conn: Conn,
        profile: ChurchProfile,
        kind: TemplateKind,
        params: Mapping[str, object],
        tenant_id: TenantId,
    ) -> _Ready:
        gift = self._deps.ledger.get_gift(conn, GiftId(parse_id(str(params["gift_id"]))))
        manage = self._deps.links.manage_giving(tenant_id)
        fund = self._fund_name(conn, gift.fund_id)
        if kind is T.GIFT_RECEIPT:
            if gift.status is not GiftStatus.SUCCEEDED:
                raise t.RenderProblem("gift_not_succeeded", final=True)
            view = t.GiftView(gift.total_cents, fund, gift.effective_date, gift.method_kind)
            out = t.gift_receipt(profile, view, manage)
        else:
            view = t.GiftView(
                gift.total_cents, fund, gift.due_date, gift.method_kind, gift.next_attempt_on
            )
            out = t.gift_failed(profile, view, FailureCode(str(params["failure_code"])), manage)
        return _Ready(out.subject, out.text)

    def _schedule(
        self,
        conn: Conn,
        profile: ChurchProfile,
        kind: TemplateKind,
        params: Mapping[str, object],
        tenant_id: TenantId,
    ) -> _Ready:
        schedule = repo.get_schedule(conn, parse_id(str(params["schedule_id"])))
        view = t.ScheduleView(
            amount_cents=schedule.amount_cents + schedule.fee_cover_cents,
            fund_name=self._fund_name(conn, schedule.fund_id),
            how_often=t.describe_cadence(
                schedule.cadence,
                weekday=schedule.anchor_weekday,
                day_1=schedule.anchor_day_1,
                day_2=schedule.anchor_day_2,
            ),
            start_date=schedule.start_date,
            next_date=schedule.next_due_date,
        )
        manage = self._deps.links.manage_giving(tenant_id)
        if kind is T.SCHEDULE_CANCELLED:
            out = t.schedule_cancelled(profile, view, manage)
        else:
            text = self._deps.ledger.authorization_text(
                conn,
                AuthorizationId(parse_id(str(params["authorization_id"]))),
                vault=self._vault,
            )
            out = t.schedule_confirmation(
                profile, view, text, manage, changed=kind is T.SCHEDULE_CHANGED
            )
        return _Ready(out.subject, out.text)

    def _statement(
        self,
        conn: Conn,
        profile: ChurchProfile,
        kind: TemplateKind,
        params: Mapping[str, object],
        tenant_id: TenantId,
    ) -> _Ready:
        statement = repo.get_statement(conn, parse_id(str(params["statement_id"])))
        versions = repo.statement_versions(conn, statement.giver_id, statement.year)
        if versions[-1].id != statement.id:
            raise t.RenderProblem("statement_superseded", final=True, cancel=True)
        if statement.sent_at is not None:
            raise t.RenderProblem("statement_already_sent", final=True, cancel=True)
        content = self._open(
            conn, tenant_id, statement.content_sealed, SealPurpose.STATEMENT_CONTENT
        )
        out = t.statement_email(
            profile, statement.year, content, corrected=kind is T.CORRECTED_STATEMENT
        )
        return _Ready(out.subject, out.text, statement)
