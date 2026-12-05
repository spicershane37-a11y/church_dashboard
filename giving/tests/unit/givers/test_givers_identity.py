# SPDX-License-Identifier: AGPL-3.0-or-later
"""Checking a giver's name and email and the processor references we keep."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from giving.contracts.vault import normalize_for_index
from giving.core.errors import InvalidInput
from giving.givers.identity import (
    ERASED_IDENTITY,
    check_last4,
    check_ref,
    clean_email,
    clean_name,
    identity_bytes,
    parse_identity,
)

emails = st.from_regex(r"[a-z0-9._+-]{1,20}@[a-z0-9-]{1,20}\.(test|example)", fullmatch=True)


@given(emails)
def test_a_plain_address_is_kept_as_given(email: str) -> None:
    assert clean_email(email) == email
    assert clean_email(f" {email}\n") == email


def test_case_is_kept_but_the_index_ignores_it() -> None:
    assert clean_email("Giver001@Example.TEST") == "Giver001@Example.TEST"
    assert normalize_for_index("Giver001@Example.TEST") == "giver001@example.test"


@pytest.mark.parametrize(
    "email",
    [
        "",
        "@",
        "a@",
        "@example.test",
        "giver001",
        "giver001@example",
        "giver001@.test",
        "giver001@example.",
        "giver001@@example.test",
        "giver 001@example.test",
        "giver001@exam​ple.test",  # zero-width space
        "giver001@example.test\x00",
        "giver\n001@example.test",
        "a" * 65 + "@example.test",
        "a@" + "b" * 250 + ".test",
    ],
)
def test_an_address_we_cannot_use_is_refused_without_repeating_it(email: str) -> None:
    with pytest.raises(InvalidInput) as info:
        clean_email(email)
    if email.strip():
        assert email.strip() not in str(info.value)


@given(st.text(max_size=300))
def test_any_text_either_cleans_to_a_safe_address_or_is_refused(text: str) -> None:
    try:
        email = clean_email(text)
    except InvalidInput:
        return
    assert email.count("@") == 1
    assert 3 <= len(email) <= 254
    assert not any(ch.isspace() for ch in email)
    assert email == email.strip()


def test_names_are_trimmed_and_checked() -> None:
    assert clean_name("  Test Giver 001 ") == "Test Giver 001"
    assert clean_name("Test Gíver 001") == "Test Gíver 001"
    for bad in ("", "   ", "x" * 201, "Test\x00Giver", "Test‮Giver", "Test\nGiver"):
        with pytest.raises(InvalidInput) as info:
            clean_name(bad)
        assert "Test" not in str(info.value)


@given(st.text(min_size=1, max_size=200))
def test_a_clean_name_round_trips_through_the_sealed_format(name: str) -> None:
    try:
        name = clean_name(name)
    except InvalidInput:
        return
    identity = parse_identity(identity_bytes(name, "giver001@example.test"))
    assert identity is not None
    assert identity.name == name
    assert identity.email == "giver001@example.test"


def test_the_sealed_format_is_fixed() -> None:
    assert (
        identity_bytes("Test Giver 001", "giver001@example.test")
        == b'{"email":"giver001@example.test","name":"Test Giver 001"}'
    )
    assert parse_identity(ERASED_IDENTITY) is None


@pytest.mark.parametrize(
    "plaintext",
    [b"", b"\xff", b"[]", b'{"name": "Test Giver 001"}', b'{"name": 1, "email": "x"}', b"null"],
)
def test_a_damaged_identity_is_refused(plaintext: bytes) -> None:
    with pytest.raises(InvalidInput):
        parse_identity(plaintext)


@pytest.mark.parametrize(
    "plaintext",
    [b'{"email": "giver001@example.test", "name": "Test Giver 001"', b"Test Giver 001 \xff"],
    ids=["broken-json", "not-utf8"],
)
def test_a_damaged_identity_refusal_carries_no_plaintext_in_its_chain(plaintext: bytes) -> None:
    """Review F13: the decoding error's ``doc``/``object`` is the opened plaintext; the
    refusal must not keep it as its cause or context."""
    with pytest.raises(InvalidInput) as info:
        parse_identity(plaintext)
    assert info.value.__cause__ is None
    assert info.value.__context__ is None
    assert "Test Giver" not in f"{info.value!s} {info.value!r}"


def test_identity_is_hidden_from_repr() -> None:
    identity = parse_identity(identity_bytes("Test Giver 001", "giver001@example.test"))
    assert "Test Giver" not in repr(identity)
    assert "giver001" not in repr(identity)


def test_processor_references_are_checked() -> None:
    assert check_ref("cus_FAKE000001", "the customer") == "cus_FAKE000001"
    for bad in ("", "cus FAKE", "cus_FAKE\n", "x" * 201, "cus_FAKE;drop", "ćus_FAKE"):
        with pytest.raises(InvalidInput):
            check_ref(bad, "the customer")


def test_last_four_is_exactly_four_ascii_digits() -> None:
    assert check_last4("4242") == "4242"
    for bad in ("424", "42424", "4242\n", "42a2", "٤٢٤٢"):
        with pytest.raises(InvalidInput):
            check_last4(bad)
