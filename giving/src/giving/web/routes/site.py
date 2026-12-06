# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pages that belong to no church: health, readiness and the one stylesheet.

``/health`` answers as long as the process runs (it touches nothing). ``/ready`` answers 200
only when the operations layer's readiness holds (``ops.health.is_ready``, the same answer as
``Health.ready`` in ``python -m giving health``): the database answers and its migrations are
exactly the ones this program was built with. Otherwise 503. Neither says anything about any
church, any job or any item waiting (those are for the operator's ``health`` and ``checks``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse, Response

from giving.db.migrate import MIGRATIONS_DIR
from giving.ops.health import is_ready
from giving.web.context import web_of

router = APIRouter()

STYLESHEET: Final = (Path(__file__).parent.parent / "static" / "site.css").read_bytes()


@router.get("/health")
def health() -> PlainTextResponse:
    return PlainTextResponse("ok")


@router.get("/ready")
def ready(request: Request) -> PlainTextResponse:
    if not is_ready(web_of(request).services, migrations_dir=MIGRATIONS_DIR):
        return PlainTextResponse("not ready", status_code=503)
    return PlainTextResponse("ready")


@router.get("/static/site.css")
def stylesheet() -> Response:
    return Response(STYLESHEET, media_type="text/css")
