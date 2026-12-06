# SPDX-License-Identifier: AGPL-3.0-or-later
"""Answering for a gift given under your address (R3 F6; ``givers.claims``).

* ``POST /c/<slug>/manage/claims/<claim>/<answer>``: the signed-in giver answers "Yes, this is
  mine" (``confirm``) or "This was not me" (``not-mine``) for a gift on their own page.
* ``GET /c/<slug>/claim/<claim>/<answer>/<mac>``: the link in the receipt. A page with one
  button, so a mail scanner that fetches the address answers nothing; ``POST`` the same
  address answers. The ``mac`` is the service's keyed MAC over the church, the claim and the
  answer (``contracts.email.claim_mac``): the receipt goes only to the address, so whoever
  reads it answers for the address. Anything else is "not found".

**What an answer does**, in one transaction with the answer itself:

* ``confirm``: the gift (or repeating gift) is the giver's from now on: shown on their page,
  changeable there, and on their year-end statement (every year that has one is made again).
* ``not-mine``: **that** gift or repeating gift alone is detached from the giver for good
  (never on their page or statement); a repeating gift is stopped
  (``SchedulerApi.cancel_schedule``); the one card or bank account it used itself is blocked,
  and only if nothing of the giver's own ever used it (no gift or repeating gift confirmed
  as theirs or set up signed in). Nothing the real giver set up is ever stopped, paused or
  blocked by it, even if they too gave signed out and have not confirmed yet (CONFIRM N5);
  the officers get the ``gift_not_mine`` alert, which names no amount and no person. The
  money already given stays the church's: the payer agreed to it.

Both are written to the church's record (``gift.claim_confirmed``, ``gift.claim_not_mine``).
"""

from __future__ import annotations

import hmac
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Final
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

from giving.authz import decide, raise_for
from giving.contracts.audit import SubjectRef
from giving.contracts.authz import Action, Principal, PrincipalKind, Resource, ResourceKind
from giving.contracts.email import (
    AlertCode,
    ClaimLink,
    Recipient,
    RecipientKind,
    TemplateKind,
    claim_mac,
)
from giving.contracts.ledger import ClaimAnswer, ClaimStatus, PaymentMethodStatus
from giving.core.clock import local_date
from giving.core.errors import InvalidInput, NotFound
from giving.core.ids import GiverId, PaymentMethodId
from giving.givers import claims
from giving.web import wording
from giving.web.context import Church, church_tx, page, see_other, web_of
from giving.web.forms import Form, checked_form

if TYPE_CHECKING:
    from datetime import datetime

    from giving.db.pool import Conn
    from giving.ops.compose import Services

router = APIRouter()
CheckedForm = Annotated[Form, Depends(checked_form)]
LINK_ACTOR: Final = "receipt_link"
"""The record's actor for an answer given from the receipt's link (no sign-in)."""

_ANSWERS: Final = {
    ClaimLink.CONFIRM.value: ClaimStatus.CONFIRMED,
    ClaimLink.NOT_MINE.value: ClaimStatus.NOT_MINE,
}

# CONFIRM N5: the one saved method the disowned gift or repeating gift itself used, if it
# used one, and only if nothing of the giver's own ever used it: no gift or repeating gift
# confirmed as theirs (or set up signed in, which is confirmed at once; or made before
# claims existed, which counts as theirs) used it.
_DISOWNED_METHOD: Final = """
select m.id from payment_methods m
where m.id = coalesce(
        (select g.payment_method_id from gifts g where g.id = %(gift)s),
        (select s.payment_method_id from schedules s where s.id = %(schedule)s))
  and m.giver_id = %(giver)s
  and not exists (
    select 1 from schedules s left join gift_claims c on c.schedule_id = s.id
    where s.payment_method_id = m.id and coalesce(c.status, 'confirmed') = 'confirmed')
  and not exists (
    select 1 from gifts g
    where g.payment_method_id = m.id and gift_claim_status(g.id) = 'confirmed')
"""

# The methods of a giver that only gifts or repeating gifts not confirmed as theirs use
# (what their page does not offer for their own gifts).
_UNCLAIMED_METHODS: Final = """
select x.method from (
  select s.payment_method_id as method, coalesce(c.status, 'confirmed') as status
  from schedules s left join gift_claims c on c.schedule_id = s.id
  where s.giver_id = %(giver)s and s.payment_method_id is not null
  union all
  select g.payment_method_id, gift_claim_status(g.id)
  from gifts g where g.giver_id = %(giver)s and g.payment_method_id is not null
) x
group by x.method having bool_and(x.status <> 'confirmed')
"""


@dataclass(frozen=True, slots=True)
class Standing:
    """How each of a giver's gifts stands with them (``givers.claims``): what their page may
    show and change, and what it asks about."""

    asks: tuple[claims.Claim, ...]
    unconfirmed_gifts: frozenset[UUID]
    unconfirmed_schedules: frozenset[UUID]
    unclaimed_methods: frozenset[UUID]

    def shows_gift(self, gift_id: UUID, schedule_id: UUID | None) -> bool:
        return gift_id not in self.unconfirmed_gifts and (
            schedule_id is None or schedule_id not in self.unconfirmed_schedules
        )

    def shows_schedule(self, schedule_id: UUID) -> bool:
        return schedule_id not in self.unconfirmed_schedules


def standing(conn: Conn, giver_id: GiverId) -> Standing:
    """The giver's claims: every gift and schedule not confirmed as theirs is left off
    their page (``unconfirmed_*`` holds both the unanswered and the disowned)."""
    found = claims.for_giver(conn, giver_id)
    not_theirs = [c for c in found if c.status is not ClaimStatus.CONFIRMED]
    methods = conn.execute(_UNCLAIMED_METHODS, {"giver": giver_id}).fetchall()
    return Standing(
        asks=tuple(c for c in found if c.status is ClaimStatus.UNCONFIRMED),
        unconfirmed_gifts=frozenset(c.gift_id for c in not_theirs if c.gift_id is not None),
        unconfirmed_schedules=frozenset(
            c.schedule_id for c in not_theirs if c.schedule_id is not None
        ),
        unclaimed_methods=frozenset(m for (m,) in methods),
    )


def answer_claim(
    services: Services,
    conn: Conn,
    claim: claims.Claim,
    status: ClaimStatus,
    *,
    by: ClaimAnswer,
    actor: Principal,
    at: datetime,
) -> None:
    """Record the answer and do what it means (module docstring), in ``conn``'s
    transaction. ``Conflict`` if the claim was already answered."""
    claims.answer(conn, claim.id, status, by=by, at=at)
    subject = SubjectRef(kind="gift_claim", id=str(claim.id))
    if status is ClaimStatus.CONFIRMED:
        services.audit(
            conn, actor=actor, action="gift.claim_confirmed", subject=subject,
            data={"claim_id": str(claim.id), "subject": claim.subject, "by": by.value},
            occurred_at=at, vault=services.vault,
        )  # fmt: skip
        services.statements.reissue_for_giver(conn, claim.giver_id, vault=services.vault, at=at)
        return
    stopped = False
    if claim.schedule_id is not None:
        services.scheduler.cancel_schedule(conn, claim.schedule_id, at=at)
        stopped = True
    disowned = {"gift": claim.gift_id, "schedule": claim.schedule_id, "giver": claim.giver_id}
    for (method,) in conn.execute(_DISOWNED_METHOD, disowned).fetchall():
        record = services.givers.get_payment_method(conn, PaymentMethodId(method))
        if record.status is PaymentMethodStatus.ACTIVE:
            services.givers.set_payment_method_status(
                conn, record.id, PaymentMethodStatus.BLOCKED, at=at
            )
    services.audit(
        conn, actor=actor, action="gift.claim_not_mine", subject=subject,
        data={"claim_id": str(claim.id), "subject": claim.subject, "by": by.value,
              "stopped": stopped},
        occurred_at=at, vault=services.vault,
    )  # fmt: skip
    day = local_date(at, services.tenancy.get_settings(conn).time_zone)
    services.outbox(
        conn,
        kind=TemplateKind.OFFICER_ALERT,
        recipient=Recipient(RecipientKind.OFFICERS),
        params={
            "alert": AlertCode.GIFT_NOT_MINE.value,
            "subject_id": str(claim.id),
            "day": day.isoformat(),
        },
        vault=services.vault,
        at=at,
    )


def _status(answer: str) -> ClaimStatus:
    found = _ANSWERS.get(answer)
    if found is None:
        raise NotFound("no such answer")
    return found


def _claim(church: Church, raw: str) -> claims.Claim:
    try:
        claim_id = claims.parse_claim_id(raw)
    except InvalidInput:
        raise NotFound("no such gift") from None
    found = claims.get(church.conn, claim_id, for_update=True)
    if found is None:
        raise NotFound("no such gift")
    return found


@router.post("/c/{slug}/manage/claims/{claim}/{answer}")
def answer_signed_in(
    request: Request, slug: str, claim: str, answer: str, form: CheckedForm
) -> Response:
    """The signed-in giver answers for a gift on their own page: another giver's claim, or
    one already answered, is "not found"."""
    del form
    services = web_of(request).services
    status = _status(answer)
    with church_tx(request, slug) as church:
        principal = church.principal
        if principal is None or principal.kind is not PrincipalKind.GIVER:
            raise NotFound("not signed in")
        found = _claim(church, claim)
        owner = found.giver_id
        resource = Resource(
            kind=ResourceKind.GIVER_RECORD, tenant_id=church.tenant.id, owner_giver_id=owner,
            ref=str(owner),
        )  # fmt: skip
        raise_for(decide(principal, Action.MANAGE_OWN_GIVING, resource,
                         services.tenancy.get_policy(church.conn)))  # fmt: skip
        if found.status is not ClaimStatus.UNCONFIRMED:
            raise NotFound("no such question")
        answer_claim(services, church.conn, found, status, by=ClaimAnswer.SESSION,
                     actor=principal, at=church.at)  # fmt: skip
        return see_other(church.base + "/manage?done=1")


def _linked(request: Request, church: Church, claim: str, answer: str, mac: str) -> claims.Claim:
    """The claim the link names, if its MAC is the service's own for this answer
    (constant time); anything else is "not found"."""
    _status(answer)
    found = _claim(church, claim)
    expected = claim_mac(
        web_of(request).services.vault, church.tenant.id, str(found.id), ClaimLink(answer)
    )
    if not hmac.compare_digest(expected.encode(), mac.encode()):
        raise NotFound("no such link")
    return found


@router.get("/c/{slug}/claim/{claim}/{answer}/{mac}")
def claim_page(request: Request, slug: str, claim: str, answer: str, mac: str) -> Response:
    with church_tx(request, slug) as church:
        found = _linked(request, church, claim, answer, mac)
        open_question = found.status is ClaimStatus.UNCONFIRMED
        words = wording.CLAIM_ASK[answer] if open_question else wording.CLAIM_ANSWERED
        return page(
            request, "claim.html", title=wording.CLAIM_TITLE,
            church_name=church.tenant.display_name,
            action=request.url.path if open_question else None, words=words,
            button=wording.CLAIM_BUTTON[answer],
        )  # fmt: skip


@router.post("/c/{slug}/claim/{claim}/{answer}/{mac}")
def claim_answer(
    request: Request, slug: str, claim: str, answer: str, mac: str, form: CheckedForm
) -> Response:
    del form
    services = web_of(request).services
    with church_tx(request, slug) as church:
        found = _linked(request, church, claim, answer, mac)
        words = wording.CLAIM_ANSWERED
        if found.status is ClaimStatus.UNCONFIRMED:
            actor = Principal(kind=PrincipalKind.SYSTEM, tenant_id=church.tenant.id,
                              label=LINK_ACTOR)  # fmt: skip
            # The row is locked (``_claim``), so the answer cannot have changed meanwhile.
            answer_claim(services, church.conn, found, _status(answer),
                         by=ClaimAnswer.LINK, actor=actor, at=church.at)  # fmt: skip
            words = wording.CLAIM_DONE[answer]
        return page(
            request, "claim.html", title=wording.CLAIM_TITLE,
            church_name=church.tenant.display_name, action=None, words=words, button="",
        )  # fmt: skip
