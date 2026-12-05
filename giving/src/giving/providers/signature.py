# SPDX-License-Identifier: AGPL-3.0-or-later
"""Webhook signatures in Stripe's scheme, used by both providers (ENGINEERING-STANDARDS S19).

Stripe signs each delivery with the endpoint's signing secret (``whsec_...``) and sends

    Stripe-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256(secret, "<t>." + raw body)>

with one ``v1`` entry per active secret (two while a secret is being rolled). The check
here is computed over the **exact raw bytes** received, compares in constant time, and
refuses a timestamp more than ``TOLERANCE`` away from the injected clock in either
direction (a replayed old message, or one dated in the future). A body larger than
``MAX_BODY`` is refused **before** any hashing (review P04-20), and a signature header sent
twice under different spellings is refused as ambiguous.

There is no way to skip it: no flag, no "test mode" bypass. ``FakeProvider`` signs its
events with ``sign`` and checks them with ``verify``, exactly as for Stripe.

The stripe library's own ``WebhookSignature`` is not used because it reads the system clock;
``tests/unit/providers/test_providers_signature.py`` proves the two agree on what is valid.
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Final

from giving.contracts.provider import WebhookRejected

HEADER: Final = "stripe-signature"
SCHEME: Final = "v1"
TOLERANCE: Final = timedelta(minutes=5)
"""Stripe's documented default tolerance for its own libraries."""

MAX_BODY: Final = 1024 * 1024
"""The largest webhook body we read (Stripe's events are a few kilobytes)."""

_MAX_HEADER: Final = 4096


def _mac(secret: str, timestamp: int, raw_body: bytes) -> str:
    message = str(timestamp).encode("ascii") + b"." + raw_body
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


# VERIFY-WITH-STRIPE: 20 - the scheme: "t=..,v1=.." over "<t>." + raw body, HMAC-SHA256 with
# the endpoint secret, several v1 entries while a secret rolls, five minutes tolerance.
def sign(raw_body: bytes, secret: str, *, at: datetime) -> dict[str, str]:
    """The headers Stripe would send with ``raw_body`` signed at ``at``."""
    timestamp = int(at.timestamp())
    return {"Stripe-Signature": f"t={timestamp},{SCHEME}={_mac(secret, timestamp, raw_body)}"}


def header_value(headers: Mapping[str, str], name: str) -> str | None:
    """The value of header ``name``, matched case-insensitively; ``None`` if absent or sent
    more than once under different spellings (ambiguous, so refused by the caller)."""
    found = [value for key, value in headers.items() if key.lower() == name]
    return found[0] if len(found) == 1 else None


def _parse(header: str) -> tuple[int, list[str]]:
    timestamps: list[str] = []
    signatures: list[str] = []
    for item in header.split(","):
        key, sep, value = item.strip().partition("=")
        if not sep:
            continue
        if key == "t":
            timestamps.append(value)
        elif key == SCHEME:
            signatures.append(value)
    if len(timestamps) != 1 or not timestamps[0].isdigit() or len(timestamps[0]) > 12:
        raise WebhookRejected("the signature header has no single valid timestamp")
    if not signatures:
        raise WebhookRejected("the signature header has no v1 signature")
    return int(timestamps[0]), signatures


def verify(
    raw_body: bytes,
    headers: Mapping[str, str],
    secret: str | None,
    *,
    now: datetime,
    tolerance: timedelta = TOLERANCE,
) -> None:
    """Raise ``WebhookRejected`` unless ``raw_body`` carries a valid, recent signature made
    with ``secret``. A missing secret refuses everything."""
    if not secret:
        raise WebhookRejected("this account has no webhook secret")
    if len(raw_body) > MAX_BODY:
        raise WebhookRejected("the event body is too large")
    header = header_value(headers, HEADER)
    if header is None or len(header) > _MAX_HEADER:
        raise WebhookRejected("missing or ambiguous signature header")
    timestamp, signatures = _parse(header)
    age = now.timestamp() - timestamp
    if abs(age) > tolerance.total_seconds():
        raise WebhookRejected("the signature timestamp is outside the tolerance")
    expected = _mac(secret, timestamp, raw_body).encode("ascii")
    # Every candidate is compared, in constant time, before deciding. Bytes, because
    # compare_digest refuses a str holding anything but ASCII.
    matches = [
        hmac.compare_digest(expected, candidate.encode("utf-8", "replace"))
        for candidate in signatures
    ]
    if not any(matches):
        raise WebhookRejected("no signature matches")
