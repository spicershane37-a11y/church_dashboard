# SPDX-License-Identifier: AGPL-3.0-or-later
"""Church screens about people and the record of who did what.

* **People and roles** (``.../church/people``, ``MANAGE_USERS`` with a fresh code): invite a
  person (``AuthApi.invite_user``, audited ``manage_users``) with a first role; grant and
  remove roles through ``RolesApi`` (whose database functions write ``role.granted``,
  ``role.removed`` and ``role.grant_cancelled`` themselves). A steward role takes effect 24
  hours after another officer grants it, every officer is emailed, and any officer may cancel
  it before then (decision 16): the pending grant is shown with a cancel button. Reset a lost
  authenticator (``reset_authenticator``, which audits) and disable a person for good
  (``disable_user``, audited here).
* **The steward's look-up** (``.../church/look-up``): one giver's name and email through
  ``Guard.look_up_giver``, steward only, with a reason and a fresh code; the look is written
  to the record and committed **before** the name is opened (decision 15).
* **The record** (``.../church/audit``): ``Guard.view_audit_log``, a page at a time, giver ids
  hidden from those who may not see them; the download (``.../church/audit/export``) through
  ``Guard.export_audit_log``, with a reason; both logged before anything is read.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Final

from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse, Response

from giving.audit import chain_head, last_digest_head
from giving.authz import with_reason
from giving.contracts.audit import SubjectRef
from giving.contracts.authz import Action, ResourceKind, Role
from giving.contracts.ratelimit import LimitPurpose
from giving.core.errors import Conflict, InvalidInput, NotFound, PermissionDenied
from giving.core.ids import GiverId, StatementId, UserId, parse_id
from giving.notify import repository as statements_repo
from giving.web import wording
from giving.web.context import Church, church_tx, page, see_other, web_of, within_limits
from giving.web.routes.officer import REASONS, CheckedForm, allow, reason_of, require, user

router = APIRouter()
GRANTABLE: Final = tuple(role.value for role in Role if role is not Role.GIVER)


@dataclass(frozen=True, slots=True)
class Person:
    """One row of the people screen: a church user's id, name, status and roles."""

    id: str
    name: str
    status: str
    roles: tuple[str, ...]
    pending: tuple[tuple[str, datetime], ...]


def _people(request: Request, church: Church) -> list[Person]:
    """The church's users with their names, through a decided and audited read (join note
    item 7): ``Guard.require`` decides ``MANAGE_USERS`` (a refusal logged) and writes
    ``manage_users`` (``change`` ``listed``) before ``AuthApi.user_names`` checks that
    decision and opens the names. Roles and statuses come from ``RolesApi.church_users``."""
    services = web_of(request).services
    decision = require(request, church, Action.MANAGE_USERS, ResourceKind.USER,
                       data={"change": "listed"})  # fmt: skip
    names = services.auth.user_names(church.conn, decision=decision, vault=services.vault)
    return [
        Person(
            id=str(u.user_id),
            name=names.get(u.user_id, ""),
            status=u.status,
            roles=tuple(r.value for r in u.roles),
            pending=tuple((r.value, when) for r, when in u.pending),
        )
        for u in services.roles.church_users(church.conn, at=church.at)
    ]


def _people_page(
    request: Request, church: Church, *, problem: str | None = None, notice: str | None = None
) -> Response:
    return page(
        request,
        "church_people.html",
        title="People and roles",
        church_name=church.tenant.display_name,
        base=church.base,
        people=_people(request, church),
        roles=GRANTABLE,
        me=str(user(church).user_id),
        problem=problem,
        notice=notice or (wording.SAVED if request.query_params.get("done") else None),
        status_code=200 if problem is None else 400,
    )


@router.get("/c/{slug}/church/people")
def people(request: Request, slug: str) -> Response:
    with church_tx(request, slug) as church:
        return _people_page(request, church)


def _person(raw: str) -> UserId:
    try:
        return UserId(parse_id(raw))
    except InvalidInput:
        raise NotFound("no such person") from None


def _role(raw: str) -> Role:
    if raw not in GRANTABLE:
        raise InvalidInput("not a church role")
    return Role(raw)


def _record(request: Request, church: Church, user_id: UserId, change: str) -> None:
    services = web_of(request).services
    services.audit(
        church.conn,
        actor=user(church),
        action="manage_users",
        subject=SubjectRef(kind="user", id=str(user_id)),
        data={"user_id": str(user_id), "change": change},
        occurred_at=church.at,
        vault=services.vault,
    )


@router.post("/c/{slug}/church/people")
def invite(request: Request, slug: str, form: CheckedForm) -> Response:
    """A new person, with a first role. They then ask for a sign-in link themselves."""
    services = web_of(request).services
    with church_tx(request, slug) as church:
        allow(request, church, Action.MANAGE_USERS, ResourceKind.USER)
        try:
            role = _role(form.get("role"))
            with church.conn.transaction():
                user_id = services.auth.invite_user(
                    church.conn, name=form.get("name"), email=form.get("email"),
                    vault=services.vault, at=church.at,
                )  # fmt: skip
                services.roles.grant_role(church.conn, user_id, role, by=user(church), at=church.at)
                _record(request, church, user_id, "invited")
        except (InvalidInput, Conflict, PermissionDenied):
            return _people_page(request, church, problem=wording.REFUSED_CHANGE)
        return see_other(church.base + "/church/people?done=1")


@router.post("/c/{slug}/church/people/{person}/{what}")
def change_person(
    request: Request, slug: str, person: str, what: str, form: CheckedForm
) -> Response:
    """``grant``, ``remove`` (also cancels a grant not yet in effect), ``reset`` (a lost
    authenticator) or ``disable`` (for good)."""
    services = web_of(request).services
    with church_tx(request, slug) as church:
        if what not in {"grant", "remove", "reset", "disable"}:
            raise NotFound("no such change")
        allow(request, church, Action.MANAGE_USERS, ResourceKind.USER, ref=person)
        user_id = _person(person)
        actor = user(church)
        notice = None
        try:
            with church.conn.transaction():
                removal = _officer_removal(request, church, user_id, what, form)
                if removal is not None:
                    notice = _remove_officer(request, church, user_id, removal)
                elif what == "grant":
                    services.roles.grant_role(
                        church.conn, user_id, _role(form.get("role")), by=actor, at=church.at
                    )
                elif what == "remove":
                    services.roles.remove_role(
                        church.conn, user_id, _role(form.get("role")), by=actor, at=church.at
                    )
                elif what == "reset":
                    services.auth.reset_authenticator(church.conn, user_id, by=actor, at=church.at)
                else:
                    services.auth.disable_user(church.conn, user_id, at=church.at)
                    _record(request, church, user_id, "disabled")
        except NotFound:
            return _people_page(request, church, problem=wording.WRONG_PERSON)
        except (InvalidInput, Conflict, PermissionDenied):
            return _people_page(request, church, problem=wording.REFUSED_CHANGE)
        if notice is not None:
            return _people_page(request, church, notice=notice)
        return see_other(church.base + "/church/people?done=1")


def _officer_removal(
    request: Request, church: Church, user_id: UserId, what: str, form: CheckedForm
) -> str | None:
    """Whether this asks to disable an officer in effect (``disable``) or to take the
    officer role from one (``remove_role``): those go through the change rules (CONFIRM
    N2), and resetting an officer's authenticator (``reset``, CONFIRM-2 X3). ``None`` for
    anything else."""
    if what not in {"remove", "disable", "reset"}:
        return None
    if what == "remove" and form.get("role") != Role.OFFICER.value:
        return None
    roles = web_of(request).services.roles.roles_of(church.conn, user_id, at=church.at)
    if Role.OFFICER not in roles:
        return None
    return {"disable": "disable", "reset": "reset"}.get(what, "remove_role")


def _remove_officer(request: Request, church: Church, user_id: UserId, removal: str) -> str:
    """Another officer: proposed, 24 hours after everyone is told, cancellable by any officer
    and by the stop link. The officer themselves: at once, and everyone is told."""
    admin = web_of(request).services.church_admin
    actor = user(church)
    if removal == "reset":
        # CONFIRM-2 X3: resetting another officer's authenticator is a change like a
        # removal (24 hours, everyone told, stoppable); one's own is refused there.
        admin.reset_officer(church.conn, actor, user_id, at=church.at)
        return wording.RESET_PROPOSED
    if actor.user_id == user_id:
        admin.leave(church.conn, actor, removal, at=church.at)
        if removal == "disable":
            _record(request, church, user_id, "disabled")
        return wording.LEFT
    admin.remove_officer(church.conn, actor, user_id, removal, at=church.at)
    return wording.REMOVAL_PROPOSED


# --- The steward's look-up -------------------------------------------------------------------


@router.get("/c/{slug}/church/look-up")
def look_up_form(request: Request, slug: str) -> Response:
    with church_tx(request, slug) as church:
        user(church)
        return page(
            request, "church_look_up.html", title="Open one giver's record",
            church_name=church.tenant.display_name, base=church.base, reasons=REASONS,
        )  # fmt: skip


@router.post("/c/{slug}/church/look-up")
def look_up(request: Request, slug: str, form: CheckedForm) -> Response:
    services = web_of(request).services
    with church_tx(request, slug) as church:
        principal = user(church)
        try:
            giver_id = GiverId(parse_id(form.get("giver")))
        except InvalidInput:
            raise NotFound("no such giver") from None
        code, note = reason_of(form)
        identity = services.guard.look_up_giver(
            church.conn, with_reason(principal, code, note), giver_id,
            services.tenancy.get_policy(church.conn), at=church.at,
        )  # fmt: skip
        statements: dict[int, statements_repo.StatementRecord] = {}
        for found in statements_repo.statements_for_giver(church.conn, giver_id):
            statements[found.year] = found  # the latest version of each year
        return page(
            request, "church_look_up.html", title="One giver's record",
            church_name=church.tenant.display_name, base=church.base, reasons=REASONS,
            identity=identity, giver_id=str(giver_id),
            statements=sorted(statements.values(), key=lambda st: st.year, reverse=True),
        )  # fmt: skip


@router.post("/c/{slug}/church/look-up/{giver}/statements/{statement}/resend")
def steward_resend(
    request: Request, slug: str, giver: str, statement: str, form: CheckedForm
) -> Response:
    """The steward emails a giver another copy of a statement, from the giver's record
    opened through the logged look-up (``RESEND_STATEMENT``: reason, fresh code). Counted
    first, per steward and per giver (committed); then ``Guard.resend_statement`` decides
    on that very statement of that giver and writes the entry that keys the email."""
    web = web_of(request)
    services = web.services
    try:
        giver_id = GiverId(parse_id(giver))
        statement_id = StatementId(parse_id(statement))
    except InvalidInput:
        raise NotFound("no such statement") from None
    with church_tx(request, slug) as church:
        principal = user(church)
        tenant = church.tenant
    within_limits(
        web,
        tenant,
        (LimitPurpose.STATEMENT_RESEND_PER_USER, str(principal.user_id)),
        (LimitPurpose.STATEMENT_RESEND_PER_GIVER, str(giver_id)),
    )
    with church_tx(request, slug) as church:
        principal = user(church)
        found = statements_repo.get_statement(church.conn, statement_id)
        if found.giver_id != giver_id:
            raise NotFound("no such statement")
        code, note = reason_of(form)
        seq = services.guard.resend_statement(
            church.conn, with_reason(principal, code, note), statement_id=str(found.id),
            giver_id=giver_id, policy=services.tenancy.get_policy(church.conn), at=church.at,
            data={"statement_id": str(found.id), "year": found.year,
                  "version": found.version, "delivery": "email"},
        )  # fmt: skip
        services.statements.resend_statement(
            church.conn, str(found.id), audit_seq=seq, vault=services.vault, at=church.at
        )
        return page(
            request, "church_look_up.html", title="Open one giver's record",
            church_name=church.tenant.display_name, base=church.base, reasons=REASONS,
            notice=wording.STATEMENT_RESENT,
        )  # fmt: skip


# --- The record of who did what --------------------------------------------------------------


@router.get("/c/{slug}/church/audit")
def audit_log(request: Request, slug: str) -> Response:
    services = web_of(request).services
    with church_tx(request, slug) as church:
        principal = user(church)
        asked = request.query_params.get("after", "0")
        after = int(asked) if asked.isdigit() else 0
        entries = services.guard.view_audit_log(
            church.conn, principal, services.tenancy.get_policy(church.conn), at=church.at,
            after_seq=after, limit=50,
        )  # fmt: skip
        # Read after the viewing was decided and written (fix A item 7): the newest entry and
        # the one the last weekly digest email named, to compare with that email.
        return page(
            request, "church_audit.html", title="The record of who did what",
            church_name=church.tenant.display_name, base=church.base, entries=entries,
            after=after, reasons=REASONS, head=chain_head(church.conn),
            digest_head=last_digest_head(church.conn),
        )  # fmt: skip


@router.post("/c/{slug}/church/audit/export")
def audit_export(request: Request, slug: str, form: CheckedForm) -> Response:
    services = web_of(request).services
    with church_tx(request, slug) as church:
        principal = user(church)
        code, note = reason_of(form)
        lines = services.guard.export_audit_log(
            church.conn, with_reason(principal, code, note),
            services.tenancy.get_policy(church.conn), at=church.at,
        )  # fmt: skip
        return PlainTextResponse(
            "".join(line if line.endswith("\n") else line + "\n" for line in lines),
            headers={"content-disposition": 'attachment; filename="record.txt"'},
        )
