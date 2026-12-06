# SPDX-License-Identifier: AGPL-3.0-or-later
"""The officers' list of past alerts on the real stack (build-notes/screens.md item 4):
what, when and where it stands; no subject id, no address; officers only; the viewing logged
before anything is read."""

from __future__ import annotations

import uuid

import pytest

from giving.authz import decide
from giving.contracts.authz import Action, Resource, ResourceKind, Role
from giving.contracts.email import AlertCode, AlertState, Recipient, RecipientKind, TemplateKind
from giving.core.errors import PermissionDenied
from giving.notify.alerts import officer_alerts
from giving.notify.templates import ALERT_WORDS
from tests.fixtures.factories import user_email
from tests.web.support import Site

pytestmark = pytest.mark.db


def _alert(site: Site, code: AlertCode, subject: str) -> None:
    with site.tx() as conn:
        site.stack.outbox(
            conn,
            kind=TemplateKind.OFFICER_ALERT,
            recipient=Recipient(RecipientKind.OFFICERS),
            params={
                "alert": code.value,
                "subject_id": subject,
                "day": site.now().date().isoformat(),
            },
            vault=site.stack.vault,
            at=site.now(),
        )


def test_officers_see_what_when_and_whether_it_went_out(site: Site) -> None:
    site.sign_in_officer()
    page = site.client.get(f"{site.base}/church/alerts")
    assert page.status_code == 200
    # Only the set-up alert of connecting the first payment account (hardening fix A), sent.
    assert ALERT_WORDS[AlertCode.ACCOUNT_CONNECTED][0] in page.text
    assert "Waiting to be sent" not in page.text
    secret_subject = str(uuid.uuid4())
    _alert(site, AlertCode.OUTCOME_NEVER_CONFIRMED, secret_subject)
    page = site.client.get(f"{site.base}/church/alerts")
    assert ALERT_WORDS[AlertCode.OUTCOME_NEVER_CONFIRMED][0] in page.text
    assert "Waiting to be sent" in page.text
    assert secret_subject not in page.text  # the subject is never shown
    assert user_email(int(site.church.slug.rsplit("-", 1)[1])) not in page.text
    site.run_mail()
    page = site.client.get(f"{site.base}/church/alerts")
    assert "Sent" in page.text
    assert "Waiting to be sent" not in page.text
    # Each viewing was written down, committed, before the list was read.
    assert [row[0] for row in site.audited("view_alerts")] == ["done", "done", "done"]


def test_copies_to_several_officers_are_one_alert(site: Site) -> None:
    site.person(67, Role.OFFICER)
    _alert(site, AlertCode.SIGN_IN_LOCKED, "user-x")
    with site.tx() as conn:
        decision = decide(
            site.church.officer_principal(),
            Action.VIEW_ALERTS,
            Resource(kind=ResourceKind.ALERTS, tenant_id=site.church.tenant_id),
            site.stack.tenancy.get_policy(conn),
        )
        # The set-up alerts (the first account, the new officer: hardening fix A) are others.
        (alert,) = [
            a for a in officer_alerts(conn, decision=decision) if a.code is AlertCode.SIGN_IN_LOCKED
        ]
    assert alert.copies == 2
    assert alert.code is AlertCode.SIGN_IN_LOCKED
    assert alert.state is AlertState.WAITING


def test_states_are_summed_over_the_copies(site: Site) -> None:
    from giving.contracts.email import OutboxStatus
    from giving.notify.alerts import _state

    assert _state([OutboxStatus.SENT, OutboxStatus.QUEUED]) is AlertState.WAITING
    assert _state([OutboxStatus.SENT, OutboxStatus.FAILED]) is AlertState.NOT_SENT
    assert _state([OutboxStatus.CANCELLED, OutboxStatus.CANCELLED]) is AlertState.CANCELLED
    assert _state([OutboxStatus.CANCELLED, OutboxStatus.SENT]) is AlertState.SENT
    del site


def test_a_key_this_build_does_not_write_is_passed_over(site: Site) -> None:
    site.sign_in_officer()
    with site.tx() as conn:
        conn.execute(
            "insert into outbox_emails (tenant_id, kind, template_version, recipient_sealed,"
            " params_sealed, dedupe_key, created_at, send_after)"
            " values (%s, 'officer_alert', 'v1', '\\x00', '\\x00', 'officer_alert:nonsense:x:y',"
            " %s, %s)",
            (site.church.tenant_id, site.now(), site.now()),
        )
    page = site.client.get(f"{site.base}/church/alerts")
    assert page.status_code == 200
    # Only the set-up alert of connecting the first payment account (hardening fix A), sent.
    assert ALERT_WORDS[AlertCode.ACCOUNT_CONNECTED][0] in page.text
    assert "Waiting to be sent" not in page.text


def test_only_officers_see_the_list(site: Site) -> None:
    leader = site.person(61, Role.LEADER, Role.BOOKKEEPER)
    assert leader.client.get(f"{site.base}/church/alerts").status_code == 403
    assert [row[0] for row in site.audited("view_alerts")] == ["denied:not_permitted"]


def test_signed_out_or_another_church_is_not_found(site: Site) -> None:
    assert site.client.get(f"{site.base}/church/alerts").status_code == 404
    site.sign_in_officer()
    assert site.client.get("/c/no-such-church/church/alerts").status_code == 404


def test_a_decision_for_anything_else_opens_nothing(site: Site) -> None:
    with site.tx() as conn:
        officer = site.church.officer_principal()
        policy = site.stack.tenancy.get_policy(conn)
        other = decide(
            officer, Action.VIEW_RATE_STATE,
            Resource(kind=ResourceKind.RATE_STATE, tenant_id=site.church.tenant_id), policy,
        )  # fmt: skip
        with pytest.raises(PermissionDenied):
            officer_alerts(conn, decision=other)
