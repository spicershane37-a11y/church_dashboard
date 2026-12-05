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
"""

from __future__ import annotations

import json
from typing import Final

from giving.contracts.provider import ProviderEvent, ProviderObjectKind, WebhookRejected
from giving.core.errors import InvalidInput
from giving.providers import _json as j

_PREFIX_KINDS: Final = (
    ("checkout.session.", ProviderObjectKind.CHECKOUT),
    ("payment_intent.", ProviderObjectKind.PAYMENT),
    ("charge.dispute.", ProviderObjectKind.DISPUTE),
    ("charge.refund.", ProviderObjectKind.REFUND),
    ("refund.", ProviderObjectKind.REFUND),
    ("payment_method.", ProviderObjectKind.PAYMENT_METHOD),
    ("payout.", ProviderObjectKind.PAYOUT),
)
_MAX_BODY: Final = 1024 * 1024


def kind_and_ref(event_type: str, data_object: j.Json) -> tuple[ProviderObjectKind, str]:
    """The object an event of ``event_type`` is about (module docstring)."""
    object_id = j.text(data_object, "id")
    for prefix, kind in _PREFIX_KINDS:
        if event_type.startswith(prefix):
            return kind, object_id
    if event_type.startswith("charge."):
        payment = j.ref(data_object, "payment_intent")
        if payment is not None:
            return ProviderObjectKind.PAYMENT, payment
    if event_type.startswith("mandate."):
        method = j.ref(data_object, "payment_method")
        if method is not None:
            return ProviderObjectKind.PAYMENT_METHOD, method
    return ProviderObjectKind.OTHER, object_id


def event_from_json(data: j.Json) -> ProviderEvent:
    """A ``ProviderEvent`` from one Stripe event object (a webhook body or a list item).
    Raises ``BadShape`` if it is not one."""
    if data.get("object") != "event":
        raise j.BadShape("not an event")
    event_type = j.text(data, "type")
    payload = j.obj(data.get("data"), "data")
    kind, ref = kind_and_ref(event_type, j.obj(payload.get("object"), "data.object"))
    return ProviderEvent(
        event_id=j.text(data, "id"),
        type=event_type,
        object_kind=kind,
        object_ref=ref,
        livemode=j.boolean(data, "livemode"),
        created_at=j.instant(data, "created"),
        account_ref=j.opt_text(data, "account"),
    )


def parse_event_body(raw_body: bytes, *, livemode: bool) -> ProviderEvent:
    """Read a body whose signature has **already been verified**. Refuses (with
    ``WebhookRejected``) anything that is not a well-formed event, and an event from the
    other mode (a test event at a live account or the reverse)."""
    if len(raw_body) > _MAX_BODY:
        raise WebhookRejected("the event body is too large")
    try:
        event = event_from_json(j.obj(json.loads(raw_body), "event"))
    except (ValueError, RecursionError, j.BadShape, InvalidInput):
        # ``from None``: nothing of the body travels on in the traceback.
        raise WebhookRejected("the event body is not a well-formed event") from None
    if event.livemode != livemode:
        raise WebhookRejected("the event's mode does not match the account")
    return event
