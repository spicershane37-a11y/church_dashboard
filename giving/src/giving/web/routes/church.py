# SPDX-License-Identifier: AGPL-3.0-or-later
"""Church screens: home, the set-up checklist, settings and policy, the off switch, the
church's status, its processor account and its funds (PLAN part 2; contract-gaps 60).

Everything here is behind ``MANAGE_SETTINGS`` (officers, fresh code) except home, which only
shows the menu. The changes go through P01's ``ChurchAdmin``, which decides and audits each
one itself (``settings.update``, ``switch.church``, ``church.status``, ``processor.connect``);
funds through the ledger after ``authz.decide`` allows ``MANAGE_FUNDS``, audited here
(``manage_funds``). Activating the processor account probes the key with **no transaction
open** (R5): that route ends its own transaction before calling
``ChurchAdmin.activate_processor``.

A policy change that widens who sees names, grants roles or exports, turns the reviewer on, or
lowers the small-group threshold needs a second officer (``authz.check_policy_change``). Such
a change is **proposed** (``ChurchAdmin.propose_policy``: written to the record, every officer
alerted) and shown on the settings page until a different officer approves it with a fresh
code, any officer withdraws it, or it lapses after ``PROPOSAL_LIFETIME``
(build-notes/screens.md item 1). The officer who proposed it never sees an approve button,
and ``ChurchAdmin.approve_policy`` refuses them anyway.
"""

from __future__ import annotations

import hmac
from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING, Final, cast
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import Response

from giving.authz import describe_policy_change
from giving.checkout.wording import format_date
from giving.contracts.audit import SubjectRef
from giving.contracts.authz import (
    Action,
    ChurchPolicy,
    Principal,
    PrincipalKind,
    ResourceKind,
    Role,
    TotalsCadence,
)
from giving.contracts.email import invite_cancel_mac
from giving.contracts.provider import key_is_live
from giving.contracts.settings import ChurchProfile, Limits
from giving.contracts.states import ProcessorName, ProviderMode, TenantStatus
from giving.core.errors import Conflict, InvalidInput, NotFound, PermissionDenied
from giving.core.ids import FundId, ProviderAccountId, UserId, parse_id
from giving.ops.trial import PRACTICE_KEY, PRACTICE_SECRET
from giving.providers.keys import KeyRefused, refuse_live
from giving.tenancy import SWITCH_OFF_WORDING
from giving.tenancy.admin import NOT_ELIGIBLE, PROPOSER_CANNOT_APPROVE, ChurchChange, PolicyProposal
from giving.web import wording
from giving.web.context import Church, church_tx, page, see_other, web_of
from giving.web.money import parse_amount
from giving.web.routes.officer import CheckedForm, allow, user

if TYPE_CHECKING:
    from giving.web.forms import Form

router = APIRouter()
STEP_UP: Final = "step_up_required"


@router.get("/c/{slug}/church")
def home(request: Request, slug: str) -> Response:
    with church_tx(request, slug) as church:
        principal = user(church)
        return page(
            request,
            "church_home.html",
            title="Church giving",
            church_name=church.tenant.display_name,
            base=church.base,
            roles=sorted(r.value for r in principal.roles),
            notice=wording.SAVED if request.query_params.get("done") else None,
        )


def _checklist(request: Request, church: Church) -> list[tuple[str, bool]]:
    services = web_of(request).services
    settings = services.tenancy.get_settings(church.conn)
    accounts = services.accounts.account_statuses(church.conn)
    people = services.roles.church_users(church.conn, at=church.at)
    return [
        ("The church's details are complete", settings.profile.is_complete()),
        ("A payment account is connected and checked", any(a.status == "active" for a in accounts)),
        (
            "At least one officer has signed in",
            any(p.status == "active" and Role.OFFICER in p.roles for p in people),
        ),
        ("The church is open for giving", church.tenant.status is TenantStatus.ACTIVE),
        ("Giving is switched on", settings.giving_enabled),
    ]


def _settings_page(
    request: Request, church: Church, *, problem: str | None = None, notice: str | None = None
) -> Response:
    services = web_of(request).services
    settings = services.tenancy.get_settings(church.conn)
    pending = services.church_admin.pending_policy(church.conn, at=church.at)
    changes = services.church_admin.open_changes(church.conn, at=church.at)
    return page(
        request,
        "church_settings.html",
        changes=[_change_view(church, change) for change in changes],
        changing={change.account_id for change in changes if change.account_id is not None},
        proposal=None if pending is None else _proposal_view(church, settings.policy, pending),
        export_officer=Action.EXPORT_CHURCH_DATA in settings.policy.permissions(Role.OFFICER),
        export_steward=Action.EXPORT_CHURCH_DATA in settings.policy.permissions(Role.STEWARD),
        title="Settings and set-up",
        church_name=church.tenant.display_name,
        base=church.base,
        checklist=_checklist(request, church),
        settings=settings,
        status=church.tenant.status.value,
        accounts=services.accounts.account_statuses(church.conn),
        funds=services.ledger.list_funds(church.conn, include_archived=True),
        switch_wording=SWITCH_OFF_WORDING,
        practice=web_of(request).settings.trial,
        practice_key=PRACTICE_KEY,
        practice_secret=PRACTICE_SECRET,
        problem=problem,
        notice=notice or (wording.SAVED if request.query_params.get("done") else None),
        status_code=200 if problem is None else 400,
    )


@router.get("/c/{slug}/church/settings")
def settings_page(request: Request, slug: str) -> Response:
    with church_tx(request, slug) as church:
        allow(request, church, Action.MANAGE_SETTINGS, ResourceKind.SETTINGS)
        return _settings_page(request, church)


def _saved(church: Church) -> Response:
    return see_other(church.base + "/church/settings?done=1")


def _profile(form: Form) -> ChurchProfile:
    def text(name: str) -> str | None:
        return form.get(name) or None

    lines = tuple(line.strip() for line in form.raw("address").splitlines() if line.strip())
    return ChurchProfile(
        legal_name=text("legal_name"),
        address_lines=lines,
        phone=text("phone"),
        contact_email=text("contact_email"),
        tax_id=text("tax_id"),
        website=text("website"),
        display_name=text("display_name"),
    )


def _policy(current: ChurchPolicy, form: Form) -> ChurchPolicy:
    try:
        threshold = int(form.get("threshold"))
        signoffs = int(form.get("signoffs"))
    except ValueError as exc:
        raise InvalidInput("whole numbers") from exc
    widen = dict(current.widen)
    for role, field in ((Role.OFFICER, "export_officer"), (Role.STEWARD, "export_steward")):
        held = set(widen.get(role, frozenset()))
        if form.get(field) == "yes":
            held.add(Action.EXPORT_CHURCH_DATA)
        else:
            held.discard(Action.EXPORT_CHURCH_DATA)
        widen[role] = frozenset(held)
    asked = form.get("cadence")
    try:
        cadence = TotalsCadence(asked) if asked else current.totals_cadence
    except ValueError as exc:
        raise InvalidInput("no such cadence") from exc
    return replace(
        current,
        widen={role: actions for role, actions in widen.items() if actions},
        small_group_threshold=threshold,
        signoffs_required=signoffs,
        reviewer_enabled=form.get("reviewer") == "yes",
        totals_cadence=cadence,
    )


def _describe(before: ChurchPolicy, after: ChurchPolicy) -> list[str]:
    """A proposed change in plain words: each choice that differs, and each role newly
    allowed something sensitive."""
    lines = []
    for name, words in wording.POLICY_WORDS.items():
        was, now = getattr(before, name), getattr(after, name)
        if was != now:
            lines.append(f"{words}: from {_value(was)} to {_value(now)}")
    for role, action in sorted(describe_policy_change(before, after).widened):
        what = wording.ACTION_WORDS.get(action.value, action.value.replace("_", " "))
        lines.append(f"{wording.ROLE_WORDS[role.value]} may {what}")
    return lines


def _value(value: object) -> str:
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, TotalsCadence):
        return wording.CADENCE_WORDS[value.value]
    return str(value)


def _proposal_view(
    church: Church, current: ChurchPolicy, proposal: PolicyProposal
) -> dict[str, object]:
    principal = church.principal
    mine = principal is not None and principal.user_id == proposal.proposed_by
    return {
        "seq": proposal.seq,
        "lines": _describe(current, proposal.policy),
        "mine": mine,
        "proposed_on": proposal.proposed_at.date(),
        "lapses_on": proposal.expires_at.date(),
        "waits": proposal.mode == "wait",
        "effective_on": None if proposal.effective_at is None else proposal.effective_at.date(),
    }


def _change_view(church: Church, change: ChurchChange) -> dict[str, object]:
    """One open change to where the money goes, to the contact address or to the officers,
    in plain words."""
    principal = church.principal
    mine = principal is not None and principal.user_id == change.proposed_by
    account = change.kind == "processor_account"
    title = wording.ACCOUNT_CHANGE_TITLE if account else wording.CONTACT_CHANGE_TITLE
    what = (
        wording.ACCOUNT_CHANGE_WHAT.format(account=change.account_id)
        if account
        else wording.CONTACT_CHANGE_WHAT.format(address=change.contact_email)
    )
    if change.kind in {"officer_removal", "officer_reset"}:
        title = wording.REMOVAL_TITLE
        verb = {
            "disable": "disable",
            "reset": "reset the authenticator of",
        }.get(change.removal or "", "take the officer role from")
        what = wording.REMOVAL_WHAT.format(what=verb, user=change.subject_user)
        when = wording.REMOVAL_WHEN.format(day=_day(change.effective_at))
    elif change.status == "approved":
        when = wording.CHANGE_APPROVED_WHEN.format(day=_day(change.effective_at))
    elif change.mode == "wait":
        when = wording.CHANGE_WAITS_WHEN.format(day=_day(change.effective_at))
    elif mine:
        when = wording.CHANGE_YOURS_WHEN.format(day=_day(change.expires_at))
    else:
        when = wording.CHANGE_NEEDS_SECOND_WHEN.format(day=_day(change.expires_at))
    return {
        "id": str(change.id),
        "title": title,
        "what": what,
        "when": when,
        "can_approve": change.status == "pending" and change.mode == "two_officer" and not mine,
    }


def _day(when: datetime | None) -> str:
    """A change's date (every date shown here is set for the change's state)."""
    return format_date(cast("datetime", when).date())


def _change_profile(request: Request, church: Church, profile: ChurchProfile) -> Response:
    """Save the church's details. A contact address already set changes only by the change
    rules (fix A item 2: a second officer or a 7-day wait, the old address told): the other
    details are saved and the new address proposed."""
    admin = web_of(request).services.church_admin
    actor = user(church)
    old = web_of(request).services.tenancy.get_profile(church.conn).contact_email
    if old is None or profile.contact_email == old:
        admin.change_settings(church.conn, actor, at=church.at, profile=profile)
        return _saved(church)
    new = profile.contact_email
    with church.conn.transaction():  # the right is checked first; a refusal undoes the save
        admin.change_settings(
            church.conn, actor, at=church.at, profile=replace(profile, contact_email=old)
        )
        if new is None:
            raise InvalidInput("the contact address cannot be removed")
    try:
        with church.conn.transaction():
            admin.propose_contact(church.conn, actor, new, at=church.at)
    except Conflict:
        return _settings_page(request, church, problem=wording.CHANGE_WAITING)
    return _settings_page(request, church, notice=wording.CONTACT_PROPOSED)


@router.post("/c/{slug}/church/settings/{part}")
def change_settings(request: Request, slug: str, part: str, form: CheckedForm) -> Response:
    """``profile``, ``limits`` or ``policy``, through ``ChurchAdmin.change_settings``."""
    admin = web_of(request).services.church_admin
    tenancy = web_of(request).services.tenancy
    with church_tx(request, slug) as church:
        actor = user(church)
        try:
            if part == "profile":
                return _change_profile(request, church, _profile(form))
            if part == "limits":
                limits = Limits(
                    min_gift_cents=parse_amount(form.get("min")),
                    max_gift_cents=parse_amount(form.get("max")),
                    daily_run_ceiling_cents=parse_amount(form.get("ceiling")),
                )
                admin.change_settings(church.conn, actor, at=church.at, limits=limits)
            elif part == "policy":
                current = tenancy.get_policy(church.conn)
                policy = _policy(current, form)
                if describe_policy_change(current, policy).needs_second_officer:
                    try:
                        made = admin.propose_policy(church.conn, actor, policy, at=church.at)
                    except Conflict:
                        return _settings_page(request, church, problem=wording.PROPOSAL_WAITING)
                    waits = made.mode == "wait"
                    notice = wording.PROPOSED_WAITS if waits else wording.PROPOSED
                    return _settings_page(request, church, notice=notice)
                admin.change_settings(church.conn, actor, at=church.at, policy=policy)
            else:
                raise NotFound("no such settings")
        except InvalidInput:
            return _settings_page(request, church, problem=wording.REFUSED_CHANGE)
        return _saved(church)


@router.post("/c/{slug}/church/settings/proposals/{seq}/{what}")
def decide_proposal(
    request: Request, slug: str, seq: str, what: str, form: CheckedForm
) -> Response:
    """A second officer approves a proposed policy change, or any officer withdraws it
    (``ChurchAdmin.approve_policy``, ``withdraw_policy``; both need a fresh code)."""
    del form
    admin = web_of(request).services.church_admin
    if what not in {"approve", "withdraw"} or not seq.isdigit():
        raise NotFound("no such proposal")
    with church_tx(request, slug) as church:
        actor = user(church)
        try:
            if what == "approve":
                admin.approve_policy(church.conn, actor, int(seq), at=church.at)
                notice = wording.PROPOSAL_APPROVED
            else:
                admin.withdraw_policy(church.conn, actor, int(seq), at=church.at)
                notice = wording.PROPOSAL_WITHDRAWN
        except Conflict:
            return _settings_page(request, church, problem=wording.PROPOSAL_REFUSED)
        except PermissionDenied as exc:
            if str(exc) == NOT_ELIGIBLE:
                return _settings_page(request, church, problem=wording.NOT_ELIGIBLE)
            if str(exc) != PROPOSER_CANNOT_APPROVE:
                raise
            return _settings_page(request, church, problem=wording.OWN_PROPOSAL)
        return _settings_page(request, church, notice=notice)


@router.post("/c/{slug}/church/changes/{change}/{what}")
def decide_change(
    request: Request, slug: str, change: str, what: str, form: CheckedForm
) -> Response:
    """A second, eligible officer approves a change to where the money goes or to the
    contact address; any officer cancels one (``ChurchAdmin.approve_change``,
    ``cancel_change``; both need a fresh code and are recorded; everyone is told)."""
    del form
    admin = web_of(request).services.church_admin
    if what not in {"approve", "cancel"}:
        raise NotFound("no such change")
    try:
        change_id = UUID(change)
    except ValueError:
        raise NotFound("no such change") from None
    with church_tx(request, slug) as church:
        actor = user(church)
        try:
            if what == "approve":
                admin.approve_change(church.conn, actor, change_id, at=church.at)
                notice = wording.CHANGE_APPROVED
            else:
                admin.cancel_change(church.conn, actor, change_id, at=church.at)
                notice = wording.CHANGE_CANCELLED
        except Conflict:
            return _settings_page(request, church, problem=wording.CHANGE_REFUSED)
        except PermissionDenied as exc:
            if str(exc) == NOT_ELIGIBLE:
                return _settings_page(request, church, problem=wording.NOT_ELIGIBLE)
            if str(exc) != PROPOSER_CANNOT_APPROVE:
                raise
            return _settings_page(request, church, problem=wording.OWN_PROPOSAL)
        return _settings_page(request, church, notice=notice)


@router.get("/c/{slug}/church/switches")
def switches_page(request: Request, slug: str) -> Response:
    """The off switches: the church's own (giving, repeating gifts, its mail), which officers
    turn here, and the service-wide ones, shown only: those are the operator's, from the
    command line (``python -m giving switch global ...``), never from a church screen (S21)."""
    services = web_of(request).services
    with church_tx(request, slug) as church:
        allow(request, church, Action.OPERATE_SWITCHES, ResourceKind.SWITCH)
        return page(
            request,
            "church_switches.html",
            title="Off switches",
            church_name=church.tenant.display_name,
            base=church.base,
            settings=services.tenancy.get_settings(church.conn),
            service=services.tenancy.switches(church.conn),
            switch_wording=SWITCH_OFF_WORDING,
            notice=wording.SAVED if request.query_params.get("done") else None,
        )


@router.post("/c/{slug}/church/switches")
def switches(request: Request, slug: str, form: CheckedForm) -> Response:
    """The church's own off switch, "pause all repeating gifts" and "send no mail" (S21).
    ``ChurchAdmin`` decides ``OPERATE_SWITCHES`` and writes ``switch.church``. A form without
    the mail field leaves the mail switch as it is."""
    admin = web_of(request).services.church_admin
    with church_tx(request, slug) as church:
        mail = form.get("mail")
        admin.set_church_switches(
            church.conn,
            user(church),
            at=church.at,
            giving_enabled=form.get("giving") == "on",
            recurring_paused=form.get("recurring") == "paused",
            mail_paused=(mail == "paused") if mail else None,
        )
        return see_other(church.base + "/church/switches?done=1")


@router.post("/c/{slug}/church/status")
def status(request: Request, slug: str, form: CheckedForm) -> Response:
    """Open the church for giving, or step back to setting up (contract-gaps 60)."""
    admin = web_of(request).services.church_admin
    with church_tx(request, slug) as church:
        target = TenantStatus.ACTIVE if form.get("status") == "active" else TenantStatus.PENDING
        try:
            admin.set_church_status(church.conn, user(church), target, at=church.at)
        except Conflict:
            return _settings_page(request, church, problem=wording.REFUSED_CHANGE)
        return _saved(church)


_PROCESSOR_REFUSED = (
    "That processor cannot be used here. In practice mode only the pretend processor works;"
    " otherwise only a real processor's test key."
)


@router.post("/c/{slug}/church/processor")
def add_processor(request: Request, slug: str, form: CheckedForm) -> Response:
    """Step 1: the restricted key, sealed by the providers package; the address to register."""
    admin = web_of(request).services.church_admin
    with church_tx(request, slug) as church:
        try:
            processor = ProcessorName(form.get("processor") or "stripe")
            mode = ProviderMode(form.get("mode") or "test")
            # Before anything else, so even a full-power live key gets the plain reason.
            refuse_live(live=key_is_live(form.get("key")) or mode is ProviderMode.LIVE)
            # The pretend processor in practice mode only, and only it (ops.trial).
            if processor not in web_of(request).settings.processors_allowed:
                return _settings_page(request, church, problem=_PROCESSOR_REFUSED)
            added = admin.add_processor(
                church.conn, user(church), processor=processor, mode=mode,
                api_key=form.get("key"), at=church.at,
            )  # fmt: skip
        except KeyRefused as exc:  # its own words: why, never the key (R4 finding 27)
            return _settings_page(request, church, problem=f"{exc}")
        except (ValueError, InvalidInput):
            return _settings_page(request, church, problem=wording.REFUSED_CHANGE)
        address = web_of(request).settings.public_base_url + added.webhook_path
        return _settings_page(
            request, church, notice=f"Saved. Register this address with the processor: {address}"
        )


def _account(raw: str) -> ProviderAccountId:
    try:
        return ProviderAccountId(parse_id(raw))
    except InvalidInput:
        raise NotFound("no such account") from None


@router.post("/c/{slug}/church/processor/{account}/secret")
def processor_secret(request: Request, slug: str, account: str, form: CheckedForm) -> Response:
    """Step 2: the signing secret the processor showed for the registered address."""
    admin = web_of(request).services.church_admin
    with church_tx(request, slug) as church:
        try:
            admin.set_processor_webhook_secret(
                church.conn, user(church), _account(account), webhook_secret=form.get("secret"),
                at=church.at,
            )  # fmt: skip
        except (InvalidInput, Conflict):
            return _settings_page(request, church, problem=wording.REFUSED_CHANGE)
        return _saved(church)


@router.post("/c/{slug}/church/processor/{account}/activate")
def processor_activate(request: Request, slug: str, account: str, form: CheckedForm) -> Response:
    """Step 3: probe the key (no transaction open, R5) and use it only if it is safe."""
    del form
    web = web_of(request)
    account_id = _account(account)
    with church_tx(request, slug) as church:
        actor = user(church)
        tenant = church.tenant
    try:
        connected = web.services.church_admin.activate_processor(
            web.services.pool, tenant.id, actor, account_id, at=web.now()
        )
    except Conflict:
        with church_tx(request, slug) as church:
            return _settings_page(request, church, problem=wording.CHANGE_WAITING)
    with church_tx(request, slug) as church:
        if connected.state == "unusable":
            return _settings_page(
                request,
                church,
                problem="That key can do more than take gifts, so it was not used. Please make"
                " a restricted key that can only take gifts.",
            )
        if connected.state == "proposed":
            return _settings_page(request, church, notice=wording.ACCOUNT_PROPOSED)
        return _saved(church)


@router.get("/c/{slug}/church/invite/{person}/{proof}")
def invite_cancel_page(request: Request, slug: str, person: str, proof: str) -> Response:
    """The page the church's contact address reaches from the operator's notice that an
    officer is being added (fix A item 3): a button, so a mail scanner that fetches the
    address cancels nothing. No sign-in: the church has no active officer to sign in."""
    with church_tx(request, slug) as church:
        _invite(request, church, person, proof)
        return page(
            request, "invite_cancel.html", title=wording.INVITE_CANCEL_TITLE,
            church_name=church.tenant.display_name, action=request.url.path,
            words=wording.INVITE_CANCEL,
        )  # fmt: skip


@router.post("/c/{slug}/church/invite/{person}/{proof}")
def invite_cancel(
    request: Request, slug: str, person: str, proof: str, form: CheckedForm
) -> Response:
    """Cancel the operator's officer grant while it has not taken effect: removed through
    ``role_remove`` (``role.grant_cancelled``), by the church's contact address (recorded as
    the ``contact`` actor). After it took effect, nothing is done."""
    del form
    services = web_of(request).services
    with church_tx(request, slug) as church:
        user_id = _invite(request, church, person, proof)
        pending = {
            g.user_id
            for g in services.roles.pending_grants(church.conn, at=church.at)
            if g.role is Role.OFFICER
        }
        words = wording.INVITE_NOTHING
        if user_id in pending:
            contact = Principal(
                kind=PrincipalKind.SYSTEM, tenant_id=church.tenant.id, label="contact"
            )
            services.roles.remove_role(church.conn, user_id, Role.OFFICER, by=contact,
                                       at=church.at)  # fmt: skip
            words = wording.INVITE_CANCELLED
        return page(
            request, "invite_cancel.html", title=wording.INVITE_CANCEL_TITLE,
            church_name=church.tenant.display_name, action=None, words=words,
        )  # fmt: skip


def _invite(request: Request, church: Church, person: str, proof: str) -> UserId:
    """The church user the link names, if its proof is the service's own (constant time);
    anything else is "not found"."""
    vault = web_of(request).services.vault
    try:
        user_id = UserId(parse_id(person))
    except InvalidInput:
        raise NotFound("no such link") from None
    expected = invite_cancel_mac(vault, church.tenant.id, str(user_id))
    if not hmac.compare_digest(expected.encode(), proof.encode()):
        raise NotFound("no such link")
    return user_id


@router.post("/c/{slug}/church/funds")
def add_fund(request: Request, slug: str, form: CheckedForm) -> Response:
    services = web_of(request).services
    with church_tx(request, slug) as church:
        allow(request, church, Action.MANAGE_FUNDS, ResourceKind.FUND)
        try:
            fund_id = services.ledger.create_fund(
                church.conn, name=form.get("name"), description=None, at=church.at
            )
        except (InvalidInput, Conflict):
            return _settings_page(request, church, problem=wording.REFUSED_CHANGE)
        _fund_audit(request, church, fund_id, "created")
        return _saved(church)


@router.post("/c/{slug}/church/funds/{fund}/archive")
def archive_fund(request: Request, slug: str, fund: str, form: CheckedForm) -> Response:
    del form
    services = web_of(request).services
    with church_tx(request, slug) as church:
        allow(request, church, Action.MANAGE_FUNDS, ResourceKind.FUND, ref=fund)
        try:
            fund_id = FundId(parse_id(fund))
        except InvalidInput:
            raise NotFound("no such fund") from None
        # Decision 34: asked first so the officer gets words, not an error page; the ledger
        # refuses it too (LedgerApi.archive_fund), under its lock.
        # The answer tells the officer whether anyone gives to the fund every month, so each
        # refusal is written to the record (hardening fix A item 9, review R3 F10).
        if services.ledger.fund_has_live_schedules(church.conn, fund_id):
            _fund_audit(request, church, fund_id, "close_refused")
            return _settings_page(request, church, problem=wording.FUND_STILL_GIVEN_TO)
        try:
            with church.conn.transaction():
                services.ledger.archive_fund(church.conn, fund_id, at=church.at)
        except Conflict:  # a repeating gift was set up on it meanwhile (fix-round-2 C7)
            _fund_audit(request, church, fund_id, "close_refused")
            return _settings_page(request, church, problem=wording.FUND_STILL_GIVEN_TO)
        _fund_audit(request, church, fund_id, "archived")
        return _saved(church)


def _fund_audit(request: Request, church: Church, fund_id: FundId, change: str) -> None:
    services = web_of(request).services
    services.audit(
        church.conn,
        actor=user(church),
        action="manage_funds",
        subject=SubjectRef(kind="fund", id=str(fund_id)),
        data={"fund_id": str(fund_id), "change": change},
        occurred_at=church.at,
        vault=services.vault,
    )
