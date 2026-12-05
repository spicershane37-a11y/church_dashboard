# SPDX-License-Identifier: AGPL-3.0-or-later
"""Only a restricted key of the account's mode is ever accepted (decision D12, S5)."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from giving.contracts.states import ProviderMode
from giving.core.errors import InvalidInput
from giving.providers.keys import check_api_key, check_webhook_secret


@pytest.mark.parametrize(
    ("key", "mode"),
    [("rk_test_FAKE001", ProviderMode.TEST), ("rk_live_FAKE001", ProviderMode.LIVE)],
)
def test_a_restricted_key_of_the_right_mode_is_accepted(key: str, mode: ProviderMode) -> None:
    check_api_key(key, mode)


@pytest.mark.parametrize(
    ("key", "mode"),
    [
        ("sk_test_FAKE001", ProviderMode.TEST),  # full power: refunds, payouts
        ("sk_live_FAKE001", ProviderMode.LIVE),
        ("pk_test_FAKE001", ProviderMode.TEST),  # publishable: cannot charge
        ("rk_test_FAKE001", ProviderMode.LIVE),  # wrong mode
        ("rk_live_FAKE001", ProviderMode.TEST),
        ("rk_test_FAKE001\n", ProviderMode.TEST),  # a trailing newline is not ignored
        (" rk_test_FAKE001", ProviderMode.TEST),
        ("rk_test_", ProviderMode.TEST),
        ("rk_test_FAKE-001", ProviderMode.TEST),
        ("rk_other_FAKE001", ProviderMode.TEST),
        ("", ProviderMode.TEST),
        ("whatever", ProviderMode.TEST),
    ],
)
def test_anything_else_is_refused(key: str, mode: ProviderMode) -> None:
    with pytest.raises(InvalidInput) as raised:
        check_api_key(key, mode)
    assert "FAKE" not in str(raised.value)  # the key is never quoted back


def test_a_secret_key_is_refused_with_a_reason_the_officer_can_act_on() -> None:
    with pytest.raises(InvalidInput, match="restricted key"):
        check_api_key("sk_test_FAKE001", ProviderMode.TEST)


@given(st.text(max_size=40), st.sampled_from(ProviderMode))
def test_no_string_passes_unless_it_is_a_restricted_key_of_that_mode(
    key: str, mode: ProviderMode
) -> None:
    try:
        check_api_key(key, mode)
    except InvalidInput:
        return
    prefix = "rk_live_" if mode is ProviderMode.LIVE else "rk_test_"
    assert key.startswith(prefix)
    assert key[len(prefix) :].isascii()
    assert key[len(prefix) :].isalnum()


@pytest.mark.parametrize("secret", ["whsec_FAKE001", "whsec_FAKE+/="])
def test_a_webhook_secret_is_accepted(secret: str) -> None:
    check_webhook_secret(secret)


@pytest.mark.parametrize("secret", ["", "whsec_", "FAKE001", "whsec_FAKE001\n", "whsec_FA KE"])
def test_a_malformed_webhook_secret_is_refused(secret: str) -> None:
    with pytest.raises(InvalidInput):
        check_webhook_secret(secret)
