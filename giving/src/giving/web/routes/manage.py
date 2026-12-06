# SPDX-License-Identifier: AGPL-3.0-or-later
"""Manage My Giving: a giver's own gifts, repeating gifts and statements (PLAN 4.2, 4.5).

Signed out, ``/c/<slug>/manage`` is the sign-in page. Every other page here needs a giver's
session **of this church**; without one it is the same "not found" as a missing page.

Every page asks ``authz.decide`` for the giver's own-record action on the one record it shows
or changes (``VIEW_OWN_GIVING``, ``MANAGE_OWN_GIVING``, ``VIEW_OWN_STATEMENTS``), with the
record's owner as ``owner_giver_id``: another giver's schedule or statement is "not found"
(``NOT_OWNER``), never "not allowed". A giver's changes and stops are written to the church's
record as ``schedule.changed`` (contract-gaps 84) in the same transaction.

**Changing a repeating gift** (amount, the saved card or bank account it uses, the covered
fee) is a new permission: the change page shows the exact wording
(``CheckoutApi.authorization_text_for_change``) and posts back its SHA-256; confirming records
it (``record_change_authorization``, refused if the wording changed) and only then changes the
schedule (``SchedulerApi.change_schedule``). A card or bank account not yet saved is added by
starting a new gift on the give page.

**Changing the day** (fix-round-3 item 2) goes through the same shown permission and button.
The giver picks a new day (weekday, day of the month, or pair of days); the scheduler works
out the first date with it (``SchedulerApi.next_date_for_change``: never two charges in one
giving period), the review page shows that exact date, and the permission's wording names
it, so a date that moved since the page was shown is refused ("review it again").
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Annotated, cast

from fastapi import APIRouter, Depends, Request
from fastapi.responses import PlainTextResponse, Response

from giving.authz import decide, raise_for, with_reason
from giving.checkout.repository import PgCheckoutReads
from giving.checkout.service import REVIEW_AGAIN
from giving.checkout.wording import WEEKDAYS, format_date, ordinal
from giving.contracts.audit import SubjectRef
from giving.contracts.authz import (
    Action,
    Decision,
    Principal,
    PrincipalKind,
    Resource,
    ResourceKind,
)
from giving.contracts.common import PageRequest
from giving.contracts.ledger import Cadence, PaymentMethodStatus
from giving.contracts.ratelimit import LimitPurpose
from giving.contracts.reasons import AccessReason
from giving.contracts.scheduler import ScheduleChange
from giving.contracts.settings import fee_cover_cents, fee_rate_for
from giving.core.errors import Conflict, InvalidInput, NotFound
from giving.core.ids import (
    AuthorizationId,
    PaymentMethodId,
    ScheduleId,
    StatementId,
    new_uuid,
    parse_id,
)
from giving.core.money import Cents
from giving.notify import repository as statements_repo
from giving.web import wording
from giving.web.context import (
    Church,
    church_tx,
    page,
    see_other,
    text_sha256,
    web_of,
    within_limits,
)
from giving.web.forms import Form, checked_form
from giving.web.money import money, parse_amount
from giving.web.routes.claims import Standing, standing

if TYPE_CHECKING:
    from collections.abc import Sequence

    from giving.checkout.repository import ScheduleRow
    from giving.contracts.givers import PaymentMethodRecord
    from giving.contracts.ledger import GiftRecord
    from giving.contracts.scheduler import GiverSchedule
    from giving.core.ids import GiverId

router = APIRouter()
CheckedForm = Annotated[Form, Depends(checked_form)]
_READS = PgCheckoutReads()
CHANGES = {"pause": "paused", "resume": "resumed", "cancel": "cancelled"}
_WEEKLY = frozenset({Cadence.WEEKLY, Cadence.BIWEEKLY})


def _day_choices(cadence: Cadence) -> list[tuple[str, str]]:
    """The days a giver may move a repeating gift to, for its cadence (DRAFT wording)."""
    if cadence in _WEEKLY:
        return [(str(n), name) for n, name in enumerate(WEEKDAYS, start=1)]
    if cadence is Cadence.MONTHLY:
        return [
            (str(d), f"The {ordinal(d)}" + (" (or a shorter month's last day)" if d > 28 else ""))
            for d in range(1, 32)
        ]
    return [(str(d), f"The {ordinal(d)} and the {ordinal(d + 15)}") for d in range(1, 17)]


def _anchors(cadence: Cadence, raw: str) -> tuple[int | None, int | None, int | None]:
    """The new days chosen (weekday, first day, second day), or ``InvalidInput``."""
    if raw not in {value for value, _ in _day_choices(cadence)}:
        raise InvalidInput("Please choose a day from the list.")
    day = int(raw)
    if cadence in _WEEKLY:
        return day, None, None
    if cadence is Cadence.MONTHLY:
        return None, day, None
    return None, day, day + 15


def _giver(church: Church) -> Principal:
    """The signed-in giver of this church, or "not found"."""
    principal = church.principal
    if principal is None or principal.kind is not PrincipalKind.GIVER:
        raise NotFound("not signed in")
    return principal


def _own(
    request: Request,
    church: Church,
    action: Action,
    kind: ResourceKind,
    owner: GiverId,
    ref: str | None = None,
) -> Decision:
    principal = _giver(church)
    policy = web_of(request).services.tenancy.get_policy(church.conn)
    resource = Resource(kind=kind, tenant_id=church.tenant.id, owner_giver_id=owner, ref=ref)
    decision = decide(principal, action, resource, policy)
    raise_for(decision)
    return decision


def _method_label(method: PaymentMethodRecord) -> str:
    kind = wording.METHOD_KIND[method.kind.value]
    return f"{kind} ending {method.last4}" if method.last4 else kind


@router.get("/c/{slug}/manage")
def manage(request: Request, slug: str) -> Response:
    services = web_of(request).services
    with church_tx(request, slug) as church:
        principal = church.principal
        if principal is None or principal.kind is not PrincipalKind.GIVER:
            return page(
                request,
                "sign_in.html",
                title="Sign in to Manage My Giving",
                church_name=church.tenant.display_name,
                action=church.base + "/sign-in",
            )
        giver_id = cast("GiverId", principal.giver_id)  # a giver principal names its giver
        _own(
            request, church, Action.VIEW_OWN_GIVING, ResourceKind.GIVER_RECORD, giver_id,
            str(giver_id),
        )  # fmt: skip
        funds = {
            f.id: f.name for f in services.ledger.list_funds(church.conn, include_archived=True)
        }
        # R3 F6: what was given under this address but not confirmed as theirs is shown only
        # as a question, and its card or bank account is not offered.
        stands = standing(church.conn, giver_id)
        every_gift = services.ledger.gifts_for_giver(
            church.conn, giver_id, PageRequest(limit=100)
        ).items
        gifts = [g for g in every_gift if stands.shows_gift(g.id, g.schedule_id)]
        every_schedule = services.scheduler.schedules_for_giver(church.conn, giver_id)
        schedules = [s for s in every_schedule if stands.shows_schedule(s.id)]
        methods = [
            m
            for m in services.givers.list_payment_methods(church.conn, giver_id)
            if m.id not in stands.unclaimed_methods
        ]
        asks = _asks(stands, every_gift, every_schedule)
        latest: dict[int, statements_repo.StatementRecord] = {}
        for statement in statements_repo.statements_for_giver(church.conn, giver_id):
            latest[statement.year] = statement
        return page(
            request,
            "manage.html",
            title="Manage My Giving",
            church_name=church.tenant.display_name,
            base=church.base,
            funds={str(k): v for k, v in funds.items()},
            gifts=gifts,
            schedules=schedules,
            asks=asks,
            claim_prompt=wording.CLAIM_PROMPT,
            claim_buttons=wording.CLAIM_BUTTON,
            methods={str(m.id): _method_label(m) for m in methods},
            statements=sorted(latest.values(), key=lambda s: s.year, reverse=True),
            gift_status=wording.GIFT_STATUS,
            schedule_status=wording.SCHEDULE_STATUS,
            frequency=wording.GIFT_FREQUENCY,
            notice=(
                wording.STATEMENT_RESENT
                if request.query_params.get("resent")
                else wording.SAVED
                if request.query_params.get("done")
                else None
            ),
        )


def _schedule(request: Request, church: Church, raw: str) -> ScheduleRow:
    """The giver's own schedule named in the address, or "not found". A repeating gift
    given under the giver's address that they have not confirmed as theirs is "not found"
    too: it cannot be changed, paused or stopped from their page, only confirmed or
    disowned (R3 F6)."""
    _giver(church)
    try:
        schedule_id = ScheduleId(parse_id(raw))
    except InvalidInput:
        raise NotFound("no such schedule") from None
    row = _READS.schedule(church.conn, schedule_id)
    if row is None:
        raise NotFound("no such schedule")
    _own(request, church, Action.MANAGE_OWN_GIVING, ResourceKind.SCHEDULE, row.giver_id, raw)
    if not standing(church.conn, row.giver_id).shows_schedule(row.id):
        raise NotFound("no such schedule")
    return row


def _asks(
    stands: Standing, gifts: Sequence[GiftRecord], schedules: Sequence[GiverSchedule]
) -> list[dict[str, object]]:
    """The "Is this yours?" questions: each unanswered claim, with what was given."""
    by_gift = {g.id: g for g in gifts}
    by_schedule = {s.id: s for s in schedules}
    asks: list[dict[str, object]] = []
    for claim in stands.asks:
        if claim.schedule_id is not None and claim.schedule_id in by_schedule:
            s = by_schedule[claim.schedule_id]
            asks.append({"id": str(claim.id), "fund_id": str(s.fund_id),
                         "amount": s.amount_cents + s.fee_cover_cents,
                         "how": wording.GIFT_FREQUENCY[s.cadence]})  # fmt: skip
        elif claim.gift_id is not None and claim.gift_id in by_gift:
            g = by_gift[claim.gift_id]
            once = wording.GIFT_FREQUENCY["once"]
            asks.append({"id": str(claim.id), "fund_id": str(g.fund_id),
                         "amount": g.total_cents, "how": once})  # fmt: skip
    return asks


def _record(request: Request, church: Church, schedule_id: ScheduleId, change: str) -> None:
    """``schedule.changed`` in the church's record, in this transaction (contract-gaps 84)."""
    services = web_of(request).services
    services.audit(
        church.conn,
        actor=_giver(church),
        action="schedule.changed",
        subject=SubjectRef(kind="schedule", id=str(schedule_id)),
        data={"schedule_id": str(schedule_id), "change": change},
        occurred_at=church.at,
        vault=services.vault,
    )


@router.post("/c/{slug}/manage/schedules/{schedule}/{what}")
def stop_or_pause(
    request: Request, slug: str, schedule: str, what: str, form: CheckedForm
) -> Response:
    """Pause, resume or stop one of the giver's own repeating gifts."""
    del form
    scheduler = web_of(request).services.scheduler
    with church_tx(request, slug) as church:
        if what not in CHANGES:
            raise NotFound("no such change")
        row = _schedule(request, church, schedule)
        act = {
            "pause": scheduler.pause_schedule,
            "resume": scheduler.resume_schedule,
            "cancel": scheduler.cancel_schedule,
        }[what]
        act(church.conn, row.id, at=church.at)
        _record(request, church, row.id, CHANGES[what])
        return see_other(church.base + "/manage?done=1")


def _usable_methods(
    request: Request, church: Church, row: ScheduleRow
) -> list[PaymentMethodRecord]:
    methods = web_of(request).services.givers.list_payment_methods(church.conn, row.giver_id)
    unclaimed = standing(church.conn, row.giver_id).unclaimed_methods
    return [m for m in methods if m.status is PaymentMethodStatus.ACTIVE and m.id not in unclaimed]


def _change_page(
    request: Request,
    church: Church,
    row: ScheduleRow,
    values: dict[str, str],
    problem: str | None = None,
) -> Response:
    settings = web_of(request).services.tenancy.get_settings(church.conn)
    return page(
        request,
        "manage_change.html",
        title="Change a repeating gift",
        church_name=church.tenant.display_name,
        base=church.base,
        schedule_id=str(row.id),
        methods=[(str(m.id), _method_label(m)) for m in _usable_methods(request, church, row)],
        cover_fee=settings.features.cover_fee,
        days=_day_choices(row.cadence),
        values=values,
        problem=problem,
        status_code=200 if problem is None else 400,
    )


@router.get("/c/{slug}/manage/schedules/{schedule}/change")
def change_form(request: Request, slug: str, schedule: str) -> Response:
    with church_tx(request, slug) as church:
        row = _schedule(request, church, schedule)
        values = {"amount": money(row.amount_cents)}  # the one formatter; read back by parse_amount
        return _change_page(request, church, row, values)


def _change(
    request: Request, church: Church, row: ScheduleRow, values: dict[str, str]
) -> ScheduleChange:
    services = web_of(request).services
    amount = parse_amount(values["amount"])
    method = next(
        (m for m in _usable_methods(request, church, row) if str(m.id) == values["method"]), None
    )
    if method is None:
        raise InvalidInput("Please choose one of your saved cards or bank accounts.")
    settings = services.tenancy.get_settings(church.conn)
    if not settings.limits.allows(amount):
        raise InvalidInput(
            "Please give an amount between the smallest and largest the church allows."
        )
    rate = None
    fee = Cents(0)
    if values["cover_fee"] == "yes" and settings.features.cover_fee:
        rate = fee_rate_for(
            method.kind, method.funding, settings.fee_rates,
            services.reconciler.get_rate_check(church.conn),
        )  # fmt: skip
        fee = fee_cover_cents(amount, rate)
    change = ScheduleChange(
        payment_method_id=PaymentMethodId(method.id),
        authorization_id=AuthorizationId(new_uuid()),  # replaced by the one recorded (contract)
        amount_cents=amount,
        fee_cover_cents=fee,
        fee_rate=rate,
        method_kind=method.kind,
    )
    if not values["day"]:
        return change
    weekday, day_1, day_2 = _anchors(row.cadence, values["day"])
    first = services.scheduler.next_date_for_change(
        church.conn, row.id, cadence=row.cadence, anchor_weekday=weekday, anchor_day_1=day_1,
        anchor_day_2=day_2,
    )  # fmt: skip
    return replace(
        change, cadence=row.cadence, start_date=first, anchor_weekday=weekday,
        anchor_day_1=day_1, anchor_day_2=day_2,
    )  # fmt: skip


def _values(form: Form) -> dict[str, str]:
    return {name: form.get(name) for name in ("amount", "method", "cover_fee", "day")}


def _change_review(
    request: Request,
    church: Church,
    row: ScheduleRow,
    values: dict[str, str],
    problem: str | None = None,
) -> Response:
    services = web_of(request).services
    try:
        change = _change(request, church, row, values)
        text = services.checkout.authorization_text_for_change(
            church.conn, row.id, change, at=church.at
        )
    except InvalidInput as exc:
        return _change_page(request, church, row, values, str(exc))
    return page(
        request,
        "manage_change_review.html",
        title="Check your change",
        church_name=church.tenant.display_name,
        base=church.base,
        schedule_id=str(row.id),
        text=text,
        shown=text_sha256(text),
        first_date=None if change.start_date is None else format_date(change.start_date),
        values=values,
        problem=problem,
    )


@router.post("/c/{slug}/manage/schedules/{schedule}/change/review")
def change_review(request: Request, slug: str, schedule: str, form: CheckedForm) -> Response:
    with church_tx(request, slug) as church:
        row = _schedule(request, church, schedule)
        return _change_review(request, church, row, _values(form))


@router.post("/c/{slug}/manage/schedules/{schedule}/change/confirm")
def change_confirm(request: Request, slug: str, schedule: str, form: CheckedForm) -> Response:
    services = web_of(request).services
    values = _values(form)
    try:
        shown = bytes.fromhex(form.get("shown"))
    except ValueError:
        shown = b""
    try:
        with church_tx(request, slug) as church:
            row = _schedule(request, church, schedule)
            change = _change(request, church, row, values)
            recorded = services.checkout.record_change_authorization(
                church.conn, row.id, change, shown_text_sha256=shown, at=church.at
            )
            services.scheduler.change_schedule(
                church.conn, row.id, replace(change, authorization_id=recorded), at=church.at
            )
            _record(request, church, row.id, "terms")
            return see_other(church.base + "/manage?done=1")
    except (Conflict, InvalidInput):
        with church_tx(request, slug) as church:
            row = _schedule(request, church, schedule)
            return _change_review(request, church, row, values, REVIEW_AGAIN)


@router.get("/c/{slug}/manage/statements/{statement}")
def statement(request: Request, slug: str, statement: str) -> Response:
    """The giver's own statement, as kept (sealed) when it was made."""
    services = web_of(request).services
    with church_tx(request, slug) as church:
        found, decision = _own_statement(request, church, statement)
        text = services.statements.open_statement(
            church.conn, found.id, decision=decision, vault=services.vault
        )
        return PlainTextResponse(
            text,
            headers={"content-disposition": f'attachment; filename="statement-{found.year}.txt"'},
        )


def _own_statement(
    request: Request, church: Church, statement: str
) -> tuple[statements_repo.StatementRecord, Decision]:
    """The signed-in giver's own statement and the decision that allows it, or "not
    found" (another giver's statement, an id that is not one)."""
    _giver(church)
    try:
        statement_id = StatementId(parse_id(statement))
    except InvalidInput:
        raise NotFound("no such statement") from None
    found = statements_repo.get_statement(church.conn, statement_id)
    decision = _own(
        request, church, Action.VIEW_OWN_STATEMENTS, ResourceKind.STATEMENT,
        found.giver_id, str(found.id),
    )  # fmt: skip
    return found, decision


@router.post("/c/{slug}/manage/statements/{statement}/resend")
def resend_statement(request: Request, slug: str, statement: str, form: CheckedForm) -> Response:
    """Email the giver another copy of their own statement (the latest version of that
    year), through ``StatementsApi.resend_statement``. Counted first against
    ``STATEMENT_RESEND_PER_GIVER`` (committed, so a refused try still counts); then the
    giver's own decision is asked again and the ``resend_statement`` entry written, whose
    number keys the email, all in one transaction."""
    del form
    web = web_of(request)
    services = web.services
    with church_tx(request, slug) as church:
        found, _ = _own_statement(request, church, statement)
        tenant = church.tenant
    within_limits(web, tenant, (LimitPurpose.STATEMENT_RESEND_PER_GIVER, str(found.giver_id)))
    with church_tx(request, slug) as church:
        found, _ = _own_statement(request, church, statement)
        seq = services.audit(
            church.conn,
            # The record of a re-send always carries its reason (the giver asked for it).
            actor=with_reason(_giver(church), AccessReason.RESEND_STATEMENT),
            action=Action.RESEND_STATEMENT.value,
            subject=SubjectRef(kind="statement", id=str(found.id)),
            data={
                "statement_id": str(found.id),
                "year": found.year,
                "version": found.version,
                "delivery": "email",
            },
            occurred_at=church.at,
            vault=services.vault,
        )
        services.statements.resend_statement(
            church.conn, str(found.id), audit_seq=seq, vault=services.vault, at=church.at
        )
        return see_other(church.base + "/manage?resent=1")
