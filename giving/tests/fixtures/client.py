# SPDX-License-Identifier: AGPL-3.0-or-later
"""The web test client, imported in one place (R1 defect T1).

Starlette 1.x warns, on import of its test client, that it wants "httpx2", a library this
project does not use (decision D6); the client works the same with the locked httpx. The
suite turns every warning into an error, so a test module that imported the client itself
failed at collection whenever it ran before ``tests/web/support.py`` (``pytest tests/ops``
alone). Every test imports ``TestClient`` from here."""

from __future__ import annotations

import warnings

from starlette.exceptions import StarletteDeprecationWarning

with warnings.catch_warnings():
    warnings.simplefilter("ignore", StarletteDeprecationWarning)
    from starlette.testclient import TestClient

__all__ = ["TestClient"]
