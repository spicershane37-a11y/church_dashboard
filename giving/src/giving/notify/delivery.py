# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sending what the outbox holds (decision D21: in this build, to the console only).

One email per transaction: the worker locks the next due row (``for update skip locked``,
so two workers never take the same one), opens its sealed address and parameters, renders
the template from the **current** rows, hands the email to the ``EmailSender`` and records
the result in the same transaction. A row is sent at most once: once it is ``sent``,
``failed`` or ``cancelled`` it is never picked again, and its key stops a second row.

**One row never stops the others (R2, review N7).** Rendering and sending run in a savepoint.
Whatever goes wrong with one row (the sender, a damaged row, a bug) is rolled back to the
savepoint, counted in ``stuck_items`` (``OUTBOX_EMAIL``, the row's id, the exception's class
as a code: never a message), and the row is tried again later, with a doubling wait. After
``MAX_TRIES`` the row is given up.

**Nothing fails silently (R1).** A giver's or user's email that is given up raises an officer
alert in the same transaction: ``STATEMENT_UNSENT`` for a statement (the next ``issue_year``
or re-issue queues it again with a try number, review N4), ``ITEM_SET_ASIDE`` with the row's
id for anything else. An email to officers that is given up cannot be emailed about; it stays
in ``stuck_items``, which the daily self-check counts.

**Checked again when sending**, because the rows may have changed since queueing:

* an erased giver's email is cancelled and its parameters wiped (review N6);
* a giver whose address changed gets the email at the new address: this row is cancelled
  (``address_changed``) and the email is queued again under a new key, so the outbox still
  records exactly which address each email went to (review N5);
* a confirmation whose schedule now has another authorization is cancelled
  (``authorization_replaced``, review N12);
* a statement is sent under its (giver, year) lock, from the versions as they are then: a
  superseded version or one already printed is cancelled, and the version is marked sent in
  the same savepoint as the sending (reviews N3, N10).

What can still happen (and is written in the hand-back): if the sender succeeds and the
commit then fails, the row stays ``queued`` and is sent again. The console sender makes
that harmless here; a real mail sender must pass the row id as the message id.

A sign-in link's token is wiped from ``params_sealed`` (replaced by a sealed ``{}``) as soon
as the email is sent, given up or cancelled, and a link older than its lifetime is never
sent.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Final, TextIO, cast
from uuid import UUID, uuid4

from giving.auth.tokens import new_token, token_mac
from giving.contracts.audit import ZERO_HASH
from giving.contracts.auth import LOGIN_LINK_LIFETIME
from giving.contracts.email import (
    STOP_LINK_ALERTS,
    AlertCode,
    ClaimLink,
    EmailSender,
    OutboxStatus,
    OutgoingEmail,
    Recipient,
    RecipientKind,
    TemplateKind,
    claim_mac,
    dedupe_key_for,
    invite_cancel_mac,
)
from giving.contracts.ledger import ClaimStatus, GiftStatus
from giving.contracts.provider import FailureCode
from giving.contracts.settings import ChurchProfile
from giving.contracts.states import SubjectKind
from giving.contracts.stuck import StuckKind, StuckState
from giving.contracts.vault import KeyVault, Sealed, SealPurpose, place
from giving.core.clock import Clock, local_date
from giving.core.errors import GivingError, PermissionDenied
from giving.core.ids import (
    AuthorizationId,
    FundId,
    GiftId,
    GiverId,
    PaymentMethodId,
    TenantId,
    parse_id,
)
from giving.db.pool import Conn, Pool
from giving.db.stuck import stuck_items
from giving.db.tx import tenant_tx
from giving.givers import claims
from giving.integrity import events as integrity_events
from giving.integrity import rows as integrity_rows
from giving.notify import repository as repo
from giving.notify import templates as t
from giving.notify.deps import NotifyDeps
from giving.notify.outbox import (
    GIFT_KINDS,
    GIVER_KINDS,
    OFFICER_KINDS,
    SIGN_IN_KINDS,
    STATEMENT_KINDS,
    Outbox,
    parse_params,
)
from giving.vault.crypto import SealedValueDoesNotOpen

T = TemplateKind

MAX_TRIES: Final = 5
"""A row that fails this many times is given up (``failed``) and alerted (R1)."""
RETRY_AFTER: Final = timedelta(minutes=5)  # doubled after each failure
WAIT_FOR_PROFILE: Final = timedelta(hours=1)
_CAMEL: Final = re.compile(r"(?<!^)(?=[A-Z])")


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


def error_code_of(exc: BaseException) -> str:
    """An exception as a code for ``last_error_code`` and ``stuck_items``: its class name in
    lower case (``RuntimeError`` -> ``runtime_error``). Never its message, which could hold
    a name, an address or an amount."""
    return _CAMEL.sub("_", type(exc).__name__).lower()[:100]


@dataclass
class DeliveryReport:
    sent: int = 0
    failed: int = 0
    cancelled: int = 0
    waiting: int = 0  # put back to try later (a failure, or an incomplete profile)
    codes: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class _Ready:
    subject: str
    text: str


class _SendFailed(Exception):  # noqa: N818 - internal signal
    pass


class _Hostile(t.RenderProblem):
    """The row's MAC does not check: the program did not queue it (or not as it is now).
    It is never sent; it is cancelled, recorded and alerted (fix-integrity item 2)."""

    def __init__(self, bound: integrity_rows.Bound) -> None:
        super().__init__("integrity_failed", final=True, cancel=True)
        self.bound = bound


class _Readdress(Exception):  # noqa: N818 - internal signal
    """The giver's address changed after the email was queued."""

    def __init__(self, giver_id: GiverId, params: Mapping[str, object]) -> None:
        super().__init__("address_changed")
        self.giver_id = giver_id
        self.params = params


class Delivery:
    """Sends due outbox emails for one church at a time."""

    def __init__(
        self, deps: NotifyDeps, sender: EmailSender, *, clock: Clock, vault: KeyVault
    ) -> None:
        self._deps = deps
        self._sender = sender
        self._clock = clock
        self._vault = vault
        self._outbox = Outbox(deps)

    def deliver_due(
        self,
        pool: Pool,
        tenant_id: TenantId,
        *,
        limit: int = 100,
        kinds: frozenset[TemplateKind] | None = None,
    ) -> DeliveryReport:
        """Send up to ``limit`` due emails of this church (of ``kinds`` only, if given: the
        church's mail switch is off and only ``ALWAYS_SENT`` go), each in its own
        transaction."""
        report = DeliveryReport()
        for _ in range(limit):
            with tenant_tx(pool, tenant_id) as conn:
                if not self.deliver_one(conn, report, kinds=kinds):
                    break
        return report

    def deliver_one(
        self, conn: Conn, report: DeliveryReport, *, kinds: frozenset[TemplateKind] | None = None
    ) -> bool:
        """Take the next due email in this ``tenant_tx`` and settle it. False if none."""
        row = repo.claim_next_due(conn, now=self._clock.now(), kinds=kinds)
        if row is None:
            return False
        tenant_id = repo.current_church(conn)
        now = self._clock.now()
        try:
            with conn.transaction():  # a savepoint: a failure undoes this row's work only
                msg = self._ready(conn, tenant_id, row, now)
                try:
                    self._sender.send(msg)
                except Exception as exc:
                    raise _SendFailed(error_code_of(exc)) from exc
        except _Hostile as hostile:
            self._hostile(conn, tenant_id, hostile.bound, now)
            self._problem(conn, tenant_id, row, hostile, now, report)
        except t.RenderProblem as problem:
            self._problem(conn, tenant_id, row, problem, now, report)
        except _Readdress as change:
            self._readdress(conn, tenant_id, row, change, now, report)
        except _SendFailed:
            self._failure(conn, tenant_id, row, "send_failed", now, report)
        except GivingError:  # a row about something that is not there, or will not open
            self._problem(
                conn, tenant_id, row, t.RenderProblem("render_error", final=True), now, report
            )
        except Exception as exc:  # noqa: BLE001 - R2: one row never stops the others
            self._failure(conn, tenant_id, row, error_code_of(exc), now, report)
        else:
            self._finish(conn, tenant_id, row, OutboxStatus.SENT, row.tries + 1, None, now)
            self._record_delivery(conn, tenant_id, row, now)
            stuck_items.resolve(conn, kind=StuckKind.OUTBOX_EMAIL, subject_id=str(row.id), at=now)
            report.sent += 1
        return True

    def _record_delivery(
        self, conn: Conn, tenant_id: TenantId, row: repo.OutboxRow, now: datetime
    ) -> None:
        """The evidence the waits count from (CONFIRM N12, N3 c; migration 0012): the
        database's own time of the hand-over, under a row MAC bound to the outbox row's own
        MAC (so to its recipient, address and change; ``giving.integrity.rows.delivery``),
        which only the key vault can make. In the same transaction as the row is marked
        sent. Only a row whose own MAC checked was sent (``_ready``)."""
        ((db_time,),) = conn.execute("select db_now()").fetchall()
        # The later of the two clocks: a database clock set back (its owner can replace
        # db_now) does not make an alert look older than it is. The database refuses a time
        # more than a minute from its own, so a program clock far ahead records nothing.
        sent_at = max(db_time, now)
        bound = integrity_rows.delivery(row.id, outbox_mac=row.row_mac or b"", sent_at=sent_at)
        conn.execute(
            "insert into outbox_deliveries (tenant_id, outbox_id, sent_at, row_mac)"
            " values (%s, %s, %s, %s)",
            (tenant_id, row.id, sent_at,
             integrity_rows.mac(conn, tenant_id, bound, vault=self._vault, at=now)),
        )  # fmt: skip

    def _hostile(
        self, conn: Conn, tenant_id: TenantId, bound: integrity_rows.Bound, now: datetime
    ) -> None:
        def alert(conn: Conn, subject_id: str) -> None:
            self._outbox(
                conn,
                kind=T.OFFICER_ALERT,
                recipient=Recipient(RecipientKind.OFFICERS_AND_CONTACT),
                params={
                    "alert": AlertCode.INTEGRITY_FAILED.value,
                    "subject_id": subject_id,
                    "day": local_date(
                        now, self._deps.tenancy.get_settings(conn).time_zone
                    ).isoformat(),
                },
                vault=self._vault,
                at=now,
            )

        integrity_events.hostile(conn, tenant_id, bound, vault=self._vault, at=now, alert=alert)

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
        wiped = no_address = None
        if row.kind in SIGN_IN_KINDS or code == "giver_erased":
            wiped = self._outbox.seal(
                conn, tenant_id, row.id, b"{}", SealPurpose.OUTBOX_PARAMS, self._vault
            )
        if code == "giver_erased":  # cancelled: the erased giver's address goes too (N6)
            no_address = self._outbox.seal(
                conn, tenant_id, row.id, b"", SealPurpose.OUTBOX_RECIPIENT, self._vault
            )
        repo.finish_outbox(
            conn,
            row.id,
            status=status,
            tries=tries,
            error_code=code,
            sent_at=now if status is OutboxStatus.SENT else None,
            params_sealed=wiped,
            recipient_sealed=no_address,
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
        if problem.cancel:
            self._finish(conn, tenant_id, row, OutboxStatus.CANCELLED, row.tries, problem.code, now)
            report.cancelled += 1
            return
        self._give_up(conn, tenant_id, row, row.tries, problem.code, now, report)

    def _failure(
        self,
        conn: Conn,
        tenant_id: TenantId,
        row: repo.OutboxRow,
        code: str,
        now: datetime,
        report: DeliveryReport,
    ) -> None:
        """Count one failure; wait and try again, or give up after ``MAX_TRIES``."""
        tries = row.tries + 1
        report.codes.append(code)
        state = stuck_items.record_failure(
            conn, kind=StuckKind.OUTBOX_EMAIL, subject_id=str(row.id), error_code=code, at=now
        )
        if state.set_aside or tries >= MAX_TRIES:
            self._give_up(conn, tenant_id, row, tries, code, now, report, counted=state)
            return
        repo.postpone_outbox(
            conn,
            row.id,
            tries=tries,
            error_code=code,
            send_after=now + RETRY_AFTER * (2 ** (tries - 1)),
        )
        report.waiting += 1

    def _give_up(
        self,
        conn: Conn,
        tenant_id: TenantId,
        row: repo.OutboxRow,
        tries: int,
        code: str,
        now: datetime,
        report: DeliveryReport,
        *,
        counted: StuckState | None = None,
    ) -> None:
        """``failed``, set aside in ``stuck_items`` (so the self-check reports it every day
        until a person resolves it), and alerted unless it is itself an email to officers.
        ``counted``: this failure was already recorded."""
        self._finish(conn, tenant_id, row, OutboxStatus.FAILED, tries, code, now)
        report.failed += 1
        subject = str(row.id)
        state = counted or stuck_items.record_failure(
            conn, kind=StuckKind.OUTBOX_EMAIL, subject_id=subject, error_code=code, at=now
        )
        while not state.set_aside:  # at most SET_ASIDE_AFTER_TRIES counts in all
            state = stuck_items.record_failure(
                conn, kind=StuckKind.OUTBOX_EMAIL, subject_id=subject, error_code=code, at=now
            )
        if row.kind not in OFFICER_KINDS:
            self._alert_given_up(conn, tenant_id, row, now)

    def _alert_given_up(
        self, conn: Conn, tenant_id: TenantId, row: repo.OutboxRow, now: datetime
    ) -> None:
        """R1: the officers hear of every giver's or user's email that was given up."""
        alert, subject = AlertCode.ITEM_SET_ASIDE, str(row.id)
        try:
            with conn.transaction():
                if row.kind in STATEMENT_KINDS:
                    params = self._outbox.open_params(
                        conn, tenant_id, row.id, row.params_sealed, self._vault
                    )
                    alert, subject = AlertCode.STATEMENT_UNSENT, str(params["statement_id"])
                zone = self._deps.tenancy.get_settings(conn).time_zone
                self._outbox(
                    conn,
                    kind=T.OFFICER_ALERT,
                    recipient=Recipient(RecipientKind.OFFICERS),
                    params={
                        "alert": alert.value,
                        "subject_id": subject,
                        "day": local_date(now, zone).isoformat(),
                    },
                    vault=self._vault,
                    at=now,
                )
        except Exception as exc:  # noqa: BLE001 - recorded below, never silent
            stuck_items.record_failure(
                conn,
                kind=StuckKind.OUTBOX_EMAIL,
                subject_id=str(row.id),
                error_code=f"alert_{error_code_of(exc)}"[:100],
                at=now,
            )

    def _readdress(
        self,
        conn: Conn,
        tenant_id: TenantId,
        row: repo.OutboxRow,
        change: _Readdress,
        now: datetime,
        report: DeliveryReport,
    ) -> None:
        """Cancel this row and queue the same email again to the giver's current address
        (review N5). A sign-in link is not queued again: its lifetime runs from its own
        queueing, and the person can ask for a new one."""
        report.codes.append("address_changed")
        self._finish(
            conn, tenant_id, row, OutboxStatus.CANCELLED, row.tries, "address_changed", now
        )
        report.cancelled += 1
        if row.kind in SIGN_IN_KINDS:
            return
        params = cast(dict[str, object], dict(change.params))
        base = dedupe_key_for(row.kind, params)
        self._outbox.queue_again(
            conn,
            kind=row.kind,
            recipient=Recipient(RecipientKind.GIVER, giver_id=change.giver_id),
            params=params,  # type: ignore[arg-type]
            tag=f"a{len(repo.keys_like(conn, base)) + 1}",
            vault=self._vault,
            at=now,
        )

    # --- Rendering from the current rows ------------------------------------------------

    def _ready(
        self, conn: Conn, tenant_id: TenantId, row: repo.OutboxRow, now: datetime
    ) -> OutgoingEmail:
        if row.template_version != t.TEMPLATE_VERSIONS[row.kind]:
            raise t.RenderProblem("unknown_template_version", final=True)
        try:
            address = self._outbox.open_raw(
                conn, tenant_id, row.id, row.recipient_sealed, SealPurpose.OUTBOX_RECIPIENT,
                self._vault,
            )  # fmt: skip
            raw = self._outbox.open_raw(
                conn, tenant_id, row.id, row.params_sealed, SealPurpose.OUTBOX_PARAMS,
                self._vault,
            )  # fmt: skip
        except SealedValueDoesNotOpen:  # copied from another row: it is not this row's
            address = raw = ""
        bound = integrity_rows.outbox(
            row.id, kind=row.kind.value, template_version=row.template_version,
            dedupe_key=row.dedupe_key, address=address, params_json=raw,
        )  # fmt: skip
        if not integrity_rows.checks(conn, tenant_id, bound, row.row_mac, vault=self._vault):
            raise _Hostile(bound)
        params = parse_params(raw)
        if row.kind in GIVER_KINDS:
            self._check_giver(conn, tenant_id, row, params, address)
        ready = self._render(conn, tenant_id, row, params, now)
        return OutgoingEmail(
            outbox_id=row.id,
            tenant_id=tenant_id,
            kind=row.kind,
            template_version=row.template_version,
            dedupe_key=row.dedupe_key,
            to_address=address,
            subject=ready.subject,
            text_body=ready.text,
        )

    def _check_giver(
        self,
        conn: Conn,
        tenant_id: TenantId,
        row: repo.OutboxRow,
        params: Mapping[str, object],
        address: str,
    ) -> None:
        """The giver is still there, at the same address, and a confirmation's
        authorization is still the schedule's own (reviews N5, N6, N12)."""
        try:
            owner = self._outbox.owner_of(conn, row.kind, params)
        except PermissionDenied as exc:
            raise t.RenderProblem("authorization_replaced", final=True, cancel=True) from exc
        giver_id = cast(GiverId, owner)
        current = self._outbox.giver_address(conn, tenant_id, giver_id, self._vault)
        if current is None:
            raise t.RenderProblem("giver_erased", final=True, cancel=True)
        if current != address:
            raise _Readdress(giver_id, params)

    def _fund_name(self, conn: Conn, fund_id: FundId) -> str:
        for fund in self._deps.ledger.list_funds(conn, include_archived=True):
            if fund.id == fund_id:
                return fund.name
        raise t.RenderProblem("fund_missing", final=True)

    def _head(self, conn: Conn) -> t.ChainHead:
        seq, digest = repo.audit_head(conn) or (0, ZERO_HASH)
        return t.ChainHead(seq, digest.hex())

    def _render(
        self,
        conn: Conn,
        tenant_id: TenantId,
        row: repo.OutboxRow,
        params: Mapping[str, object],
        now: datetime,
    ) -> _Ready:
        profile = self._deps.tenancy.get_profile(conn)
        kind = row.kind
        links = self._deps.links
        if kind in GIFT_KINDS:
            return self._gift(conn, profile, kind, params, tenant_id)
        if kind in {T.SCHEDULE_CONFIRMATION, T.SCHEDULE_CHANGED, T.SCHEDULE_CANCELLED}:
            return self._schedule(conn, profile, kind, params, tenant_id)
        if kind is T.SCHEDULE_PAUSED:
            out = t.schedule_paused(
                profile,
                self._schedule_view(conn, repo.get_schedule(conn, _id(params, "schedule_id"))),
                links.manage_giving(tenant_id),
            )
            return _Ready(out.subject, out.text)
        if kind is T.GIFT_SKIPPED:
            out = t.gift_skipped(
                profile,
                self._schedule_view(conn, repo.get_schedule(conn, _id(params, "schedule_id"))),
                date.fromisoformat(str(params["day"])),
                links.manage_giving(tenant_id),
            )
            return _Ready(out.subject, out.text)
        if kind is T.PAYMENT_METHOD_BLOCKED:
            method = self._deps.givers.get_payment_method(
                conn, PaymentMethodId(_id(params, "payment_method_id"))
            )
            view = t.MethodView(kind=method.kind, card_brand=method.card_brand, last4=method.last4)
            failure = FailureCode(str(params["failure_code"]))
            out = t.payment_method_blocked(profile, view, failure, links.manage_giving(tenant_id))
            return _Ready(out.subject, out.text)
        if kind in STATEMENT_KINDS:
            return self._statement(conn, profile, kind, params, tenant_id, row, now)
        if kind in SIGN_IN_KINDS:
            if now - row.created_at > LOGIN_LINK_LIFETIME:
                raise t.RenderProblem("link_expired", final=True, cancel=True)
            subject = SubjectKind.GIVER if kind is T.GIVER_SIGN_IN_LINK else SubjectKind.USER
            link = links.sign_in(tenant_id, subject, str(params["token"]))
            render = t.giver_sign_in_link if kind is T.GIVER_SIGN_IN_LINK else t.user_sign_in_link
            out = render(profile, link)
            return _Ready(out.subject, out.text)
        return self._to_officers(conn, profile, kind, params, tenant_id, row)

    def _to_officers(
        self,
        conn: Conn,
        profile: ChurchProfile,
        kind: TemplateKind,
        params: Mapping[str, object],
        tenant_id: TenantId,
        row: repo.OutboxRow,
    ) -> _Ready:
        church_url = self._deps.links.church_pages(tenant_id)
        head = self._head(conn)
        if kind is T.OFFICER_ALERT:
            alert = AlertCode(str(params["alert"]))
            subject_id = str(params["subject_id"])
            cancel = stop = None
            if alert is AlertCode.OFFICER_ADDED_BY_OPERATOR:
                mac = invite_cancel_mac(self._vault, tenant_id, subject_id)
                cancel = f"{church_url}/invite/{subject_id}/{mac}"
            if alert in STOP_LINK_ALERTS:
                stop = self._stop_link(conn, tenant_id, row, subject_id, church_url)
            out = t.officer_alert(
                profile,
                alert,
                subject_id,
                date.fromisoformat(str(params["day"])),
                church_url,
                head,
                cancel_url=cancel,
                stop_url=stop,
            )
        elif kind in {T.AUDIT_MONTHLY_SUMMARY, T.AUDIT_DIGEST}:
            if kind is T.AUDIT_DIGEST:
                out = t.audit_digest(
                    profile, str(params["week"]), cast(int, params["head_seq"]),
                    str(params["head_hash"]), church_url, head,
                    sealed_count=cast(int, params["sealed_count"]),
                    manifest=str(params.get("manifest", "none")),
                )  # fmt: skip
            else:
                out = t.audit_monthly_summary(
                    profile, str(params["month"]), cast(int, params["head_seq"]),
                    str(params["head_hash"]), church_url, head,
                )  # fmt: skip
        else:
            out = t.operator_access_notice(
                profile, cast(int, params["audit_seq"]), church_url, head
            )
        return _Ready(out.subject, out.text)

    def _stop_link(
        self, conn: Conn, tenant_id: TenantId, row: repo.OutboxRow, change_id: str, church_url: str
    ) -> str:
        """A fresh "Stop this change" token for this copy's recipient (the key's fifth part:
        ``contact``, ``contactp`` or a user id), stored only as its keyed MAC, with the row's
        own MAC binding the token, the change, the recipient and the time (CONFIRM-2 X1), in
        this row's savepoint: a failed sending leaves no token (``web.routes.stop``)."""
        token = new_token()
        token_id = uuid4()
        stored = token_mac(self._vault, token)
        ((created_at,),) = conn.execute("select db_now()").fetchall()
        recipient = row.dedupe_key.split(":")[4].split(".")[0]
        bound = integrity_rows.stop_token(
            token_id, token_mac=stored, change_id=parse_id(change_id), recipient=recipient,
            created_at=created_at,
        )  # fmt: skip
        conn.execute(
            "insert into stop_tokens (tenant_id, id, token_mac, change_id, recipient, created_at,"
            " row_mac) values (%s, %s, %s, %s, %s, %s, %s)",
            (tenant_id, token_id, stored, parse_id(change_id), recipient, created_at,
             integrity_rows.mac(conn, tenant_id, bound, vault=self._vault, at=created_at)),
        )  # fmt: skip
        return f"{church_url.removesuffix('/church')}/stop/{token}"

    def _gift(
        self,
        conn: Conn,
        profile: ChurchProfile,
        kind: TemplateKind,
        params: Mapping[str, object],
        tenant_id: TenantId,
    ) -> _Ready:
        gift = self._deps.ledger.get_gift(conn, GiftId(_id(params, "gift_id")))
        manage = self._deps.links.manage_giving(tenant_id)
        fund = self._fund_name(conn, gift.fund_id)
        if kind is T.GIFT_RECEIPT:
            if gift.status is not GiftStatus.SUCCEEDED:
                raise t.RenderProblem("gift_not_succeeded", final=True)
            view = t.GiftView(gift.total_cents, fund, gift.effective_date, gift.method_kind)
            display_name = self._deps.tenancy.get_tenant(conn).display_name
            claim = claims.of_subject(conn, gift_id=gift.id, schedule_id=gift.schedule_id)
            out = t.gift_receipt(
                profile, view, manage, display_name=display_name,
                claim=self._claim_links(tenant_id, claim),
            )  # fmt: skip
        elif kind is T.GIFT_FAILED:
            view = t.GiftView(
                gift.total_cents, fund, gift.due_date, gift.method_kind, gift.next_attempt_on
            )
            out = t.gift_failed(profile, view, FailureCode(str(params["failure_code"])), manage)
        else:
            view = t.GiftView(gift.total_cents, fund, gift.due_date, gift.method_kind)
            out = t.gift_not_confirmed(profile, view, manage)
        return _Ready(out.subject, out.text)

    def _claim_links(self, tenant_id: TenantId, claim: claims.Claim | None) -> t.ClaimLinks | None:
        """R3 F6: the receipt's two links while the address's owner has not answered
        (``web.routes.claims``); none once the gift is confirmed (or has no claim)."""
        if claim is None or claim.status is not ClaimStatus.UNCONFIRMED:
            return None
        base = self._deps.links.manage_giving(tenant_id).removesuffix("/manage")

        def link(what: ClaimLink) -> str:
            mac = claim_mac(self._vault, tenant_id, str(claim.id), what)
            return f"{base}/claim/{claim.id}/{what.value}/{mac}"

        return t.ClaimLinks(confirm=link(ClaimLink.CONFIRM), not_mine=link(ClaimLink.NOT_MINE))

    def _schedule_view(self, conn: Conn, schedule: repo.ScheduleRow) -> t.ScheduleView:
        return t.ScheduleView(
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

    def _schedule(
        self,
        conn: Conn,
        profile: ChurchProfile,
        kind: TemplateKind,
        params: Mapping[str, object],
        tenant_id: TenantId,
    ) -> _Ready:
        schedule = repo.get_schedule(conn, _id(params, "schedule_id"))
        view = self._schedule_view(conn, schedule)
        manage = self._deps.links.manage_giving(tenant_id)
        if kind is T.SCHEDULE_CANCELLED:
            out = t.schedule_cancelled(profile, view, manage)
        else:
            text = self._deps.ledger.authorization_text(
                conn, AuthorizationId(_id(params, "authorization_id")), vault=self._vault
            )
            method = None
            if schedule.payment_method_id is not None:
                record = self._deps.givers.get_payment_method(conn, schedule.payment_method_id)
                method = t.MethodView(record.kind, record.card_brand, record.last4)
            claim = claims.of_subject(conn, schedule_id=schedule.id)
            out = t.schedule_confirmation(
                profile, view, text, manage, changed=kind is T.SCHEDULE_CHANGED, method=method,
                claim=self._claim_links(tenant_id, claim),
            )  # fmt: skip
        return _Ready(out.subject, out.text)

    def _statement(
        self,
        conn: Conn,
        profile: ChurchProfile,
        kind: TemplateKind,
        params: Mapping[str, object],
        tenant_id: TenantId,
        row: repo.OutboxRow,
        now: datetime,
    ) -> _Ready:
        """Under the (giver, year) lock, from the versions as they are now (reviews N3,
        N10). A re-sent copy (``STATEMENT_RESEND``) is always the latest version."""
        asked = repo.get_statement(conn, _id(params, "statement_id"))
        repo.lock_statement(conn, tenant_id, asked.giver_id, asked.year)
        versions = repo.statement_versions(conn, asked.giver_id, asked.year)
        resend = kind is T.STATEMENT_RESEND
        latest = versions[-1]
        statement = latest if resend else next(v for v in versions if v.id == asked.id)
        if statement.id != latest.id:
            raise t.RenderProblem("statement_superseded", final=True, cancel=True)
        if statement.sent_at is not None and not resend:
            raise t.RenderProblem("statement_already_sent", final=True, cancel=True)
        content = self._deps.open_sealed(
            Sealed.decode(statement.content_sealed), tenant_id=tenant_id,
            purpose=SealPurpose.STATEMENT_CONTENT, vault=self._vault, conn=conn,
            bind=place(SealPurpose.STATEMENT_CONTENT, statement.id),
        ).decode()  # fmt: skip
        out = t.statement_email(
            profile,
            statement.year,
            content,
            corrected=kind is T.CORRECTED_STATEMENT,
            copy=resend,
        )
        # Rolled back with the savepoint if sending fails. Under the lock it cannot have gone
        # out meanwhile; if it somehow did, the email is not sent (review N10).
        if statement.sent_at is None and not repo.mark_statement_sent(
            conn, statement.id, at=now, delivery="email", outbox_id=row.id
        ):
            raise t.RenderProblem("statement_already_sent", final=True, cancel=True)
        return _Ready(out.subject, out.text)


def _id(params: Mapping[str, object], name: str) -> UUID:
    return parse_id(str(params[name]))
