# SPDX-License-Identifier: AGPL-3.0-or-later
"""Key checks (decision D12, ENGINEERING-STANDARDS S5): only a restricted key is ever
accepted, and only for the mode it was made for.

They run when an officer adds a key (``ProviderAccounts.add_account``), again whenever a key
is opened to build a provider (``ProviderFactory``), and in ``StripeProvider`` itself, so a
full-power ``sk_`` key that reached the database by some other road is still refused. The
capability probe then proves what a restricted key can actually do.

**No live keys in this version (hardening fix B item 2; ADR 0041).** This software has
not had the outside human review that must come before real money (Gate A,
ENGINEERING-STANDARDS section 9). Every live key (``rk_live_``, ``sk_live_``, ``pk_live_``)
and every account in live mode is refused here, first, with ``NOT_FOR_REAL_MONEY``; the
same refusal stands in ``StripeProvider`` itself and when a probe reports live mode
(``providers.accounts``). No setting turns it off: lifting it is a code change, recorded in
an ADR, after Gate A.

Messages never contain the key, or any part of it.
"""

from __future__ import annotations

import re
from typing import Final

from giving.contracts.provider import KeyKind, classify_key, key_is_live
from giving.contracts.states import ProviderMode
from giving.core.errors import InvalidInput

_KEY_SHAPE: Final = re.compile(r"rk_test_[0-9A-Za-z]{1,250}")
_SECRET_SHAPE: Final = re.compile(r"whsec_[0-9A-Za-z+/=]{1,250}")


NOT_FOR_REAL_MONEY: Final = (
    "This version is not ready for real money. Live processor keys are refused until an"
    " outside human review (Gate A) is done. Use a test key (it starts rk_test_)."
)
"""The one message for every live-key refusal (fix B item 2). Shown to officers as is."""


class KeyRefused(InvalidInput):
    """A processor key that is not accepted. The message says why in words an officer can
    act on, and never quotes the key."""


class LiveKeyRefused(KeyRefused):
    """A live key, or an account in live mode: never accepted in this version (module
    docstring). The message is ``NOT_FOR_REAL_MONEY``."""


def refuse_live(*, live: bool) -> None:
    """Raise ``LiveKeyRefused`` for anything live (a key, an account's mode, a probe)."""
    if live:
        raise LiveKeyRefused(NOT_FOR_REAL_MONEY)


def check_api_key(api_key: str, mode: ProviderMode) -> None:
    """Refuse anything live (first, whatever its kind), and anything but a restricted test
    key: ``sk_`` (full power), ``pk_`` (publishable), unknown prefixes, stray characters."""
    refuse_live(live=key_is_live(api_key) or mode is ProviderMode.LIVE)
    kind = classify_key(api_key)
    if kind is KeyKind.UNRESTRICTED:
        raise KeyRefused(
            "a secret key (sk_) can refund and pay out; make a restricted key (rk_) instead"
        )
    if kind is not KeyKind.RESTRICTED:
        raise KeyRefused("only a restricted key (it starts rk_test_) is accepted")
    if not _KEY_SHAPE.fullmatch(api_key):
        raise KeyRefused("the restricted key is not in the expected form (rk_test_ and letters)")


def check_webhook_secret(secret: str) -> None:
    """A webhook signing secret is ``whsec_`` followed by its body, with nothing around it."""
    if not _SECRET_SHAPE.fullmatch(secret):
        raise InvalidInput("the webhook signing secret is not in the expected form (whsec_...)")
