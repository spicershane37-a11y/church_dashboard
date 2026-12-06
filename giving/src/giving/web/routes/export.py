# SPDX-License-Identifier: AGPL-3.0-or-later
"""The church's own data as files (``.../church/export``; PLAN 7.2 "Get The Data Out";
decision 19, contract-gaps D-6; build-notes/screens.md item 5).

**Who.** ``EXPORT_CHURCH_DATA`` is granted to nobody by default: the church's policy gives
it (a widening, so it needs a second officer: ``ChurchAdmin.propose_policy``). It always
needs a reason and a fresh code. What the download holds follows the decision ``authz``
makes, never a choice of this page:

* **every holder** (officers, if the church allows them): ``church.csv`` (the church's own
  details), ``funds.csv``, ``totals.csv`` (exactly the published snapshots, hidden cells with
  no figure) and ``deposits.csv`` (each bank deposit's date, amount and states). No giver,
  no one person's gift;
* **the steward** (decision 19), whose decision withholds nothing: also ``gifts.csv`` (gift
  by gift, with the random giver id) and ``givers.csv`` (each giver's name and email, each
  opened under its own decision on that giver's record, which ``read_identity`` checks).

**Logged first.** ``Guard.export_church_data`` decides and writes the
``export_church_data`` entry (the files and whether names are in them), committed, before
anything is read (decision 15). Counted first too (``CHURCH_EXPORT_PER_USER``, five an hour).

**Sealed values** are never put in the download as they are stored: a name and email are
opened only under a decision, and nothing else sealed (keys, notes, statement text,
addresses of church users) is read at all. The audit log has its own export (decision 19:
giver ids, never names), on the record screen.

The download is a zip of CSV files, ``Cache-Control: no-store`` (as every page but the
stylesheet). Text that a spreadsheet would read as a formula (starting ``= + - @``, a tab or a
carriage return) is written with a leading ``'``.
"""

from __future__ import annotations

import csv
import io
import zipfile
from typing import TYPE_CHECKING, Final

from fastapi import APIRouter, Request
from fastapi.responses import Response

from giving.authz import with_reason
from giving.contracts.authz import Field
from giving.contracts.ratelimit import LimitPurpose
from giving.web.context import Church, church_tx, page, web_of, within_limits
from giving.web.routes.officer import REASONS, CheckedForm, reason_of, user

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from giving.contracts.authz import Decision, Principal
    from giving.ops.compose import Services

router = APIRouter()
_FORMULA: Final = ("=", "+", "-", "@", "\t", "\r")
_FIXED_TIME: Final = (2000, 1, 1, 0, 0, 0)  # every file in the zip carries the same stamp


def _cell(value: object) -> str:
    if value is None:
        return ""
    text = str(value)
    if isinstance(value, str) and text.startswith(_FORMULA):
        return "'" + text
    return text


def csv_text(header: Sequence[str], rows: Iterable[Sequence[object]]) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(header)
    for row in rows:
        writer.writerow([_cell(v) for v in row])
    return out.getvalue()


def _files(
    services: Services, church: Church, principal: Principal, decision: Decision
) -> dict[str, str]:
    conn = church.conn
    settings = services.tenancy.get_settings(conn)
    profile = settings.profile
    funds = services.ledger.list_funds(conn, include_archived=True)
    files = {
        "church.csv": csv_text(
            (
                "display_name",
                "legal_name",
                "address",
                "phone",
                "contact_email",
                "website",
                "time_zone",
            ),
            [
                (
                    profile.display_name,
                    profile.legal_name,
                    " / ".join(profile.address_lines),
                    profile.phone,
                    profile.contact_email,
                    profile.website,
                    settings.time_zone,
                )
            ],
        ),
        "funds.csv": csv_text(
            ("fund_id", "name", "status"), [(f.id, f.name, f.status.value) for f in funds]
        ),
        "totals.csv": csv_text(
            ("year", "quarter", "month", "fund_id", "net_cents", "hidden"),
            [
                (year, c.period.quarter, c.period.month, c.fund_id, c.net_cents, c.hidden)
                for year, c in services.totals.export_cells(conn, decision=decision)
            ],
        ),
        "deposits.csv": csv_text(
            ("deposit_id", "arrival_date", "amount_cents", "processor_status", "matched"),
            [
                (p.id, p.arrival_date, p.amount_cents, p.processor_status, p.reconcile_status)
                for p in services.reconciler.list_payouts(conn, limit=100_000)
            ],
        ),
    }
    if decision.redact & {Field.GIVER_NAME, Field.INDIVIDUAL_AMOUNT}:
        return files
    gifts = services.ledger.all_gifts(conn)
    files["gifts.csv"] = csv_text(
        ("gift_id", "giver_id", "fund_id", "status", "amount_cents", "fee_cover_cents",
         "total_cents", "method", "due_date", "effective_date", "repeating"),
        [(g.id, g.giver_id, g.fund_id, g.status.value, g.amount_cents, g.fee_cover_cents,
          g.total_cents, None if g.method_kind is None else g.method_kind.value, g.due_date,
          g.effective_date, g.schedule_id is not None) for g in gifts],
    )  # fmt: skip
    giver_ids = sorted({g.giver_id for g in gifts}, key=str)
    identities = services.guard.export_identities(
        conn, principal, giver_ids, services.tenancy.get_policy(conn)
    )
    files["givers.csv"] = csv_text(
        ("giver_id", "name", "email"),
        [
            (giver_id, *(("", "") if found is None else (found.name, found.email)))
            for giver_id, found in identities.items()
        ],
    )
    return files


def zipped(files: dict[str, str]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, text in files.items():
            archive.writestr(zipfile.ZipInfo(name, date_time=_FIXED_TIME), text.encode("utf-8"))
    return out.getvalue()


@router.get("/c/{slug}/church/export")
def export_form(request: Request, slug: str) -> Response:
    with church_tx(request, slug) as church:
        user(church)
        return page(
            request, "church_export.html", title="Download the church's data",
            church_name=church.tenant.display_name, base=church.base, reasons=REASONS,
        )  # fmt: skip


@router.post("/c/{slug}/church/export")
def export(request: Request, slug: str, form: CheckedForm) -> Response:
    web = web_of(request)
    services = web.services
    with church_tx(request, slug) as church:
        principal = user(church)
        tenant = church.tenant
    within_limits(web, tenant, (LimitPurpose.CHURCH_EXPORT_PER_USER, str(principal.user_id)))
    with church_tx(request, slug) as church:
        code, note = reason_of(form)
        asking = with_reason(user(church), code, note)
        decision = services.guard.export_church_data(
            church.conn, asking, services.tenancy.get_policy(church.conn), at=church.at
        )
        body = zipped(_files(services, church, asking, decision))
        day = church.today(services.tenancy.get_settings(church.conn).time_zone)
    return Response(
        body,
        media_type="application/zip",
        headers={
            "content-disposition": f'attachment; filename="church-data-{day.isoformat()}.zip"',
            "cache-control": "no-store",
        },
    )
