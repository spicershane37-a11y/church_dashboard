# SPDX-License-Identifier: AGPL-3.0-or-later
"""Errors the web layer raises itself. Every other error comes from the packages; the app
turns each kind into one plain page (``web.app``), never a stack trace and never the error's
own message (a database error can quote a value)."""

from __future__ import annotations

from giving.core.errors import GivingError


class FormRefused(GivingError):  # noqa: N818 - reads as a sentence
    """A state-changing form came without our anti-forgery token, with a wrong one, or from
    another site (``web.forms``). Answered 403."""


class TooMany(GivingError):  # noqa: N818
    """A rate limit is full. Answered 429."""


class TooLarge(GivingError):  # noqa: N818
    """A request body is larger than the app accepts. Answered 413."""
