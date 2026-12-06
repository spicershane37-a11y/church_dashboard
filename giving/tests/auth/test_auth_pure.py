# SPDX-License-Identifier: AGPL-3.0-or-later
"""The pure parts of sign-in: tokens, authenticator codes, email shape. No database."""

from __future__ import annotations

import base64
import hashlib
from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from giving.auth import repo, totp
from giving.auth.service import check_email
from giving.auth.tokens import TOKEN_LENGTH, is_token_shaped, new_token, token_hash, token_mac
from giving.contracts.auth import TOTP_ACCEPTED_DRIFT_STEPS, TOTP_STEP_SECONDS
from giving.core.errors import DatabaseError, InvalidInput
from giving.vault import LocalKeyVault

# RFC 6238 appendix B: the SHA-1 secret is the ASCII "12345678901234567890".
RFC_SECRET = base64.b32encode(b"12345678901234567890").decode()


# --- Tokens -----------------------------------------------------------------------------------


def test_a_token_is_43_url_safe_characters_and_never_repeats() -> None:
    tokens = {new_token() for _ in range(200)}
    assert len(tokens) == 200
    assert all(len(t) == TOKEN_LENGTH and is_token_shaped(t) for t in tokens)


def test_a_stored_token_is_keyed_by_the_vault_never_a_bare_hash() -> None:
    """CONFIRM N3: the stored form needs the vault's service key, so a row written by someone
    with only the database cannot be a session or a link."""
    token = new_token()
    vault = LocalKeyVault.from_spec(LocalKeyVault.generate_spec())
    other = LocalKeyVault.from_spec(LocalKeyVault.generate_spec())
    stored = token_mac(vault, token)
    assert len(stored) == 32
    assert stored == token_mac(vault, token)
    assert stored != token_mac(other, token)
    assert stored != token_hash(token) == hashlib.sha256(token.encode()).digest()


@pytest.mark.parametrize(
    "text",
    ["", "a" * 42, "a" * 44, "a" * 42 + "=", "a" * 42 + "/", "a" * 42 + "é", " " + "a" * 42],
)
def test_text_not_shaped_like_a_token_is_refused(text: str) -> None:
    assert not is_token_shaped(text)


@given(st.text(max_size=60))
def test_token_shape_is_exactly_43_url_safe_characters(text: str) -> None:
    expected = len(text) == 43 and all(c.isascii() and (c.isalnum() or c in "-_") for c in text)
    assert is_token_shaped(text) is expected


# --- Authenticator codes ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("unix", "code"),
    [(59, "287082"), (1111111109, "081804"), (1234567890, "005924"), (2000000000, "279037")],
)
def test_codes_match_the_rfc_6238_test_vectors(unix: int, code: str) -> None:
    at = datetime.fromtimestamp(unix, tz=UTC)
    assert totp.code_for(RFC_SECRET, totp.step_at(at)) == code
    assert totp.match_step(RFC_SECRET, code, at=at, last_step=None) == totp.step_at(at)


def test_a_new_secret_is_160_random_bits_in_base32() -> None:
    secrets_made = {totp.new_secret() for _ in range(100)}
    assert len(secrets_made) == 100
    assert all(len(base64.b32decode(s)) == totp.SECRET_BYTES for s in secrets_made)


def test_the_previous_and_next_step_are_accepted_and_no_further() -> None:
    at = datetime(2026, 12, 1, 12, 0, 10, tzinfo=UTC)
    now = totp.step_at(at)
    secret = totp.new_secret()
    for offset in range(-TOTP_ACCEPTED_DRIFT_STEPS, TOTP_ACCEPTED_DRIFT_STEPS + 1):
        code = totp.code_for(secret, now + offset)
        assert totp.match_step(secret, code, at=at, last_step=None) == now + offset
    for offset in (-3, -2, 2, 3):
        code = totp.code_for(secret, now + offset)
        # A far step's code could collide with a near step's by chance (1 in a million);
        # when it does not, it must be refused.
        if all(code != totp.code_for(secret, now + d) for d in (-1, 0, 1)):
            assert totp.match_step(secret, code, at=at, last_step=None) is None


def test_a_step_at_or_before_the_last_accepted_one_never_matches() -> None:
    at = datetime(2026, 12, 1, 12, 0, 10, tzinfo=UTC)
    now = totp.step_at(at)
    secret = totp.new_secret()
    code = totp.code_for(secret, now)
    assert totp.match_step(secret, code, at=at, last_step=now - 1) == now
    assert totp.match_step(secret, code, at=at, last_step=now) is None
    assert totp.match_step(secret, code, at=at, last_step=now + 1) is None
    # The next step's code is still good after the current step was used.
    later = totp.code_for(secret, now + 1)
    assert totp.match_step(secret, later, at=at, last_step=now) == now + 1


FULL_WIDTH_DIGITS = "\uff11\uff12\uff13\uff14\uff15\uff16"


@pytest.mark.parametrize("code", ["", "12345", "1234567", "12345a", " 123456", FULL_WIDTH_DIGITS])
def test_a_code_that_is_not_six_digits_never_matches(code: str) -> None:
    at = datetime(2026, 12, 1, tzinfo=UTC)
    assert totp.match_step(RFC_SECRET, code, at=at, last_step=None) is None


@given(st.text(max_size=12))
def test_any_text_as_a_code_gives_a_step_or_none_and_never_raises(code: str) -> None:
    at = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    step = totp.match_step(RFC_SECRET, code, at=at, last_step=None)
    assert step is None or abs(step - totp.step_at(at)) <= TOTP_ACCEPTED_DRIFT_STEPS


def test_naive_instants_and_bad_secrets_are_refused() -> None:
    with pytest.raises(InvalidInput):
        totp.step_at(datetime(2026, 12, 1, 12, 0))  # noqa: DTZ001 - the point of the test
    for bad in ("", "abc", RFC_SECRET.lower(), RFC_SECRET + "A"):
        with pytest.raises(InvalidInput):
            totp.code_for(bad, 1)
        with pytest.raises(InvalidInput):
            totp.provisioning_uri(bad, "test-church-001")


def test_steps_are_thirty_seconds() -> None:
    start = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    assert totp.step_at(start + timedelta(seconds=TOTP_STEP_SECONDS)) == totp.step_at(start) + 1
    assert totp.step_at(start + timedelta(seconds=29)) == totp.step_at(start)


def test_the_provisioning_address_names_the_church_not_the_person() -> None:
    uri = totp.provisioning_uri(RFC_SECRET, "test-church-001")
    assert uri.startswith("otpauth://totp/Giving:test-church-001?")
    assert f"secret={RFC_SECRET}" in uri
    assert "issuer=Giving" in uri
    assert "@" not in uri


# --- Email shape --------------------------------------------------------------------------------


def test_an_email_is_trimmed_and_checked_only_for_shape() -> None:
    assert check_email("  giver001@example.test ") == "giver001@example.test"


@pytest.mark.parametrize(
    "bad",
    ["", "giver001", "@example.test", "giver001@", "a@b@example.test", "giver 001@example.test",
     "giver001@example.test\r\nBcc: x@example.test", "a" * 250 + "@example.test"],
)  # fmt: skip
def test_text_not_shaped_like_one_address_is_refused(bad: str) -> None:
    with pytest.raises(InvalidInput):
        check_email(bad)


@given(st.text(max_size=300))
def test_any_text_as_an_email_is_accepted_or_refused_with_invalid_input(text: str) -> None:
    try:
        trimmed = check_email(text)
    except InvalidInput:
        return
    assert trimmed.count("@") == 1
    assert len(trimmed) <= 254


# --- The repository's one defensive helper ------------------------------------------------------


def test_a_statement_that_returns_no_row_where_one_is_promised_raises() -> None:
    with pytest.raises(DatabaseError):
        repo._returned(None)
