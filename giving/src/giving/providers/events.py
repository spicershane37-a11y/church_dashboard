# SPDX-License-Identifier: AGPL-3.0-or-later
"""Reading a verified event body into a ``ProviderEvent`` (decision D15), for both providers.

Only the event's id, type, time, mode, account and the id of the object it is about are
kept. The body is never stored, logged or returned (it can carry names and emails); the
object's current state is fetched afresh with ``fetch_event_object``.

**Which object an event is about.** ``ProviderObjectKind`` has no "charge": a charge event
(``charge.succeeded``, ``charge.updated`` with a late fee, ``charge.refunded``,
``charge.failed`` for a bank return ...) is mapped to the **payment** it belongs to (the
charge's ``payment_intent``), because that is the object our records follow and
``fetch_payment`` reads the charge's fee and card details through it. A charge with no
payment intent is ``other``. Dispute events (``charge.dispute.*``) are about the dispute,
and ``charge.refund.updated`` about the refund. A mandate event is about its payment
method.

**Events we cannot place** (decision 31, review P04-2). An event of a type we do not follow,
or whose object has no id (Stripe's ``balance.available`` is about the Balance, which has
none), is ``other`` with ``object_ref`` = the event's own id. It is verified and returned like
any other, never refused, so Stripe never disables the endpoint over it. In a list
(``event_from_listed_json``), an event whose body we cannot read at all is also ``other``,
as long as its id, type and time can be read, so one odd event never fails a page.
"""

from __future__ import annotations

import json
from typing import Final

from giving.contracts.provider import ProviderEvent, ProviderObjectKind, WebhookRejected
from giving.core.errors import InvalidInput
from giving.providers import _json as j

# VERIFY-WITH-STRIPE: 23 - these event types cover every state change we apply.
_PREFIX_KINDS: Final = (
    ("checkout.session.", ProviderObjectKind.CHECKOUT),
    ("payment_intent.", ProviderObjectKind.PAYMENT),
    ("charge.dispute.", ProviderObjectKind.DISPUTE),
    ("charge.refund.", ProviderObjectKind.REFUND),
    ("refund.", ProviderObjectKind.REFUND),
    ("payment_method.", ProviderObjectKind.PAYMENT_METHOD),
    ("payout.", ProviderObjectKind.PAYOUT),
)


def kind_and_ref(
    event_type: str, data_object: j.Json, event_id: str
) -> tuple[ProviderObjectKind, str]:
    """The object an event of ``event_type`` is about (module docstring): ``other`` with the
    event's own id when it is about nothing we follow or its object has no id."""
    # VERIFY-WITH-STRIPE: 3 - some event objects (balance.available) have no id.
    object_id = j.opt_text(data_object, "id")
    for prefix, kind in _PREFIX_KINDS:
        if event_type.startswith(prefix) and object_id is not None:
            return kind, object_id
    if event_type.startswith("charge."):
        payment = j.ref(data_object, "payment_intent")
        if payment is not None:
            return ProviderObjectKind.PAYMENT, payment
    if event_type.startswith("mandate."):
        method = j.ref(data_object, "payment_method")
        if method is not None:
            return ProviderObjectKind.PAYMENT_METHOD, method
    return ProviderObjectKind.OTHER, event_id


def event_from_json(data: j.Json) -> ProviderEvent:
    """A ``ProviderEvent`` from one Stripe event object (a webhook body or a list item).
    Raises ``BadShape`` if it is not one."""
    if data.get("object") != "event":
        raise j.BadShape("not an event")
    event_id = j.text(data, "id")
    event_type = j.text(data, "type")
    payload = j.obj(data.get("data"), "data")
    kind, ref = kind_and_ref(event_type, j.obj(payload.get("object"), "data.object"), event_id)
    return ProviderEvent(
        event_id=event_id,
        type=event_type,
        object_kind=kind,
        object_ref=ref,
        livemode=j.boolean(data, "livemode"),
        created_at=j.instant(data, "created"),
        account_ref=j.opt_text(data, "account"),
    )


def event_from_listed_json(data: object) -> ProviderEvent:
    """One item of ``GET /v1/events``: read like ``event_from_json``, but an event whose
    body we cannot read is ``other`` (module docstring). Raises ``BadShape`` only when even
    its id, type, mode or time cannot be read: then the page itself is unusable."""
    item = j.obj(data, "event")
    try:
        return event_from_json(item)
    except (j.BadShape, InvalidInput):
        event_id = j.text(item, "id")
        return ProviderEvent(
            event_id=event_id,
            type=j.text(item, "type"),
            object_kind=ProviderObjectKind.OTHER,
            object_ref=event_id,
            livemode=j.boolean(item, "livemode"),
            created_at=j.instant(item, "created"),
        )


def parse_event_body(raw_body: bytes, *, livemode: bool) -> ProviderEvent:
    """Read a body whose signature has **already been verified** (``signature.verify`` has
    also refused one too large, before hashing it). Refuses (with
    ``WebhookRejected``) anything that is not a well-formed event, and an event from the
    other mode (a test event at a live account or the reverse)."""
    try:
        event = event_from_json(j.obj(json.loads(raw_body), "event"))
    except (ValueError, RecursionError, j.BadShape, InvalidInput):
        # ``from None``: nothing of the body travels on in the traceback.
        raise WebhookRejected("the event body is not a well-formed event") from None
    if event.livemode != livemode:
        raise WebhookRejected("the event's mode does not match the account")
    return event
