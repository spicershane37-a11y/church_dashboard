# SPDX-License-Identifier: AGPL-3.0-or-later
"""Authenticator-app codes (RFC 6238 TOTP), as ``contracts.auth`` fixes them.

30-second steps, 6 digits, HMAC-SHA1 (what every authenticator app does by default), the
previous and next step also accepted for clock drift. A code is accepted only for a step
**greater than** the last step accepted for that user (review H1): the caller stores the
step it gets back, in the same transaction, and the database refuses to lower it. This
module is pure: no database, no clock (the caller passes the instant).
"""

from __future__ import annotations

import base64
import hmac
import re
import secrets
from datetime import datetime
from typing import Final

import pyotp

from giving.contracts.auth import TOTP_ACCEPTED_DRIFT_STEPS, TOTP_DIGITS, TOTP_STEP_SECONDS
from giving.core.errors import InvalidInput

SECRET_BYTES: Final = 20  # 160 bits, RFC 4226's recommended length for HMAC-SHA1
ISSUER: Final = "Giving"
_CODE_SHAPE: Final = re.compile(rf"^[0-9]{{{TOTP_DIGITS}}}$")
_SECRET_SHAPE: Final = re.compile(r"^[A-Z2-7]{32}$")


def new_secret() -> str:
    """A new random secret, base32 (32 characters), from the operating system."""
    return base64.b32encode(secrets.token_bytes(SECRET_BYTES)).decode("ascii")


def _check_secret(secret: str) -> None:
    if not _SECRET_SHAPE.fullmatch(secret):
        raise InvalidInput("not an authenticator secret")


def step_at(at: datetime) -> int:
    """The TOTP time step holding the instant ``at`` (must be timezone-aware)."""
    if at.tzinfo is None or at.utcoffset() is None:
        raise InvalidInput("instants must be timezone-aware")
    return int(at.timestamp()) // TOTP_STEP_SECONDS


def code_for(secret: str, step: int) -> str:
    """The code for ``step``. Used by tests and by ``match_step``."""
    _check_secret(secret)
    return pyotp.TOTP(secret, digits=TOTP_DIGITS, interval=TOTP_STEP_SECONDS).generate_otp(step)


def match_step(secret: str, code: str, *, at: datetime, last_step: int | None) -> int | None:
    """The step ``code`` is valid for, or ``None``.

    Only steps from ``step_at(at) - drift`` to ``step_at(at) + drift`` are tried, oldest
    first, and only those greater than ``last_step`` (a step already used, or any step before
    it, never matches again). Codes are compared in constant time.
    """
    _check_secret(secret)
    if not _CODE_SHAPE.fullmatch(code):
        return None
    now_step = step_at(at)
    for step in range(
        now_step - TOTP_ACCEPTED_DRIFT_STEPS, now_step + TOTP_ACCEPTED_DRIFT_STEPS + 1
    ):
        if last_step is not None and step <= last_step:
            continue
        if hmac.compare_digest(code_for(secret, step), code):
            return step
    return None


def provisioning_uri(secret: str, account: str) -> str:
    """The ``otpauth://`` address to show once (as a QR code) when enrolling. ``account``
    names the church, never the person: the address is shown in the browser."""
    _check_secret(secret)
    return pyotp.TOTP(secret, digits=TOTP_DIGITS, interval=TOTP_STEP_SECONDS).provisioning_uri(
        name=account, issuer_name=ISSUER
    )
