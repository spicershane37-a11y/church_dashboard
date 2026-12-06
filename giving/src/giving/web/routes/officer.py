# SPDX-License-Identifier: AGPL-3.0-or-later
"""What every church screen shares.

* **Who.** A church user's session of *this* church (``PrincipalKind.USER``), with the roles
  read afresh on every request (``AuthApi.principal_for``). Anything else is "not found".
* **May they.** Every screen goes through ``authz`` and nothing else decides (S4, D17):
  ``allow`` asks ``authz.decide`` and raises its refusal (another church's or giver's record
  is "not found", a missing fresh code sends the person to confirm one, anything else is "not
  allowed"); ``require`` is ``Guard.require``, which also writes the audit entry the decision
  asks for in this transaction, for screens and changes no package audits itself. Screens
  that *show* something read it through ``Totals``, ``Deposits`` and ``Guard``, which log
  the read in a transaction of their own **before** reading (decision 15); such a screen
  writes no other audit entry first (``authz.readlog``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated

from fastapi import Depends, Request

from giving.authz import decide, raise_for
from giving.contracts.authz import (
    Action,
    Decision,
    Principal,
    PrincipalKind,
    Resource,
    ResourceKind,
)
from giving.contracts.reasons import AccessReason
from giving.contracts.vault import RowBinding, SealPurpose
from giving.core.errors import InvalidInput, NotFound
from giving.vault import seal
from giving.web.context import Church, web_of
from giving.web.forms import Form, checked_form

if TYPE_CHECKING:
    from collections.abc import Mapping

    from giving.contracts.audit import JsonValue

CheckedForm = Annotated[Form, Depends(checked_form)]


def user(church: Church) -> Principal:
    """The signed-in church user of this church, or "not found"."""
    principal = church.principal
    if principal is None or principal.kind is not PrincipalKind.USER:
        raise NotFound("not signed in")
    return principal


def allow(
    request: Request,
    church: Church,
    action: Action,
    kind: ResourceKind,
    *,
    ref: str | None = None,
    principal: Principal | None = None,
) -> Decision:
    """``authz.decide`` for this church's user; its refusal raised (module docstring)."""
    who = principal or user(church)
    policy = web_of(request).services.tenancy.get_policy(church.conn)
    decision = decide(who, action, Resource(kind=kind, tenant_id=church.tenant.id, ref=ref), policy)
    raise_for(decision)
    return decision


def require(
    request: Request,
    church: Church,
    action: Action,
    kind: ResourceKind,
    *,
    ref: str | None = None,
    data: Mapping[str, JsonValue] | None = None,
) -> Decision:
    """``Guard.require``: decide, log a refusal, and audit an allowed action here."""
    services = web_of(request).services
    return services.guard.require(
        church.conn,
        user(church),
        action,
        kind,
        services.tenancy.get_policy(church.conn),
        at=church.at,
        ref=ref,
        data=data,
    )


def reason_of(form: Form) -> tuple[AccessReason, str | None]:
    """The reason a person gave (a code, and their own words for some codes)."""
    try:
        code = AccessReason(form.get("reason"))
    except ValueError as exc:
        raise InvalidInput("choose a reason") from exc
    note = form.raw("note").strip() or None
    return code, note


def sealed_note(request: Request, church: Church, note: str, *, bind: RowBinding) -> bytes:
    """An officer's own words, sealed for the church (``SealPurpose.AUDIT_REASON_NOTE``).
    The caller has refused an empty note, and every form field is at most 2,000 characters
    (``web.forms.checked_form``, fix-round-2 D7), so the length check that stood here could
    no longer fail: removed as redundant (R7)."""
    return seal(
        note.strip().encode("utf-8"),
        tenant_id=church.tenant.id,
        purpose=SealPurpose.AUDIT_REASON_NOTE,
        vault=web_of(request).services.vault,
        conn=church.conn,
        bind=bind,
    ).encode()


REASONS = (
    (AccessReason.GIVER_ASKED.value, "The giver asked for help"),
    (AccessReason.FIX_FAILED_GIFT.value, "Fixing a gift that failed"),
    (AccessReason.CORRECT_RECORD.value, "Correcting a record"),
    (AccessReason.BOARD_REVIEW.value, "The church's own review"),
    (AccessReason.LEGAL_REQUEST.value, "A legal request"),
    (AccessReason.OTHER.value, "Other (please write why)"),
)
"""The reasons a steward or reviewer may choose (``AccessReason``), in plain words."""
