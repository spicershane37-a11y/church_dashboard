# SPDX-License-Identifier: AGPL-3.0-or-later
"""The church data export on the real stack (build-notes/screens.md item 5): nobody by
default; officers (if the church allows) get totals-level files with no giver; only the
steward gets gifts and names; a reason and a fresh code; logged before anything is read;
limited; a no-store download."""

from __future__ import annotations

import io
import zipfile
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest

from giving.authz import decide
from giving.contracts.authz import Action, Resource, ResourceKind, Role
from giving.contracts.ledger import AdjustmentKind
from giving.contracts.ratelimit import RATE_LIMITS, LimitPurpose
from giving.contracts.reasons import AccessReason
from giving.core.errors import PermissionDenied
from giving.core.ids import GiftId, parse_id
from giving.core.money import SignedCents
from giving.web.routes.export import csv_text
from tests.fixtures.factories import agreed_policy, giver_email, giver_name
from tests.web.support import Site

pytestmark = pytest.mark.db

REASON = {"reason": "board_review"}
EVERYONE_GETS = {
    "church.csv", "funds.csv", "totals.csv", "deposits.csv", "deposit_funds.csv", "signoffs.csv",
}  # fmt: skip
STEWARD_ALSO_GETS = {"gifts.csv", "givers.csv", "schedules.csv", "adjustments.csv"}


def _allow(site: Site, *roles: Role) -> None:
    """The church's policy gives the export to ``roles`` (as approved by two officers)."""
    with site.tx() as conn:
        policy = site.stack.tenancy.get_policy(conn)
        widen = {role: frozenset({Action.EXPORT_CHURCH_DATA}) for role in roles}
    agreed_policy(
        site.church.tenant_id,
        replace(policy, widen=widen),
        vault=site.stack.vault,
        at=site.stack.clock.now(),
    )


def _files(response: Any) -> dict[str, str]:
    assert response.status_code == 200, response.text
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        return {name: archive.read(name).decode() for name in archive.namelist()}


def _entries(site: Site) -> list[tuple[str, str]]:
    return [
        (str(outcome), str(data))
        for outcome, data in site.rows(
            "select action, data from audit_log where action = 'export_church_data'"
            " or (action = 'access.denied' and data::jsonb ->> 'action' = 'export_church_data')"
            " order by seq"
        )
    ]


def test_nobody_may_export_by_default(site: Site) -> None:
    site.paid_gift(1)
    site.sign_in_officer()
    site.step_up()
    assert site.client.get(f"{site.base}/church/export").status_code == 200
    answer = site.post(f"{site.base}/church/export", REASON)
    assert answer.status_code == 403
    assert [e[0] for e in _entries(site)] == ["access.denied"]


def test_officers_get_totals_level_files_with_no_giver(site: Site) -> None:
    site.paid_gift(1)
    site.paid_gift(2)
    site.paid_gift(3)
    site.payout()
    site.publish_totals()
    _allow(site, Role.OFFICER)
    site.sign_in_officer()
    site.step_up()
    answer = site.post(f"{site.base}/church/export", REASON)
    files = _files(answer)
    assert set(files) == EVERYONE_GETS
    assert answer.headers["cache-control"] == "no-store"
    assert answer.headers["content-disposition"].startswith('attachment; filename="church-data-')
    everything = "\n".join(files.values())
    givers = [str(g) for (g,) in site.rows("select id from givers")]
    for n in (1, 2, 3):
        assert giver_name(n) not in everything
        assert giver_email(n) not in everything
    for giver in givers:
        assert giver not in everything
    assert "General Fund" in files["funds.csv"]
    assert files["totals.csv"].startswith(
        "deposit_year,deposit_quarter,deposit_month,fund_id,net_cents,hidden\n"
    )
    assert len(files["totals.csv"].splitlines()) > 1
    # Fix-round-2 C5: the deposit shown by fund (three givers) is in the download by fund,
    # with the deposit screen's own figures; sign-offs are listed (none yet).
    ((payout, split),) = site.rows("select payout_id::text, split from deposit_splits")
    assert split == "shown"
    funds = files["deposit_funds.csv"].splitlines()
    assert funds[0] == "deposit_id,fund_id,gross_cents,fees_cents,corrections_cents"
    assert [line.split(",")[:3] for line in funds[1:]] == [[payout, str(site.fund_id), "15000"]]
    assert files["signoffs.csv"] == "month,signed_by,signed_at\n"
    ((outcome, data),) = _entries(site)
    assert outcome == "export_church_data"
    assert '"names_included":false' in data
    assert site.audited("export_church_data")[0][3] == "board_review"


def test_the_steward_gets_each_gift_and_each_name(site: Site) -> None:
    site.paid_gift(1)
    site.paid_gift(2)
    _allow(site, Role.STEWARD)
    steward = site.person(65, Role.STEWARD)
    steward.fresh_code()
    files = _files(steward.post(f"{site.base}/church/export", REASON))
    assert set(files) == EVERYONE_GETS | STEWARD_ALSO_GETS
    for n in (1, 2):
        assert giver_name(n) in files["givers.csv"]
        assert giver_email(n) in files["givers.csv"]
    assert len(files["gifts.csv"].splitlines()) == 3
    ((_, data),) = _entries(site)
    assert '"names_included":true' in data


def test_a_deposit_shown_total_only_has_no_fund_rows_in_the_download(site: Site) -> None:
    """The hiding rule holds in the download: a deposit from one giver is total only on the
    screen, so it has no row in ``deposit_funds.csv`` (it is in ``deposits.csv`` with its
    bank amount, as on the bank statement)."""
    for n in (1, 2, 3):
        site.paid_gift(n)
    first = site.payout()
    site.paid_gift(4)
    lone = site.payout()
    site.publish_totals()
    # Decided hidden (a deposit from one giver, and the other with it: rule 2).
    assert dict(site.rows("select payout_id::text, split from deposit_splits")) == {
        first: "hidden", lone: "hidden"
    }  # fmt: skip
    _allow(site, Role.OFFICER)
    site.sign_in_officer()
    site.step_up()
    files = _files(site.post(f"{site.base}/church/export", REASON))
    assert first in files["deposits.csv"]
    assert lone in files["deposits.csv"]
    assert files["deposit_funds.csv"].splitlines()[1:] == []


def test_the_steward_gets_schedules_and_corrections_without_payment_details(site: Site) -> None:
    from tests.separation.support import monthly_gift

    gift_id, schedule_id = monthly_gift(site, 1)
    with site.tx() as conn:
        site.stack.ledger.record_adjustment(
            conn, GiftId(parse_id(gift_id)), kind=AdjustmentKind.REFUND,
            amount_cents=SignedCents(-500), processor_ref="re_FAKE_export",
            occurred_at=site.now(), zone="America/New_York", at=site.now(),
        )  # fmt: skip
    ((method,),) = site.rows("select payment_method_id::text from schedules")
    _allow(site, Role.STEWARD)
    steward = site.person(65, Role.STEWARD)
    steward.fresh_code()
    files = _files(steward.post(f"{site.base}/church/export", REASON))
    schedules = files["schedules.csv"].splitlines()
    assert schedules[0].startswith("schedule_id,giver_id,fund_id,amount_cents")
    assert len(schedules) == 2
    assert schedules[1].startswith(schedule_id)
    assert method not in files["schedules.csv"]
    adjustments = files["adjustments.csv"].splitlines()
    assert len(adjustments) == 2
    assert f"{gift_id},refund,-500" in adjustments[1]


def test_an_erased_giver_has_no_name_in_the_export(site: Site) -> None:
    site.paid_gift(1)
    ((giver,),) = site.rows("select giver_id from gifts")
    with site.tx() as conn:
        site.stack.givers.erase(conn, giver, vault=site.stack.vault, at=site.now())
    _allow(site, Role.STEWARD)
    steward = site.person(65, Role.STEWARD)
    steward.fresh_code()
    files = _files(steward.post(f"{site.base}/church/export", REASON))
    assert files["givers.csv"] == f"giver_id,name,email\n{giver},,\n"


def test_a_reason_and_a_fresh_code_are_needed(site: Site) -> None:
    _allow(site, Role.OFFICER)
    site.sign_in_officer()
    site.later(timedelta(minutes=30))
    answer = site.post(f"{site.base}/church/export", REASON)
    assert answer.status_code == 303
    assert "/church/step-up" in answer.headers["location"]
    site.step_up()
    assert site.post(f"{site.base}/church/export", {"reason": "nonsense"}).status_code == 400
    assert site.post(f"{site.base}/church/export", {"reason": "other"}).status_code == 403
    assert [e[0] for e in _entries(site)] == ["access.denied", "access.denied"]


def test_the_export_is_logged_before_anything_is_read(site: Site, monkeypatch: Any) -> None:
    site.paid_gift(1)
    _allow(site, Role.STEWARD)
    steward = site.person(65, Role.STEWARD)
    steward.fresh_code()

    def broken(*args: object, **kwargs: object) -> object:
        raise RuntimeError("reading failed")

    monkeypatch.setattr(site.stack.ledger, "all_gifts", broken)
    assert steward.post(f"{site.base}/church/export", REASON).status_code == 500
    assert [e[0] for e in _entries(site)] == ["export_church_data"]


def test_downloads_are_limited(site: Site) -> None:
    _allow(site, Role.OFFICER)
    site.sign_in_officer()
    site.step_up()
    limit = RATE_LIMITS[LimitPurpose.CHURCH_EXPORT_PER_USER].max_hits
    for _ in range(limit):
        assert site.post(f"{site.base}/church/export", REASON).status_code == 200
    assert site.post(f"{site.base}/church/export", REASON).status_code == 429


def test_signed_out_is_not_found(site: Site) -> None:
    assert site.client.get(f"{site.base}/church/export").status_code == 404
    assert site.post(f"{site.base}/church/export", REASON).status_code == 404


def test_text_a_spreadsheet_would_run_is_written_as_text() -> None:
    text = csv_text(("a", "b", "c"), [("=SUM(A1)", "-5", -5), ("@x", "+1", None)])
    assert text == "a,b,c\n'=SUM(A1),'-5,-5\n'@x,'+1,\n"


def test_only_the_exports_own_decision_reads_its_cells_and_names(site: Site) -> None:
    officer = site.church.officer_principal()
    with site.tx() as conn:
        policy = site.stack.tenancy.get_policy(conn)
        other = decide(
            officer, Action.VIEW_TOTALS,
            Resource(kind=ResourceKind.TOTALS, tenant_id=site.church.tenant_id), policy,
        )  # fmt: skip
        with pytest.raises(PermissionDenied):
            site.stack.totals.export_cells(conn, decision=other)
        with pytest.raises(PermissionDenied):  # nor the deposit splits (fix-round-2 C5)
            site.stack.deposits.export_rows(conn, decision=other)
    site.paid_gift(1)
    ((giver,),) = site.rows("select giver_id from gifts")
    _allow(site, Role.OFFICER)
    with site.tx() as conn:
        policy = site.stack.tenancy.get_policy(conn)
        asking = replace(officer, reason_code=AccessReason.BOARD_REVIEW)
        with pytest.raises(PermissionDenied):  # an officer's decision withholds names
            site.stack.guard.export_identities(conn, asking, [giver], policy)
