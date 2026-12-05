# SPDX-License-Identifier: AGPL-3.0-or-later
"""Webhook signatures: good, bad, stale, future, wrong secret, missing (S19)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
import stripe
from hypothesis import given
from hypothesis import strategies as st

from giving.contracts.provider import WebhookRejected
from giving.providers import signature

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
SECRET = "whsec_FAKE001"
BODY = b'{"id":"evt_FAKE001","object":"event"}'


def headers_at(at: datetime, secret: str = SECRET, body: bytes = BODY) -> dict[str, str]:
    return signature.sign(body, secret, at=at)


def test_a_fresh_signature_made_with_the_secret_is_accepted() -> None:
    signature.verify(BODY, headers_at(NOW), SECRET, now=NOW)


def test_header_names_are_matched_without_regard_to_case() -> None:
    value = headers_at(NOW)["Stripe-Signature"]
    signature.verify(BODY, {"STRIPE-SIGNATURE": value}, SECRET, now=NOW)


@pytest.mark.parametrize("age", [timedelta(minutes=5), timedelta(minutes=-5)])
def test_a_signature_at_the_edge_of_the_tolerance_is_accepted(age: timedelta) -> None:
    signature.verify(BODY, headers_at(NOW - age), SECRET, now=NOW)


@pytest.mark.parametrize(
    "age", [timedelta(minutes=5, seconds=1), timedelta(hours=3), timedelta(minutes=-6)]
)
def test_a_stale_or_future_signature_is_refused(age: timedelta) -> None:
    with pytest.raises(WebhookRejected, match="tolerance"):
        signature.verify(BODY, headers_at(NOW - age), SECRET, now=NOW)


def test_a_signature_made_with_another_secret_is_refused() -> None:
    with pytest.raises(WebhookRejected, match="no signature matches"):
        signature.verify(BODY, headers_at(NOW, secret="whsec_FAKE002"), SECRET, now=NOW)


def test_a_changed_body_is_refused() -> None:
    with pytest.raises(WebhookRejected):
        signature.verify(BODY + b" ", headers_at(NOW), SECRET, now=NOW)


def test_one_good_signature_among_several_is_enough_during_a_secret_roll() -> None:
    good = headers_at(NOW)["Stripe-Signature"]
    stamp, mac = good.split(",")
    rolled = f"{stamp},v1={'0' * 64},{mac},v0=ignored"
    signature.verify(BODY, {"Stripe-Signature": rolled}, SECRET, now=NOW)


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Content-Type": "application/json"},
        {"Stripe-Signature": ""},
        {"Stripe-Signature": "v1=abc"},  # no timestamp
        {"Stripe-Signature": "t=1764590400"},  # no signature
        {"Stripe-Signature": "t=abc,v1=abc"},
        {"Stripe-Signature": "t=1,t=2,v1=abc"},
        {"Stripe-Signature": "t=-1764590400,v1=abc"},
        {"Stripe-Signature": "t=1764590400,v1=éé"},  # not ASCII
        {"Stripe-Signature": "garbage"},
        {"Stripe-Signature": "t=1" + "0" * 5000},
        {"stripe-signature": "t=1,v1=a", "Stripe-Signature": "t=1,v1=a"},  # ambiguous
    ],
)
def test_a_missing_or_malformed_header_is_refused(headers: dict[str, str]) -> None:
    with pytest.raises(WebhookRejected):
        signature.verify(BODY, headers, SECRET, now=NOW)


@pytest.mark.parametrize("secret", [None, ""])
def test_an_account_without_a_secret_accepts_nothing(secret: str | None) -> None:
    with pytest.raises(WebhookRejected, match="no webhook secret"):
        signature.verify(BODY, headers_at(NOW), secret, now=NOW)


def test_our_signatures_and_the_stripe_librarys_agree() -> None:
    """The library signs and checks over the decoded body; ours over the raw bytes. For a
    UTF-8 body they are the same, both ways."""
    body = '{"id":"evt_FAKE001","note":"café"}'
    stamp = int(NOW.timestamp())
    theirs = stripe.WebhookSignature.generate_signature_header(body, SECRET, timestamp=stamp)
    signature.verify(body.encode(), {"Stripe-Signature": theirs}, SECRET, now=NOW)
    ours = signature.sign(body.encode(), SECRET, at=NOW)["Stripe-Signature"]
    assert ours == theirs
    assert stripe.WebhookSignature.verify_header(body, ours, SECRET, tolerance=None)


@given(st.binary(max_size=200), st.binary(max_size=200))
def test_a_signature_never_carries_over_to_another_body(body: bytes, other: bytes) -> None:
    headers = signature.sign(body, SECRET, at=NOW)
    if other == body:
        signature.verify(other, headers, SECRET, now=NOW)
    else:
        with pytest.raises(WebhookRejected):
            signature.verify(other, headers, SECRET, now=NOW)


def test_a_valid_signature_sent_twice_under_two_spellings_is_refused() -> None:
    """R2 of the review: refused as ambiguous even when each copy would pass on its own."""
    value = headers_at(NOW)["Stripe-Signature"]
    signature.verify(BODY, {"stripe-signature": value}, SECRET, now=NOW)
    with pytest.raises(WebhookRejected, match="ambiguous"):
        signature.verify(
            BODY, {"Stripe-Signature": value, "stripe-signature": value}, SECRET, now=NOW
        )


def test_a_body_too_large_is_refused_before_it_is_hashed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review P04-20: the size is checked first, so a huge post costs no HMAC."""
    big = b"x" * (signature.MAX_BODY + 1)
    headers = headers_at(NOW, body=big)

    def no_hashing(*_args: object) -> str:
        raise AssertionError("the body was hashed")

    monkeypatch.setattr(signature, "_mac", no_hashing)
    with pytest.raises(WebhookRejected, match="too large"):
        signature.verify(big, headers, SECRET, now=NOW)


def test_a_body_of_the_largest_size_is_checked() -> None:
    body = b"x" * signature.MAX_BODY
    signature.verify(body, headers_at(NOW, body=body), SECRET, now=NOW)
