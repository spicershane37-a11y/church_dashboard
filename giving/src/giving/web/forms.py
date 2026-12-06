# SPDX-License-Identifier: AGPL-3.0-or-later
"""Anti-forgery for every state-changing form (CSRF), and reading a form.

**Signed double submit.** Each browser gets a random cookie, ``giving_csrf`` (``HttpOnly``,
``Secure``, ``SameSite=Strict``, path ``/``). Every form we render carries a hidden field
``csrf`` whose value is a MAC of that cookie under the key vault's service-wide MAC key
(``KeyVault.service_mac``), so a field cannot be made without the server, and a field from
one browser does not fit another browser's cookie. A POST is refused (``FormRefused``, 403)
unless:

* the cookie is present and the field equals the MAC of it (compared in constant time);
* the ``Origin`` header, when the browser sends one, is our own public origin;
* ``Sec-Fetch-Site``, when sent, is ``same-origin`` or ``none``.

Every POST route reads its form through ``checked_form`` (a FastAPI dependency); a test walks
the app's own route table and posts to every POST route without the field, with a wrong one
and from another origin. The processor's webhook route is the one POST without a form: it is
authenticated by its signature instead (``web.routes.hooks``).

**Every text field is checked here, once, for every form** (I2-D7): a field holding a control
character (anything Unicode calls ``Cc`` but a tab, a line feed or a carriage return, which a
note may hold; NUL among them, which PostgreSQL refuses in text) or longer than
``MAX_TEXT_CHARS`` refuses the whole form with ``InvalidInput``: the plain 400 page, nothing
read further and nothing stored. A route's own checks (formats, shorter limits) still apply.
"""

from __future__ import annotations

import base64
import hmac
import secrets
import unicodedata
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from fastapi import Request
from starlette.exceptions import HTTPException

from giving.core.errors import InvalidInput
from giving.web.errors import FormRefused

if TYPE_CHECKING:
    from giving.contracts.vault import KeyVault

CSRF_COOKIE: Final = "giving_csrf"
CSRF_FIELD: Final = "csrf"
MAX_FIELDS: Final = 60
MAX_FIELD_BYTES: Final = 8 * 1024
MAX_TEXT_CHARS: Final = 2000
"""The longest text any form field may hold (the longest any route takes is a note of 2,000)."""
_ALLOWED_FETCH_SITES: Final = frozenset({"same-origin", "none"})
_ALLOWED_CONTROLS: Final = frozenset("\t\n\r")


def usable_text(value: str) -> bool:
    """Whether ``value`` may go any further: no control character but a tab or a line break,
    and not longer than ``MAX_TEXT_CHARS`` (module docstring)."""
    return len(value) <= MAX_TEXT_CHARS and not any(
        unicodedata.category(ch) == "Cc" and ch not in _ALLOWED_CONTROLS for ch in value
    )


def csrf_for(vault: KeyVault, cookie: str) -> str:
    """The form field that goes with ``cookie``."""
    mac = vault.service_mac(b"giving-csrf-v1|" + cookie.encode("ascii", "replace"))
    return base64.urlsafe_b64encode(mac).decode("ascii").rstrip("=")


def new_csrf_cookie() -> str:
    return secrets.token_urlsafe(32)


@dataclass(frozen=True, slots=True)
class Form:
    """A checked form's text fields. ``get`` strips spaces; a missing field is ``""``."""

    fields: dict[str, str]

    def get(self, name: str) -> str:
        return self.fields.get(name, "").strip()

    def raw(self, name: str) -> str:
        """The field exactly as sent (for text whose spaces matter, such as a reason note)."""
        return self.fields.get(name, "")


def _from_our_site(request: Request, origin: str) -> bool:
    sent_origin = request.headers.get("origin")
    if sent_origin is not None and sent_origin.lower() != origin:
        return False
    site = request.headers.get("sec-fetch-site")
    return site is None or site in _ALLOWED_FETCH_SITES


async def checked_form(request: Request) -> Form:
    """The request's form, or ``FormRefused`` (module docstring). Files are refused."""
    web = request.app.state.web
    if not _from_our_site(request, web.settings.origin):
        raise FormRefused("a form from another site")
    try:
        parsed = await request.form(
            max_files=0, max_fields=MAX_FIELDS, max_part_size=MAX_FIELD_BYTES
        )
    except HTTPException as exc:  # too many fields, a file, a broken multipart body
        raise FormRefused("a form that could not be read") from exc
    fields = {key: value for key, value in parsed.multi_items() if isinstance(value, str)}
    cookie = request.cookies.get(CSRF_COOKIE)
    sent = fields.get(CSRF_FIELD, "")
    expected = csrf_for(web.services.vault, cookie or "")
    if not cookie or not hmac.compare_digest(sent.encode(), expected.encode()):
        raise FormRefused("a form without its anti-forgery token")
    if not all(usable_text(value) for value in fields.values()):
        raise InvalidInput("a form field holds a control character or is too long")
    return Form(fields)
