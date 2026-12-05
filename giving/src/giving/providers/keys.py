# SPDX-License-Identifier: AGPL-3.0-or-later
"""Key checks (decision D12, ENGINEERING-STANDARDS S5): only a restricted key is ever
accepted, and only for the mode it was made for.

They run when an officer adds a key (``ProviderAccounts.add_account``), again whenever a key
is opened to build a provider (``ProviderFactory``), and in ``StripeProvider`` itself, so a
full-power ``sk_`` key that reached the database by some other road is still refused. The
capability probe then proves what a restricted key can actually do.

Messages never contain the key, or any part of it.
"""

from __future__ import annotations

import re
from typing import Final

from giving.contracts.provider import KeyKind, classify_key, key_is_live
from giving.contracts.states import ProviderMode
from giving.core.errors import InvalidInput

_KEY_SHAPE: Final = re.compile(r"rk_(test|live)_[0-9A-Za-z]{1,250}")
_SECRET_SHAPE: Final = re.compile(r"whsec_[0-9A-Za-z+/=]{1,250}")


def check_api_key(api_key: str, mode: ProviderMode) -> None:
    """Refuse anything but a restricted key of ``mode``: ``sk_`` (full power), ``pk_``
    (publishable), unknown prefixes, stray characters, and a test key for a live account or
    the reverse."""
    kind = classify_key(api_key)
    if kind is KeyKind.UNRESTRICTED:
        raise InvalidInput(
            "a secret key (sk_) can refund and pay out; make a restricted key (rk_) instead"
        )
    if kind is not KeyKind.RESTRICTED:
        raise InvalidInput("only a restricted key (rk_) is accepted")
    if not _KEY_SHAPE.fullmatch(api_key):
        raise InvalidInput("the restricted key is not in the expected form")
    if key_is_live(api_key) != (mode is ProviderMode.LIVE):
        raise InvalidInput(f"the key's mode does not match the account's mode ({mode.value})")


def check_webhook_secret(secret: str) -> None:
    """A webhook signing secret is ``whsec_`` followed by its body, with nothing around it."""
    if not _SECRET_SHAPE.fullmatch(secret):
        raise InvalidInput("the webhook signing secret is not in the expected form (whsec_...)")
