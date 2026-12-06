# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pages that belong to no church: health, readiness and the one stylesheet.

``/health`` answers as long as the process runs (it touches nothing). ``/ready`` answers 200
only when the database answers in a ``service_tx``; otherwise 503. Neither says anything
about any church.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse, Response

from giving.db import service_tx
from giving.web.context import web_of

router = APIRouter()

STYLESHEET: Final = (Path(__file__).parent.parent / "static" / "site.css").read_bytes()


@router.get("/health")
def health() -> PlainTextResponse:
    return PlainTextResponse("ok")


@router.get("/ready")
def ready(request: Request) -> PlainTextResponse:
    try:
        with service_tx(web_of(request).services.pool) as conn:
            conn.execute("select 1")
    except psycopg.Error:
        return PlainTextResponse("not ready", status_code=503)
    return PlainTextResponse("ready")


@router.get("/static/site.css")
def stylesheet() -> Response:
    return Response(STYLESHEET, media_type="text/css")
