# SPDX-License-Identifier: AGPL-3.0-or-later
"""Church screens about money, all without any one giver's gift (decisions 12, 13, 15):

* **Totals** (``GET .../church/totals``): ``TotalsApi.view_totals``, the latest *published*
  snapshot only, hidden cells shown as hidden; the read is logged first.
* **Deposits** (``GET .../church/deposits``, ``.../deposits/<id>``): the list of deposits
  (``view_deposits``, audited here), then one deposit by fund through
  ``DepositsApi.view_deposit`` (logged first). The steward alone may open its lines, with a
  reason (``POST .../deposits/<id>/lines``, ``deposit_lines``: logged first).
* **Explaining what the books cannot** (``.../church/explain``): processor lines that are no
  gift's and payout changes after a signed month; an officer answers each with a code, their
  own words (sealed) and a fresh code (``ACKNOWLEDGE_DEPOSIT_LINE``; reconcile audits it).
* **Month sign-off** (``.../church/sign-off``): ``SIGN_OFF_MONTH``; the entry
  (``sign_off_month``) written here with the number who have signed.
* **The nonprofit card rate** (``.../church/rate``): its state (``view_rate_state``), "we
  applied" and the "Stripe said yes" button (``record_rate_decision``).
* **Items that need a person** (``.../church/stuck``): what every loop set aside (R2), by
  kind, id and error code: never an amount or a name. Shown to those who may view deposits.
"""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING, Any, Final, cast
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import Response

from giving.authz import with_reason
from giving.contracts.audit import SubjectRef
from giving.contracts.authz import Action, ResourceKind
from giving.contracts.reasons import LineAcknowledgement, UnmatchedResolution
from giving.contracts.settings import FeeRate
from giving.contracts.stuck import StuckKind
from giving.contracts.vault import bind
from giving.core.errors import Conflict, InvalidInput, NotFound
from giving.core.ids import PayoutLineId, parse_id
from giving.db.stuck import stuck_items
from giving.web import wording
from giving.web.context import Church, church_tx, page, see_other, web_of
from giving.web.money import parse_amount, parse_percent
from giving.web.routes.officer import (
    REASONS,
    CheckedForm,
    allow,
    reason_of,
    require,
    sealed_note,
    user,
)

if TYPE_CHECKING:
    from giving.core.ids import UserId

router = APIRouter()
RESOLUTIONS: Final = (
    (UnmatchedResolution.REFUNDED_BY_CHURCH.value, "Refunded to the giver in the processor's site"),
    (UnmatchedResolution.NOT_A_GIFT.value, "Not a gift (for example a test by the church)"),
)
_CHOICES: Final = {code: UnmatchedResolution(code) for code, _ in RESOLUTIONS}
ACK_CODES: Final = (
    (LineAcknowledgement.PROCESSOR_RESERVE.value, "Money the processor held back or released"),
    (LineAcknowledgement.PROCESSOR_ADJUSTMENT.value, "The processor's own correction"),
    (LineAcknowledgement.PAYOUT_RESENT.value, "Money of a failed deposit sent again"),
    (LineAcknowledgement.PAYOUT_FAILED.value, "A deposit the bank refused"),
    (LineAcknowledgement.FEES_BILLED_SEPARATELY.value, "Fees billed together"),
    (LineAcknowledgement.OTHER.value, "Something else (please explain)"),
)
MONTHS: Final = (
    "January", "February", "March", "April", "May", "June", "July", "August", "September",
    "October", "November", "December",
)  # fmt: skip


def _page(request: Request, church: Church, template: str, title: str, **context: Any) -> Response:
    return page(
        request, template, title=title, church_name=church.tenant.display_name, base=church.base,
        **context,
    )  # fmt: skip


def _period(quarter: int | None, month: int | None, year: int) -> str:
    """When the money was deposited (fix-round-3 item 3: a month's total is the money in
    deposits dated in that month)."""
    if month is not None:
        return f"Deposited in {MONTHS[month - 1]} {year}"
    if quarter is not None:
        return f"Deposited in quarter {quarter} of {year}"
    return f"Deposited in {year}"


def _fund_names(request: Request, church: Church) -> dict[object, str]:
    funds = web_of(request).services.ledger.list_funds(church.conn, include_archived=True)
    return {f.id: f.name for f in funds}


@router.get("/c/{slug}/church/totals")
def totals(request: Request, slug: str) -> Response:
    services = web_of(request).services
    with church_tx(request, slug) as church:
        principal = user(church)
        settings = services.tenancy.get_settings(church.conn)
        asked = request.query_params.get("year", "")
        year = int(asked) if asked.isdigit() else church.today(settings.time_zone).year
        try:
            view = services.totals.view_totals(
                church.conn, principal, year=year, policy=settings.policy, at=church.at
            )
        except InvalidInput:
            raise NotFound("no such year") from None
        funds = _fund_names(request, church)
        rows = [
            (
                "All funds" if cell.fund_id is None else funds.get(cell.fund_id, "A fund"),
                _period(cell.period.quarter, cell.period.month, view.year),
                cell,
            )
            for cell in view.cells
        ]
        return _page(
            request, church, "church_totals.html", "Totals by fund", view=view, rows=rows,
            threshold=settings.policy.small_group_threshold,
        )  # fmt: skip


@router.get("/c/{slug}/church/deposits")
def deposits(request: Request, slug: str) -> Response:
    with church_tx(request, slug) as church:
        require(request, church, Action.VIEW_DEPOSITS, ResourceKind.DEPOSIT)
        return _page(
            request,
            church,
            "church_deposits.html",
            "Deposits",
            payouts=web_of(request).services.reconciler.list_payouts(church.conn),
        )


@router.get("/c/{slug}/church/unmatched")
def unmatched(request: Request, slug: str) -> Response:
    """Payments waiting for a decision (fix A item 4; R3 F4): a giver who paid twice, or a
    payment that names no gift. When it was seen, why, and the deposit that holds it; no
    amount, no giver. The steward explains each from that deposit's lines; a payment the
    processor shows refunded in full is resolved by itself once its deposit arrives."""
    with church_tx(request, slug) as church:
        require(request, church, Action.VIEW_DEPOSITS, ResourceKind.DEPOSIT)
        return _page(
            request,
            church,
            "church_unmatched.html",
            "Payments waiting for a decision",
            payments=web_of(request).services.reconciler.payments_to_explain(church.conn),
        )


@router.get("/c/{slug}/church/deposits/{payout}")
def deposit(request: Request, slug: str, payout: str) -> Response:
    services = web_of(request).services
    with church_tx(request, slug) as church:
        principal = user(church)
        policy = services.tenancy.get_policy(church.conn)
        view = services.deposits.view_deposit(
            church.conn, principal, payout, policy=policy, at=church.at
        )  # another church's or no such deposit: "not found"
        return _page(
            request, church, "church_deposit.html", "One deposit", view=view,
            funds=_fund_names(request, church), reasons=REASONS,
            threshold=policy.small_group_threshold,
        )  # fmt: skip


@router.post("/c/{slug}/church/deposits/{payout}/lines")
def deposit_lines(request: Request, slug: str, payout: str, form: CheckedForm) -> Response:
    """The steward's lines of one deposit, with a reason; logged before they are read."""
    services = web_of(request).services
    with church_tx(request, slug) as church:
        principal = user(church)
        code, note = reason_of(form)
        policy = services.tenancy.get_policy(church.conn)
        lines = services.deposits.deposit_lines(
            church.conn, with_reason(principal, code, note), payout, policy=policy, at=church.at
        )
        return _page(
            request, church, "church_deposit_lines.html", "Deposit lines", lines=lines,
            payout=payout, reasons=REASONS, resolutions=RESOLUTIONS,
        )  # fmt: skip


@router.post("/c/{slug}/church/deposits/{payout}/lines/{line}/explain")
def explain_payment(
    request: Request, slug: str, payout: str, line: str, form: CheckedForm
) -> Response:
    """The steward explains one payment in a deposit that is no gift's (fix-round-3 item 4):
    decided and logged first (``DepositsApi.explain_payment``), then the line is read, the
    decision recorded by the ledger, the gift its money named (if any) released from the
    people's list, and the deposit checked again."""
    services = web_of(request).services
    with church_tx(request, slug) as church:
        principal = user(church)
        code, note = reason_of(form)
        try:
            line_id = PayoutLineId(parse_id(line))
        except InvalidInput:
            raise NotFound("nothing to explain") from None
        resolution = _CHOICES.get(form.get("resolution"))
        if resolution is None:  # refund_seen is the program's own, never a person's choice
            return _page(
                request, church, "church_problem.html", "A choice is needed",
                problem="Please choose what happened to this payment.", status_code=400,
            )  # fmt: skip
        payout_id = services.deposits.explain_payment(
            church.conn, with_reason(principal, code, note), payout, line_id=str(line_id),
            resolution=resolution.value, policy=services.tenancy.get_policy(church.conn),
            at=church.at,
        )  # fmt: skip
        found = services.reconciler.unmatched_line(church.conn, payout_id, line_id)
        services.ledger.resolve_unmatched_payment(
            church.conn, found.payment_ref, resolution=resolution,
            by=cast("UserId", principal.user_id), at=church.at,
        )  # fmt: skip
        if found.claimed_gift_id is not None:
            stuck_items.resolve(
                church.conn, kind=StuckKind.MONEY_HELD, subject_id=str(found.claimed_gift_id),
                at=church.at,
            )  # fmt: skip
        services.reconciler.recheck_payout(church.conn, payout_id, at=church.at)
        return see_other(f"{church.base}/church?done=1")


# --- Explaining what the books cannot --------------------------------------------------------


@router.get("/c/{slug}/church/explain")
def explain(request: Request, slug: str) -> Response:
    with church_tx(request, slug) as church:
        allow(request, church, Action.ACKNOWLEDGE_DEPOSIT_LINE, ResourceKind.DEPOSIT)
        return _page(
            request, church, "church_explain.html", "Explain a deposit line",
            lines=web_of(request).services.reconciler.lines_to_explain(church.conn),
            changes=web_of(request).services.reconciler.changes_to_explain(church.conn),
            codes=ACK_CODES,
            notice=wording.SAVED if request.query_params.get("done") else None,
        )  # fmt: skip


@router.post("/c/{slug}/church/explain/{what}/{item}")
def acknowledge(request: Request, slug: str, what: str, item: str, form: CheckedForm) -> Response:
    """One answer to a ``line`` or a payout ``change`` (decision 8)."""
    reconciler = web_of(request).services.reconciler
    with church_tx(request, slug) as church:
        if what not in {"line", "change"}:
            raise NotFound("nothing to explain")
        allow(request, church, Action.ACKNOWLEDGE_DEPOSIT_LINE, ResourceKind.DEPOSIT, ref=item)
        try:
            item_id = parse_id(item)
            code = LineAcknowledgement(form.get("code"))
        except InvalidInput:
            raise NotFound("nothing to explain") from None
        except ValueError:
            code = None
        if code is None or not form.get("note"):
            return _page(
                request, church, "church_problem.html", "A reason is needed",
                problem=wording.REASON_NEEDED, status_code=400,
            )  # fmt: skip
        table = "payout_lines" if what == "line" else "payout_status_changes"
        note = sealed_note(
            request, church, form.raw("note"), bind=bind(table, "ack_note_sealed", item_id)
        )
        if what == "line":
            reconciler.acknowledge_line(
                church.conn, PayoutLineId(item_id), code=code, note_sealed=note,
                by=user(church), at=church.at,
            )  # fmt: skip
        else:
            reconciler.acknowledge_status_change(
                church.conn, UUID(str(item_id)), code=code, note_sealed=note, by=user(church),
                at=church.at,
            )  # fmt: skip
        return see_other(church.base + "/church/explain?done=1")


# --- Month sign-off --------------------------------------------------------------------------


@router.get("/c/{slug}/church/sign-off")
def sign_off_page(request: Request, slug: str) -> Response:
    with church_tx(request, slug) as church:
        allow(request, church, Action.SIGN_OFF_MONTH, ResourceKind.MONTH_SIGNOFF)
        return _page(
            request, church, "church_sign_off.html", "Sign off a month",
            notice=wording.SAVED if request.query_params.get("done") else None,
        )  # fmt: skip


@router.post("/c/{slug}/church/sign-off")
def sign_off(request: Request, slug: str, form: CheckedForm) -> Response:
    services = web_of(request).services
    with church_tx(request, slug) as church:
        principal = user(church)
        try:
            month = date.fromisoformat(form.get("month") + "-01")
        except ValueError:
            month = None
        if month is None:
            return _page(request, church, "church_sign_off.html", "Sign off a month",
                         problem="Please choose a month.", status_code=400)  # fmt: skip
        allow(request, church, Action.SIGN_OFF_MONTH, ResourceKind.MONTH_SIGNOFF, ref=str(month))
        try:
            signed = services.reconciler.sign_off_month(
                church.conn,
                month,
                by=cast("UserId", principal.user_id),  # a church user names its user
                at=church.at,
            )
        except Conflict:
            return _page(request, church, "church_sign_off.html", "Sign off a month",
                         problem=wording.MONTH_NOT_READY, status_code=409)  # fmt: skip
        services.audit(
            church.conn,
            actor=principal,
            action="sign_off_month",
            subject=SubjectRef(kind="month_signoff", id=month.isoformat()),
            data={"month": month.isoformat()[:7], "signoffs_so_far": signed},
            occurred_at=church.at,
            vault=services.vault,
        )
        return see_other(church.base + "/church/sign-off?done=1")


# --- The nonprofit card rate (PLAN part 3) ---------------------------------------------------


@router.get("/c/{slug}/church/rate")
def rate(request: Request, slug: str) -> Response:
    services = web_of(request).services
    with church_tx(request, slug) as church:
        require(request, church, Action.VIEW_RATE_STATE, ResourceKind.RATE_STATE)
        return _page(
            request, church, "church_rate.html", "The nonprofit card rate",
            check=services.reconciler.get_rate_check(church.conn),
            notice=wording.SAVED if request.query_params.get("done") else None,
        )  # fmt: skip


@router.post("/c/{slug}/church/rate/{step}")
def rate_step(request: Request, slug: str, step: str, form: CheckedForm) -> Response:
    """``applied`` (we asked the processor) or ``approved`` ("Stripe said yes")."""
    services = web_of(request).services
    with church_tx(request, slug) as church:
        if step not in {"applied", "approved"}:
            raise NotFound("no such step")
        principal = user(church)
        allow(request, church, Action.RECORD_RATE_DECISION, ResourceKind.RATE_STATE)
        try:
            on = date.fromisoformat(form.get("on"))
            if step == "applied":
                check = services.reconciler.record_rate_applied(
                    church.conn, applied_on=on, at=church.at
                )
                data: dict[str, str | int | None] = {
                    "state": check.state.value,
                    "applied_on": on.isoformat(),
                }
            else:
                entered = FeeRate(
                    pct=parse_percent(form.get("pct")), fixed=parse_amount(form.get("fixed"))
                )
                check = services.reconciler.record_rate_decision(
                    church.conn, entered_card_rate=entered, approved_on=on, at=church.at
                )
                data = {
                    "state": check.state.value,
                    "expected_card_pct_bp": entered.pct,
                    "on": on.isoformat(),
                }
        except (ValueError, InvalidInput, Conflict):
            return _page(
                request, church, "church_rate.html", "The nonprofit card rate",
                check=services.reconciler.get_rate_check(church.conn),
                problem=wording.REFUSED_CHANGE, status_code=400,
            )  # fmt: skip
        services.audit(
            church.conn,
            actor=principal,
            action="record_rate_decision",
            subject=SubjectRef(kind="rate_state", id=str(church.tenant.id)),
            data=data,
            occurred_at=church.at,
            vault=services.vault,
        )
        return see_other(church.base + "/church/rate?done=1")


# --- Items set aside (R1, R2) ----------------------------------------------------------------


@router.get("/c/{slug}/church/stuck")
def stuck(request: Request, slug: str) -> Response:
    with church_tx(request, slug) as church:
        require(request, church, Action.VIEW_DEPOSITS, ResourceKind.DEPOSIT, ref="stuck")
        return _page(
            request, church, "church_stuck.html", "Items that need a person",
            items=stuck_items.set_aside_items(church.conn),
        )  # fmt: skip
